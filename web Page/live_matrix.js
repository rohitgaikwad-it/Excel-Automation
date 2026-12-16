/**
 * Business Matrix — Live MySQL Two-Section Integration Client
 *
 * Strictly connects ONLY the two domain sections to their independent MySQL tables:
 *   1. Indian Domestic Business Ideas (`page1`-`page6`)  -> `/api/india/*` (`business_ideas`)
 *   2. Outside India Business Ideas (`page_out_*`)       -> `/api/international/*` (`international_business_ideas`)
 *
 * No static Excel `app_data.js` dependency and no Live SQL/AI Hub section.
 */
(function () {
    'use strict';

    const _STATIC_DEV_PORTS = new Set(['3000', '5173', '5500', '5501']);
    const API_BASE = (window.location.protocol === 'file:' || _STATIC_DEV_PORTS.has(window.location.port))
        ? 'http://127.0.0.1:8000'
        : '';

    const state = {
        indiaPage: 1,
        indiaPageSize: 25,
        indiaTotal: 0,
        indiaSortBy: 'id',
        indiaSortDir: 'desc',
        indiaStats: null,
        indiaDashboardPromise: null,
        indiaCategoriesLoaded: false,
        indiaLocationsLoaded: false,
        indiaLocations: { states: [], cities: [] },
        indiaFilterOptions: null,
        indiaSubcategories: [],
        indiaSubcategoryCache: {},
        lastKnownIndiaCount: null,
        outPage: 1,
        outPageSize: 25,
        outTotal: 0,
        outSortBy: 'id',
        outSortDir: 'desc',
        outStats: null,
        outDashboardPromise: null,
        outTaxonomiesLoaded: false,
        outCountries: [],
        outFilterOptions: null,
        outSubcategories: [],
        outSubcategoryCache: {},
        lastKnownOutCount: null,
        automationPromise: null,
        lastDbStatusAt: 0,
        lastDbStatus: null,
        lastHistoryRes: null,
        dbConnected: null,
        wasDisconnected: false,
        reconnectTimer: null,
        sseConnected: false,
        excelOffset: 0,
        excelLimit: 25,
        excelTotal: 0,
        excelPollTimer: null,
    };

    function getUserSubscriptionLimits() {
        const user = window.AuthPortal && typeof window.AuthPortal.getUser === 'function' ? window.AuthPortal.getUser() : null;
        const sub = window.AuthPortal && typeof window.AuthPortal.getSubscription === 'function' ? window.AuthPortal.getSubscription() : null;
        const isStandardUser = Boolean(user && user.role === 'user');
        const subStatus = isStandardUser ? (String(sub?.status || 'active').trim().toLowerCase() || 'active') : 'active';
        const isSubscriptionActive = !isStandardUser || !['suspended', 'inactive', 'expired', 'cancelled'].includes(subStatus);
        const maxIdeas = isStandardUser ? Math.max(0, Number(sub?.max_ideas || 0)) : 0;
        const allowedScale = isStandardUser ? (String(sub?.allowed_scale || 'All').trim() || 'All') : 'All';
        const allowedSection = isStandardUser
            ? (String(sub?.allowed_section || 'all').trim().toLowerCase() || 'all')
            : (user && user.role === 'admin' ? (String(user.assigned_scope || 'all').trim().toLowerCase() || 'all') : 'all');
        return { isStandardUser, subStatus, isSubscriptionActive, maxIdeas, allowedScale, allowedSection };
    }

    function applySubscriptionScaleLocks() {
        const { isStandardUser, allowedScale } = getUserSubscriptionLimits();
        ['explorer-filter-scale', 'out-explorer-filter-scale', 'subsec-ind-scale', 'subsec-out-scale'].forEach(id => {
            const sel = document.getElementById(id);
            if (!sel) return;
            if (isStandardUser && allowedScale.toLowerCase() !== 'all') {
                const match = Array.from(sel.options).find(o => o.value.toLowerCase() === allowedScale.toLowerCase());
                if (match) {
                    sel.value = match.value;
                } else {
                    const opt = document.createElement('option');
                    opt.value = allowedScale;
                    opt.textContent = allowedScale;
                    sel.appendChild(opt);
                    sel.value = allowedScale;
                }
                sel.disabled = true;
                sel.title = `Scale locked to ${allowedScale} by your subscription plan`;
            } else {
                sel.disabled = false;
                sel.title = '';
            }
        });
    }

    function escHtml(val) {
        return String(val == null ? '' : val)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function fmtNum(n) {
        const num = Number(n || 0);
        return Number.isFinite(num) ? num.toLocaleString('en-IN') : '0';
    }

    function chartColors() {
        const isLight = (document.documentElement.getAttribute('data-theme') || 'light') === 'light';
        return {
            text: isLight ? '#334155' : '#cbd5e1',
            grid: isLight ? 'rgba(0, 0, 0, 0.06)' : 'rgba(255, 255, 255, 0.08)',
        };
    }

    function destroyChart(key) {
        if (window.chartInstances && window.chartInstances[key]) {
            try { window.chartInstances[key].destroy(); } catch (_e) {}
            delete window.chartInstances[key];
        }
    }

    function setChart(key, instance) {
        if (!window.chartInstances) window.chartInstances = {};
        window.chartInstances[key] = instance;
    }

    function showConnectionBanner(message) {
        let el = document.getElementById('live-matrix-conn-banner');
        if (!message) {
            if (el) el.remove();
            return;
        }
        if (!el) {
            el = document.createElement('div');
            el.id = 'live-matrix-conn-banner';
            el.className = 'alert alert-warning d-flex align-items-center justify-content-between mb-3';
            const main = document.querySelector('.main-content');
            if (main) main.prepend(el);
        }
        el.innerHTML = `<div><i class="fa-solid fa-triangle-exclamation me-2"></i><strong>Backend MySQL API Unavailable:</strong> ${escHtml(message)}</div><a class="btn btn-sm btn-warning fw-semibold" href="http://127.0.0.1:8000" target="_blank">Open http://127.0.0.1:8000</a>`;
    }

    async function apiJson(path, timeoutMs = 12000) {
        const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
        const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
        try {
            const opts = { credentials: 'include' };
            if (controller) opts.signal = controller.signal;
            const res = await fetch(API_BASE + path, opts);
            if (res.status === 401) {
                if (window.AuthPortal && typeof window.AuthPortal.onUnauthorized === 'function') {
                    window.AuthPortal.onUnauthorized();
                }
                throw new Error(`HTTP 401 on ${path}`);
            }
            if (!res.ok) {
                throw new Error(`HTTP ${res.status} on ${path}`);
            }
            return await res.json();
        } catch (err) {
            if (err && err.name === 'AbortError') {
                throw new Error(`Request timed out after ${Math.round(timeoutMs / 1000)}s on ${path}`);
            }
            throw err;
        } finally {
            if (timer) clearTimeout(timer);
        }
    }

    function favBtnHtml(section, item) {
        const id = Number(item.id);
        const saved = window.AuthPortal && typeof window.AuthPortal.isFavourite === 'function'
            ? window.AuthPortal.isFavourite(section, id)
            : false;
        const bName = escHtml(item.business_name || item.subcategory || '');
        const cat = escHtml(item.category || '');
        const sub = escHtml(item.subcategory || '');
        const inv = escHtml(item.investment_required_in_india || item.investment_required || '');
        return `<button type="button" class="btn btn-sm ${saved ? 'btn-danger' : 'btn-outline-danger'} bm-fav-toggle" data-fav-section="${section}" data-fav-id="${id}" title="${saved ? 'Remove Favourite' : 'Save Favourite'}" onclick="window.AuthPortal && window.AuthPortal.toggleFavourite('${section}', ${id}, this)" data-bname="${bName}" data-cat="${cat}" data-sub="${sub}" data-inv="${inv}"><i class="${saved ? 'fa-solid' : 'fa-regular'} fa-heart"></i></button>`;
    }

    function populateSelect(id, options, defaultLabel, defaultValue) {
        const sel = document.getElementById(id);
        if (!sel) return;
        const prev = sel.value || defaultValue || 'All';
        sel.innerHTML = '';
        const first = document.createElement('option');
        first.value = defaultValue || 'All';
        first.textContent = defaultLabel || 'All';
        sel.appendChild(first);
        options.forEach(item => {
            const val = typeof item === 'string' ? item : item.value;
            const lbl = typeof item === 'string' ? item : item.label;
            if (!val) return;
            const opt = document.createElement('option');
            opt.value = val;
            opt.textContent = lbl;
            sel.appendChild(opt);
        });
        const exists = Array.from(sel.options).some(o => o.value === prev);
        sel.value = exists ? prev : (defaultValue || 'All');
    }

    const INVESTMENT_RANGE_LABELS = {
        'range:0_50000': '50 Thousand (₹0 – ₹50,000)',
        'range:51000_100000': '1 Lakh (₹0 – ₹1 Lakh)',
        'range:100001_500000': '5 Lakhs (₹0 – ₹5 Lakhs)',
        'range:500001_1000000': '10 Lakhs (₹0 – ₹10 Lakhs)',
        'range:1000001_2500000': '25 Lakhs (₹0 – ₹25 Lakhs)',
        'range:2500001_5000000': '50 Lakhs (₹0 – ₹50 Lakhs)',
        'range:5000001_10000000': '1 Crore (₹0 – ₹1 Crore)',
        'range:10000001_50000000': '5 Crores (₹0 – ₹5 Crores)',
        'range:50000001_plus': 'Above 5 Crores',
    };

    function createCategoryPicker(cfg) {
        const pickerState = {
            items: [],
            totalIdeas: 0,
        };

        const getEls = () => ({
            hidden: document.getElementById(cfg.hiddenId),
            btn: document.getElementById(cfg.btnId),
            menu: document.getElementById(cfg.menuId),
            search: document.getElementById(cfg.searchId),
            status: document.getElementById(cfg.statusId),
            list: document.getElementById(cfg.listId),
        });

        function updateTriggerLabel() {
            const { hidden, btn } = getEls();
            if (!hidden || !btn) return;
            const val = (hidden.value || 'All').trim() || 'All';
            if (val === 'All') {
                btn.textContent = cfg.placeholder
                    || (pickerState.items.length > 0
                        ? `All Categories (${fmtNum(pickerState.items.length)} | ${fmtNum(pickerState.totalIdeas)} Ideas)`
                        : 'All Categories (All Ideas)');
            } else {
                const match = pickerState.items.find(c => c.value === val);
                btn.textContent = match ? `${val} (${fmtNum(match.count)})` : val;
            }
            btn.title = btn.textContent;
        }

        function renderList() {
            const { hidden, search, status, list } = getEls();
            if (!list) return;
            const selected = (hidden?.value || 'All').trim() || 'All';
            const q = (search?.value || '').trim().toLowerCase();
            const filtered = q
                ? pickerState.items.filter(c =>
                    c.value.toLowerCase().includes(q) ||
                    (c.sector || '').toLowerCase().includes(q)
                )
                : pickerState.items;

            if (status) {
                status.textContent = q
                    ? `Showing ${fmtNum(filtered.length)} of ${fmtNum(pickerState.items.length)} categories`
                    : `All ${fmtNum(pickerState.items.length)} categories (${fmtNum(pickerState.totalIdeas)} total ideas)`;
            }

            const parts = [];
            if (!cfg.hideAllOption && (!q || 'all categories all ideas'.includes(q))) {
                parts.push(
                    `<button type="button" class="subcat-item ${selected === 'All' ? 'active' : ''}" data-cat="All" style="height:auto; min-height:40px;">
                        <span class="subcat-name">All Categories (All Ideas)</span>
                        <span class="subcat-count">${fmtNum(pickerState.totalIdeas)}</span>
                    </button>`
                );
            }
            if (!filtered.length) {
                parts.push('<div class="text-muted small text-center py-3">No categories matched your search.</div>');
            } else {
                filtered.forEach(c => {
                    const active = selected === c.value;
                    parts.push(
                        `<button type="button" class="subcat-item ${active ? 'active' : ''}" data-cat="${escHtml(c.value)}" style="height:auto; min-height:42px;">
                            <span style="min-width:0; flex:1 1 auto;">
                                <span class="subcat-name">${escHtml(c.value)}</span>
                                ${c.sector ? `<span class="subcat-meta">${escHtml(c.sector)}</span>` : ''}
                            </span>
                            <span class="subcat-count">${fmtNum(c.count)}</span>
                        </button>`
                    );
                });
            }
            list.innerHTML = parts.join('');
            list.querySelectorAll('button[data-cat]').forEach(b => {
                b.addEventListener('click', () => selectValue(b.dataset.cat || 'All'));
            });
        }

        function openMenu() {
            const { btn, menu, search } = getEls();
            if (!btn || !menu) return;
            document.querySelectorAll('.subcat-dropdown-menu.show').forEach(other => {
                if (other !== menu) {
                    other.classList.remove('show');
                    const otherBtn = other.parentElement?.querySelector('.subcat-trigger-btn');
                    if (otherBtn) otherBtn.setAttribute('aria-expanded', 'false');
                }
            });
            menu.classList.add('show');
            btn.setAttribute('aria-expanded', 'true');
            renderList();
            if (search) setTimeout(() => search.focus(), 20);
        }

        function closeMenu() {
            const { btn, menu } = getEls();
            if (menu) menu.classList.remove('show');
            if (btn) btn.setAttribute('aria-expanded', 'false');
        }

        function toggleMenu() {
            const { menu } = getEls();
            if (!menu) return;
            if (menu.classList.contains('show')) closeMenu();
            else openMenu();
        }

        function selectValue(catName) {
            const { hidden } = getEls();
            if (!hidden) return;
            hidden.value = catName || 'All';
            updateTriggerLabel();
            renderList();
            closeMenu();
            hidden.dispatchEvent(new Event('change', { bubbles: true }));
        }

        function setValue(catName, silent = true) {
            const { hidden, search } = getEls();
            if (!hidden) return;
            hidden.value = catName || 'All';
            if (search && (catName || 'All') === 'All') search.value = '';
            updateTriggerLabel();
            renderList();
            if (!silent) {
                hidden.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }

        function setCategories(rawCats) {
            const list = (rawCats || [])
                .map(c => ({
                    value: String(c.value ?? c.category ?? '').trim(),
                    sector: String(c.sector ?? c.economic_sector ?? '').trim(),
                    count: Number(c.count ?? c.total_ideas ?? c.international_ideas_count ?? c.total ?? 0),
                }))
                .filter(c => c.value);
            pickerState.items = list;
            pickerState.totalIdeas = list.reduce((acc, c) => acc + c.count, 0);
            const { hidden } = getEls();
            if (hidden && hidden.value !== 'All' && !list.some(c => c.value === hidden.value)) {
                hidden.value = 'All';
            }
            updateTriggerLabel();
            renderList();
        }

        function bindEvents() {
            const { btn, menu, search } = getEls();
            if (btn) {
                btn.addEventListener('click', ev => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    toggleMenu();
                });
            }
            if (menu) menu.addEventListener('click', ev => ev.stopPropagation());
            document.addEventListener('click', ev => {
                const cur = getEls();
                if (!cur.menu || !cur.menu.classList.contains('show')) return;
                if (cur.menu.contains(ev.target) || (cur.btn && cur.btn.contains(ev.target))) return;
                closeMenu();
            });
            document.addEventListener('keydown', ev => {
                if (ev.key === 'Escape') closeMenu();
            });
            if (search) {
                search.addEventListener('input', () => renderList());
            }
        }

        return { bindEvents, setCategories, setValue, updateTriggerLabel, getItems: () => pickerState.items };
    }

    function createSubcategoryPicker(cfg) {
        const HEADER_H = 28;
        const ITEM_H = 44;
        let currentEndpoint = cfg.endpoint;
        let currentCountField = cfg.countField;
        let currentExpectedLabel = cfg.expectedLabel;
        const pickerState = {
            allItems: null,
            items: [],
            virtualRows: [],
            totalHeight: 0,
            total: 0,
            offset: 0,
            loading: false,
            initialized: false,
            legacyApi: false,
            reqSeq: 0,
            pageSize: cfg.pageSize || 5000,
        };

        const getEls = () => ({
            hidden: document.getElementById(cfg.hiddenId),
            btn: document.getElementById(cfg.btnId),
            menu: document.getElementById(cfg.menuId),
            search: document.getElementById(cfg.searchId),
            status: document.getElementById(cfg.statusId),
            list: document.getElementById(cfg.listId),
            sector: document.getElementById(cfg.sectorId),
            category: document.getElementById(cfg.categoryId),
        });

        function updateTriggerLabel() {
            const { hidden, btn } = getEls();
            if (!hidden || !btn) return;
            const val = (hidden.value || 'All').trim() || 'All';
            if (val === 'All') {
                btn.textContent = cfg.placeholder
                    || (pickerState.total > 0
                        ? `All Subcategories (${fmtNum(pickerState.total)})`
                        : 'All Subcategories');
            } else {
                btn.textContent = val;
            }
            btn.title = btn.textContent;
        }

        function openMenu() {
            const { btn, menu, search } = getEls();
            if (!btn || !menu) return;
            document.querySelectorAll('.subcat-dropdown-menu.show').forEach(other => {
                if (other !== menu) {
                    other.classList.remove('show');
                    const otherBtn = other.parentElement?.querySelector('.subcat-trigger-btn');
                    if (otherBtn) otherBtn.setAttribute('aria-expanded', 'false');
                }
            });
            menu.classList.add('show');
            btn.setAttribute('aria-expanded', 'true');
            if (!pickerState.initialized) loadPage(false);
            else renderVisibleWindow();
            if (search) setTimeout(() => search.focus(), 20);
        }

        function closeMenu() {
            const { btn, menu } = getEls();
            if (menu) menu.classList.remove('show');
            if (btn) btn.setAttribute('aria-expanded', 'false');
        }

        function toggleMenu() {
            const { menu } = getEls();
            if (!menu) return;
            if (menu.classList.contains('show')) closeMenu();
            else openMenu();
        }

        function selectValue(subName) {
            const { hidden } = getEls();
            if (!hidden) return;
            hidden.value = subName || 'All';
            updateTriggerLabel();
            renderVisibleWindow();
            closeMenu();
            if (typeof cfg.onSelect === 'function') cfg.onSelect();
        }

        function rebuildVirtualRows() {
            const { sector } = getEls();
            const selectedSector = (sector?.value || 'All').trim() || 'All';
            const rows = [];
            let y = 0;

            if (!cfg.hideAllOption) {
                rows.push({ type: 'all', top: y, height: ITEM_H });
                y += ITEM_H;
            }

            let lastSector = null;
            const showHeaders = selectedSector === 'All';
            for (let i = 0; i < pickerState.items.length; i++) {
                const item = pickerState.items[i];
                const catName = String(item.category || '').trim();
                const secName = String(item.economic_sector || '').trim() || catName || 'Other';
                const subName = String(item.subcategory || '').trim();
                if (!subName) continue;

                if (showHeaders && secName !== lastSector) {
                    rows.push({ type: 'header', label: secName, top: y, height: HEADER_H });
                    y += HEADER_H;
                    lastSector = secName;
                }
                rows.push({
                    type: 'item',
                    subcategory: subName,
                    category: catName,
                    count: Number(item[currentCountField] || 0),
                    top: y,
                    height: ITEM_H,
                });
                y += ITEM_H;
            }

            pickerState.virtualRows = rows;
            pickerState.totalHeight = y;
        }

        function ensureListStructure(list) {
            let spacer = list.querySelector(':scope > .subcat-vspacer');
            let win = spacer ? spacer.querySelector(':scope > .subcat-vwindow') : null;
            let footer = list.querySelector(':scope > .subcat-vfooter');
            if (!spacer || !win || !footer) {
                list.innerHTML = '';
                spacer = document.createElement('div');
                spacer.className = 'subcat-vspacer';
                spacer.style.position = 'relative';
                spacer.style.width = '100%';
                win = document.createElement('div');
                win.className = 'subcat-vwindow';
                win.style.position = 'absolute';
                win.style.left = '0';
                win.style.right = '0';
                win.style.top = '0';
                spacer.appendChild(win);
                footer = document.createElement('div');
                footer.className = 'subcat-vfooter';
                list.appendChild(spacer);
                list.appendChild(footer);
            }
            return { spacer, win, footer };
        }

        function findStartRowIndex(rows, targetY) {
            let lo = 0;
            let hi = rows.length - 1;
            while (lo <= hi) {
                const mid = (lo + hi) >> 1;
                const r = rows[mid];
                if (r.top + r.height <= targetY) lo = mid + 1;
                else if (r.top > targetY) hi = mid - 1;
                else return mid;
            }
            return Math.max(0, lo);
        }

        function renderVisibleWindow() {
            const { hidden, status, list } = getEls();
            if (!list) return;
            const selectedVal = (hidden?.value || 'All').trim() || 'All';

            if (status) {
                if (pickerState.loading && !pickerState.items.length) {
                    status.innerHTML = '<span>Loading subcategory ideas...</span>';
                } else if (pickerState.legacyApi) {
                    status.innerHTML = `<span class="text-warning fw-semibold">Showing ${fmtNum(pickerState.items.length)} ideas — restart API server for all ${currentExpectedLabel || 'ideas'}</span>`;
                } else {
                    status.innerHTML = `<span>Showing <strong>${fmtNum(pickerState.items.length)}</strong> of <strong>${fmtNum(pickerState.total)}</strong> ideas</span>`;
                }
            }

            const { spacer, win, footer } = ensureListStructure(list);
            const rows = pickerState.virtualRows;
            spacer.style.height = `${pickerState.totalHeight}px`;

            if (!pickerState.items.length && !pickerState.loading) {
                win.style.transform = 'translateY(0px)';
                win.innerHTML = '';
                if (!cfg.hideAllOption) {
                    const allBtn = document.createElement('button');
                    allBtn.type = 'button';
                    allBtn.className = `subcat-item-btn fw-semibold ${selectedVal === 'All' ? 'active' : ''}`;
                    allBtn.innerHTML = `<span>All Subcategories</span><span class="badge bg-secondary-subtle text-secondary">${fmtNum(pickerState.total)}</span>`;
                    allBtn.addEventListener('click', () => selectValue('All'));
                    win.appendChild(allBtn);
                }
                const empty = document.createElement('div');
                empty.className = 'text-muted small text-center py-3';
                empty.textContent = 'No matching subcategory ideas found.';
                win.appendChild(empty);
                spacer.style.height = '104px';
                footer.innerHTML = '';
                return;
            }

            const viewH = list.clientHeight || 300;
            const scrollTop = list.scrollTop || 0;
            const minY = Math.max(0, scrollTop - 220);
            const maxY = scrollTop + viewH + 220;
            const startIdx = findStartRowIndex(rows, minY);
            let endIdx = startIdx;
            while (endIdx < rows.length && rows[endIdx].top < maxY) {
                endIdx++;
            }

            const startTop = rows[startIdx] ? rows[startIdx].top : 0;
            win.style.transform = `translateY(${startTop}px)`;
            const frag = document.createDocumentFragment();

            for (let i = startIdx; i < endIdx; i++) {
                const row = rows[i];
                if (row.type === 'all') {
                    const allBtn = document.createElement('button');
                    allBtn.type = 'button';
                    allBtn.className = `subcat-item-btn fw-semibold ${selectedVal === 'All' ? 'active' : ''}`;
                    allBtn.innerHTML = `<span>All Subcategories</span><span class="badge bg-secondary-subtle text-secondary">${fmtNum(pickerState.total)}</span>`;
                    allBtn.addEventListener('click', () => selectValue('All'));
                    frag.appendChild(allBtn);
                } else if (row.type === 'header') {
                    const hdr = document.createElement('div');
                    hdr.className = 'subcat-group-header';
                    hdr.textContent = row.label;
                    frag.appendChild(hdr);
                } else {
                    const btn = document.createElement('button');
                    btn.type = 'button';
                    btn.className = `subcat-item-btn ${selectedVal === row.subcategory ? 'active' : ''}`;
                    btn.title = row.subcategory;

                    const left = document.createElement('div');
                    left.className = 'text-start text-truncate';
                    left.style.minWidth = '0';
                    const title = document.createElement('div');
                    title.className = 'fw-medium text-truncate';
                    title.textContent = row.subcategory;
                    left.appendChild(title);
                    if (row.category) {
                        const catSub = document.createElement('div');
                        catSub.className = 'text-muted text-truncate';
                        catSub.style.fontSize = '0.7rem';
                        catSub.textContent = row.category;
                        left.appendChild(catSub);
                    }

                    const badge = document.createElement('span');
                    badge.className = 'badge bg-primary-subtle text-primary flex-shrink-0';
                    badge.textContent = fmtNum(row.count);

                    btn.appendChild(left);
                    btn.appendChild(badge);
                    btn.addEventListener('click', () => selectValue(row.subcategory));
                    frag.appendChild(btn);
                }
            }

            win.innerHTML = '';
            win.appendChild(frag);

            footer.innerHTML = '';
            if (pickerState.items.length < pickerState.total && !pickerState.legacyApi) {
                const remaining = pickerState.total - pickerState.items.length;
                const actions = document.createElement('div');
                actions.className = 'd-flex gap-1 mt-2';

                const moreBtn = document.createElement('button');
                moreBtn.type = 'button';
                moreBtn.className = 'btn btn-sm btn-outline-primary flex-grow-1';
                moreBtn.disabled = pickerState.loading;
                moreBtn.textContent = pickerState.loading
                    ? 'Loading...'
                    : `Load next ${fmtNum(Math.min(pickerState.pageSize, remaining))} (${fmtNum(remaining)} left)`;
                moreBtn.addEventListener('click', ev => {
                    ev.stopPropagation();
                    loadPage(true);
                });
                actions.appendChild(moreBtn);

                if (remaining <= 25000 && !pickerState.loading) {
                    const allLoadBtn = document.createElement('button');
                    allLoadBtn.type = 'button';
                    allLoadBtn.className = 'btn btn-sm btn-primary';
                    allLoadBtn.textContent = `Load All (${fmtNum(remaining)})`;
                    allLoadBtn.addEventListener('click', ev => {
                        ev.stopPropagation();
                        loadPage(true, remaining);
                    });
                    actions.appendChild(allLoadBtn);
                }
                footer.appendChild(actions);
            }
        }

        function filterFromAllItems() {
            const { search, sector, category, list } = getEls();
            const secVal = (sector?.value || 'All').trim() || 'All';
            const catVal = (category?.value || 'All').trim() || 'All';
            const qVal = (search?.value || '').trim().toLowerCase();

            pickerState.items = (pickerState.allItems || []).filter(item => {
                if (secVal !== 'All' && String(item.economic_sector || '').trim() !== secVal) return false;
                if (catVal !== 'All' && String(item.category || '').trim() !== catVal) return false;
                if (qVal) {
                    const subMatch = String(item.subcategory || '').toLowerCase().includes(qVal);
                    const catMatch = String(item.category || '').toLowerCase().includes(qVal);
                    if (!subMatch && !catMatch) return false;
                }
                return true;
            });
            pickerState.total = pickerState.items.length;
            pickerState.offset = pickerState.items.length;
            if (list) list.scrollTop = 0;
            rebuildVirtualRows();
            updateTriggerLabel();
            renderVisibleWindow();
        }

        async function loadPage(append = false, customLimit = null, forceServer = false) {
            const { search, sector, category, list } = getEls();
            if (!append && !forceServer && pickerState.allItems !== null) {
                filterFromAllItems();
                return;
            }
            if (pickerState.loading && append) return;

            const reqId = ++pickerState.reqSeq;
            pickerState.loading = true;
            if (!append) {
                pickerState.offset = 0;
                pickerState.items = [];
                if (list) list.scrollTop = 0;
                rebuildVirtualRows();
            }
            renderVisibleWindow();

            const params = new URLSearchParams();
            const secVal = (sector?.value || 'All').trim() || 'All';
            const catVal = (category?.value || 'All').trim() || 'All';
            const qVal = (search?.value || '').trim();
            if (secVal !== 'All') params.set('sector', secVal);
            if (catVal !== 'All') params.set('category', catVal);
            if (qVal) params.set('search', qVal);
            params.set('limit', String(customLimit || pickerState.pageSize));
            params.set('offset', String(pickerState.offset));

            const sep = currentEndpoint.includes('?') ? '&' : '?';
            try {
                const res = await apiJson(`${currentEndpoint}${sep}${params.toString()}`, 30000);
                if (reqId !== pickerState.reqSeq) return;
                let rows = res.subcategories || [];
                pickerState.legacyApi = (res.total == null);
                if (pickerState.legacyApi) {
                    if (secVal !== 'All') rows = rows.filter(r => String(r.economic_sector || '').trim() === secVal);
                    if (catVal !== 'All') rows = rows.filter(r => String(r.category || '').trim() === catVal);
                    if (qVal) {
                        const ql = qVal.toLowerCase();
                        rows = rows.filter(r => String(r.subcategory || '').toLowerCase().includes(ql));
                    }
                    pickerState.total = rows.length;
                } else {
                    pickerState.total = Number(res.total);
                    if (!append && secVal === 'All' && catVal === 'All' && !qVal && rows.length >= pickerState.total) {
                        pickerState.allItems = rows;
                    }
                }
                pickerState.items = append ? pickerState.items.concat(rows) : rows;
                pickerState.offset = pickerState.items.length;
                pickerState.initialized = true;
            } catch (err) {
                console.error(`[LiveMatrix] Subcategory load error (${currentEndpoint}):`, err);
            } finally {
                if (reqId === pickerState.reqSeq) {
                    pickerState.loading = false;
                    rebuildVirtualRows();
                    updateTriggerLabel();
                    renderVisibleWindow();
                }
            }
        }

        function bindEvents() {
            const { btn, menu, search, list } = getEls();
            if (btn) {
                btn.addEventListener('click', ev => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    toggleMenu();
                });
            }
            if (menu) {
                menu.addEventListener('click', ev => ev.stopPropagation());
            }
            document.addEventListener('click', ev => {
                const cur = getEls();
                if (!cur.menu || !cur.menu.classList.contains('show')) return;
                if (cur.menu.contains(ev.target) || (cur.btn && cur.btn.contains(ev.target))) return;
                closeMenu();
            });
            document.addEventListener('keydown', ev => {
                if (ev.key === 'Escape') closeMenu();
            });
            if (search) {
                let t = null;
                search.addEventListener('input', () => {
                    clearTimeout(t);
                    t = setTimeout(() => loadPage(false), pickerState.allItems !== null ? 80 : 250);
                });
            }
            if (list) {
                let rafPending = false;
                list.addEventListener('scroll', () => {
                    if (!rafPending) {
                        rafPending = true;
                        window.requestAnimationFrame(() => {
                            rafPending = false;
                            renderVisibleWindow();
                        });
                    }
                    if (!pickerState.legacyApi && !pickerState.loading && pickerState.items.length < pickerState.total) {
                        if (list.scrollTop + list.clientHeight >= list.scrollHeight - 160) {
                            loadPage(true);
                        }
                    }
                });
            }
        }

        return {
            bindEvents,
            ensureLoaded: () => (pickerState.initialized ? Promise.resolve() : loadPage(false)),
            resetOnTaxonomyChange: async () => {
                const { hidden, search } = getEls();
                if (hidden) hidden.value = 'All';
                if (search) search.value = '';
                await loadPage(false);
            },
            reload: () => {
                pickerState.allItems = null;
                return loadPage(false, null, true);
            },
            setSourceConfig: next => {
                if (next.endpoint) currentEndpoint = next.endpoint;
                if (next.countField) currentCountField = next.countField;
                if (next.expectedLabel) currentExpectedLabel = next.expectedLabel;
                pickerState.allItems = null;
                pickerState.items = [];
                pickerState.virtualRows = [];
                pickerState.total = 0;
                pickerState.offset = 0;
                pickerState.initialized = false;
                updateTriggerLabel();
            },
            setValue: (subName, silent = true) => {
                const { hidden } = getEls();
                if (!hidden) return;
                hidden.value = subName || 'All';
                updateTriggerLabel();
                renderVisibleWindow();
                if (!silent && typeof cfg.onSelect === 'function') cfg.onSelect();
            },
            getItems: () => pickerState.items || [],
        };
    }

    const indiaExplorerCatPicker = createCategoryPicker({
        hiddenId: 'explorer-filter-category',
        btnId: 'explorer-cat-btn',
        menuId: 'explorer-cat-menu',
        searchId: 'explorer-cat-search',
        statusId: 'explorer-cat-status',
        listId: 'explorer-cat-list',
    });

    const outExplorerCatPicker = createCategoryPicker({
        hiddenId: 'out-explorer-filter-category',
        btnId: 'out-explorer-cat-btn',
        menuId: 'out-explorer-cat-menu',
        searchId: 'out-explorer-cat-search',
        statusId: 'out-explorer-cat-status',
        listId: 'out-explorer-cat-list',
    });

    const indiaSubsecCatPicker = createCategoryPicker({
        hiddenId: 'subsec-ind-category',
        btnId: 'subsec-ind-cat-btn',
        menuId: 'subsec-ind-cat-menu',
        searchId: 'subsec-ind-cat-search',
        statusId: 'subsec-ind-cat-status',
        listId: 'subsec-ind-cat-list',
    });

    const outSubsecCatPicker = createCategoryPicker({
        hiddenId: 'subsec-out-category',
        btnId: 'subsec-out-cat-btn',
        menuId: 'subsec-out-cat-menu',
        searchId: 'subsec-out-cat-search',
        statusId: 'subsec-out-cat-status',
        listId: 'subsec-out-cat-list',
    });

    const indiaSubPicker = createSubcategoryPicker({
        hiddenId: 'explorer-filter-sub',
        btnId: 'explorer-sub-btn',
        menuId: 'explorer-sub-menu',
        searchId: 'explorer-sub-search',
        statusId: 'explorer-sub-status',
        listId: 'explorer-sub-list',
        sectorId: 'explorer-filter-sector',
        categoryId: 'explorer-filter-category',
        endpoint: '/api/india/subcategories',
        countField: 'total_ideas',
        pageSize: 50000,
        expectedLabel: '20,000+ India ideas',
        onSelect: () => previewIndiaPendingFilters(),
    });

    const outSubPicker = createSubcategoryPicker({
        hiddenId: 'out-explorer-filter-sub',
        btnId: 'out-explorer-sub-btn',
        menuId: 'out-explorer-sub-menu',
        searchId: 'out-explorer-sub-search',
        statusId: 'out-explorer-sub-status',
        listId: 'out-explorer-sub-list',
        sectorId: 'out-explorer-filter-sector',
        categoryId: 'out-explorer-filter-category',
        endpoint: '/api/international/subcategories?only_active=true',
        countField: 'international_ideas_count',
        pageSize: 5000,
        expectedLabel: 'global ideas',
        onSelect: () => previewOutPendingFilters(),
    });

    const cmpCatPickerA = createCategoryPicker({
        hiddenId: 'cmp-cat-value-a',
        btnId: 'cmp-cat-btn-a',
        menuId: 'cmp-cat-menu-a',
        searchId: 'cmp-cat-search-a',
        statusId: 'cmp-cat-status-a',
        listId: 'cmp-cat-list-a',
        hideAllOption: true,
        placeholder: 'Select Category A...',
    });

    const cmpCatPickerB = createCategoryPicker({
        hiddenId: 'cmp-cat-value-b',
        btnId: 'cmp-cat-btn-b',
        menuId: 'cmp-cat-menu-b',
        searchId: 'cmp-cat-search-b',
        statusId: 'cmp-cat-status-b',
        listId: 'cmp-cat-list-b',
        hideAllOption: true,
        placeholder: 'Select Category B...',
    });

    const cmpSubCatFilterPickerA = createCategoryPicker({
        hiddenId: 'cmp-sub-cat-value-a',
        btnId: 'cmp-sub-cat-btn-a',
        menuId: 'cmp-sub-cat-menu-a',
        searchId: 'cmp-sub-cat-search-a',
        statusId: 'cmp-sub-cat-status-a',
        listId: 'cmp-sub-cat-list-a',
        placeholder: 'All Categories',
    });

    const cmpSubCatFilterPickerB = createCategoryPicker({
        hiddenId: 'cmp-sub-cat-value-b',
        btnId: 'cmp-sub-cat-btn-b',
        menuId: 'cmp-sub-cat-menu-b',
        searchId: 'cmp-sub-cat-search-b',
        statusId: 'cmp-sub-cat-status-b',
        listId: 'cmp-sub-cat-list-b',
        placeholder: 'All Categories',
    });

    const cmpSubPickerA = createSubcategoryPicker({
        hiddenId: 'cmp-sub-value-a',
        btnId: 'cmp-sub-btn-a',
        menuId: 'cmp-sub-menu-a',
        searchId: 'cmp-sub-search-a',
        statusId: 'cmp-sub-status-a',
        listId: 'cmp-sub-list-a',
        categoryId: 'cmp-sub-cat-value-a',
        endpoint: '/api/india/subcategories',
        countField: 'total_ideas',
        pageSize: 500,
        expectedLabel: '20,000+ India ideas',
        hideAllOption: true,
        placeholder: 'Select Subcategory A...',
        onSelect: () => refreshSubcategoryComparison(),
    });

    const cmpSubPickerB = createSubcategoryPicker({
        hiddenId: 'cmp-sub-value-b',
        btnId: 'cmp-sub-btn-b',
        menuId: 'cmp-sub-menu-b',
        searchId: 'cmp-sub-search-b',
        statusId: 'cmp-sub-status-b',
        listId: 'cmp-sub-list-b',
        categoryId: 'cmp-sub-cat-value-b',
        endpoint: '/api/india/subcategories',
        countField: 'total_ideas',
        pageSize: 500,
        expectedLabel: '20,000+ India ideas',
        hideAllOption: true,
        placeholder: 'Select Subcategory B...',
        onSelect: () => refreshSubcategoryComparison(),
    });

    function parseInvestmentINR(text) {
        const s = String(text || '').trim();
        if (!s || /not verified|^(?:n\/a|na|none)$/i.test(s)) return null;
        const parenMatch = s.match(/\(([^)]*(?:lakh|lac|cr|crore|thousand|k|₹)[^)]*)\)/i);
        const target = parenMatch ? parenMatch[1] : s;
        const amountRe = /(?:(rs\.?|inr|usd|eur|gbp|jpy|₹|\$|€|£|¥)\s*)?(\d[\d,]*(?:\.\d+)?)\s*(crores?|cr\.?|lakhs?|lacs?|l\b|thousands?|k\b)?/gi;

        const unitMult = (unit, curr) => {
            const u = String(unit || '').trim().toLowerCase().replace(/\.$/, '');
            const c = String(curr || '').trim().toLowerCase();
            if (u === 'cr' || u === 'crore' || u === 'crores') return 10000000;
            if (u === 'l' || u === 'lakh' || u === 'lakhs' || u === 'lac' || u === 'lacs') return 100000;
            if (u === 'k' || u === 'thousand' || u === 'thousands') return 1000;
            if (c === 'usd' || c === '$') return 85;
            if (c === 'eur' || c === '€') return 92;
            if (c === 'gbp' || c === '£') return 107;
            if (c === 'jpy' || c === '¥') return 0.56;
            return 1;
        };

        const parseFrom = str => {
            const items = [];
            let m;
            amountRe.lastIndex = 0;
            while ((m = amountRe.exec(str)) !== null) {
                const num = parseFloat(m[2].replace(/,/g, ''));
                if (!Number.isFinite(num) || num <= 0) continue;
                items.push({ curr: m[1] || '', num, unit: m[3] || '', mult: unitMult(m[3], m[1]) });
                if (items.length >= 2) break;
            }
            return items;
        };

        let parsed = parseFrom(target);
        if (!parsed.length && parenMatch) parsed = parseFrom(s);
        if (!parsed.length) return null;
        if (parsed.length === 1) {
            const p = parsed[0];
            if (p.mult === 1 && p.num < 1000) return p.num * 100000;
            return p.num * p.mult;
        }
        const p1 = parsed[0];
        const p2 = parsed[1];
        if (!p1.unit && p2.unit && p1.num < 1000 && /^(?:|₹|rs\.?|inr)$/i.test(p1.curr.trim())) {
            p1.mult = p2.mult;
        }
        return (p1.num * p1.mult + p2.num * p2.mult) / 2;
    }

    function bucketizeInvestments(items, fieldName, isIntl) {
        const buckets = isIntl
            ? { '< $25k / ₹20L': 0, '₹20L–₹50L': 0, '₹50L–₹1Cr': 0, '₹1Cr–₹5Cr': 0, '> ₹5Cr': 0 }
            : { '< ₹5L': 0, '₹5L–₹10L': 0, '₹10L–₹25L': 0, '₹25L–₹50L': 0, '₹50L–₹1Cr': 0, '> ₹1Cr': 0 };
        const vals = [];
        items.forEach(item => {
            const v = parseInvestmentINR(item[fieldName] || item.investment_required || item.original_investment);
            if (v === null || v <= 0) return;
            vals.push(v);
            if (isIntl) {
                if (v < 2000000) buckets['< $25k / ₹20L']++;
                else if (v < 5000000) buckets['₹20L–₹50L']++;
                else if (v < 10000000) buckets['₹50L–₹1Cr']++;
                else if (v < 50000000) buckets['₹1Cr–₹5Cr']++;
                else buckets['> ₹5Cr']++;
            } else {
                if (v < 500000) buckets['< ₹5L']++;
                else if (v < 1000000) buckets['₹5L–₹10L']++;
                else if (v < 2500000) buckets['₹10L–₹25L']++;
                else if (v < 5000000) buckets['₹25L–₹50L']++;
                else if (v < 10000000) buckets['₹50L–₹1Cr']++;
                else buckets['> ₹1Cr']++;
            }
        });
        vals.sort((a, b) => a - b);
        const min = vals.length ? vals[0] : 0;
        const max = vals.length ? vals[vals.length - 1] : 0;
        const avg = vals.length ? vals.reduce((acc, x) => acc + x, 0) / vals.length : 0;
        return { buckets, min, max, avg, parsedCount: vals.length };
    }

    function formatCurrencyShort(val) {
        if (!val || !Number.isFinite(val) || val <= 0) return 'N/A';
        if (typeof window.formatINR === 'function') return window.formatINR(val);
        if (val >= 10000000) return '₹' + (val / 10000000).toFixed(2) + ' Cr';
        if (val >= 100000) return '₹' + (val / 100000).toFixed(2) + ' L';
        return '₹' + Math.round(val).toLocaleString('en-IN');
    }

    // =========================================================================
    // SECTION 1: INDIAN DOMESTIC BUSINESS IDEAS (`business_ideas` via /api/india/*)
    // =========================================================================
    async function updateIndiaSubcategoryDropdown() {
        return indiaSubPicker.ensureLoaded();
    }

    async function refreshIndiaDashboard() {
        const lim = getUserSubscriptionLimits();
        if (!lim.isSubscriptionActive || lim.allowedSection === 'international') return;
        if (state.indiaDashboardPromise) return state.indiaDashboardPromise;
        state.indiaDashboardPromise = (async () => {
        try {
            const [stats, catRes, subRes, locRes, optRes] = await Promise.all([
                apiJson('/api/india/statistics'),
                apiJson('/api/india/categories'),
                apiJson('/api/india/subcategories?limit=100'),
                apiJson('/api/india/locations'),
                apiJson('/api/india/filter-options').catch(() => null),
            ]);
            state.indiaStats = stats;
            state.indiaLocations = locRes || { states: [], cities: [] };
            state.indiaFilterOptions = optRes;
            state.indiaSubcategories = subRes.subcategories || [];
            state.indiaSubcategoryCache = {};

            const setText = (id, text) => {
                const el = document.getElementById(id);
                if (el) el.textContent = text;
            };
            const setStyleWidth = (id, pct) => {
                const el = document.getElementById(id);
                if (el) el.style.width = `${Math.max(0, Math.min(100, pct))}%`;
            };

            const total = Number(stats.total_indian_ideas || 0);
            setText('kpi-total-ideas', fmtNum(total));
            setText('kpi-inv-opps', fmtNum(stats.total_investment_opportunities || total));
            setText('kpi-total-sectors', fmtNum(stats.total_economic_sectors || 0));
            setText('kpi-total-categories', fmtNum(stats.total_categories || 0));
            setText('kpi-recent-added', fmtNum(stats.recently_added_count || 0));
            setText('kpi-total-subcategories', fmtNum(stats.total_subcategories || 0));
            setText('kpi-micro-cnt', fmtNum(stats.micro_cnt || 0));
            setText('kpi-small-cnt', fmtNum(stats.small_cnt || 0));
            setText('kpi-med-cnt', fmtNum(stats.med_cnt || 0));

            const aiPct = Number(stats.ai_pct || 0);
            const robotPct = Number(stats.robot_pct || 0);
            const nonAiPct = total ? (100 - aiPct).toFixed(2) : '0.00';
            const nonRobotPct = total ? (100 - robotPct).toFixed(2) : '0.00';

            setText('kpi-ai-cnt', fmtNum(stats.ai_enabled || 0));
            setText('kpi-ai-pct', `${aiPct}% AI`);
            setText('kpi-non-ai-pct', `${nonAiPct}% Conventional`);
            setStyleWidth('kpi-ai-bar', aiPct);

            setText('kpi-robot-cnt', fmtNum(stats.robots_used || 0));
            setText('kpi-robot-pct', `${robotPct}% Robotics`);
            setText('kpi-non-robot-pct', `${nonRobotPct}% Non-Robotics`);
            setStyleWidth('kpi-robot-bar', robotPct);

            setText('india-overview-sub', `Live MySQL Table: business_ideas (${fmtNum(total)} records across ${fmtNum(stats.total_categories || 0)} categories & ${fmtNum(stats.total_economic_sectors || 0)} economic sectors).`);

            // Page 5 Tech KPIs & dynamic concentration insight
            setText('tech-ai-cnt', fmtNum(stats.ai_enabled || 0));
            setText('tech-ai-sub', `${aiPct}% AI Adoption`);
            setText('tech-non-ai-cnt', fmtNum(stats.non_ai || 0));
            setText('tech-non-ai-sub', `${nonAiPct}% Manual & Semi-Automated`);
            setText('tech-robot-cnt', fmtNum(stats.robots_used || 0));
            setText('tech-robot-sub', `${robotPct}% Physical Automation`);

            const topRobotsCat = (stats.top_categories || []).slice().sort((a, b) => Number(b.robots || 0) - Number(a.robots || 0))[0];
            const totalRobots = Number(stats.robots_used || 0);
            const concPct = (totalRobots > 0 && topRobotsCat) ? ((Number(topRobotsCat.robots || 0) / totalRobots) * 100).toFixed(1) : '0.0';
            setText('tech-robot-conc', `${concPct}%`);
            setText('tech-robot-conc-sub', topRobotsCat ? `Top: ${topRobotsCat.category}` : 'Across Active Categories');

            const topAiCat = (stats.top_categories || []).slice().sort((a, b) => Number(b.ai || 0) - Number(a.ai || 0))[0];
            setText('tech-insight-text', `Live MySQL analysis of ${fmtNum(total)} Indian records: ${fmtNum(stats.ai_enabled || 0)} (${aiPct}%) leverage AI—led by ${topAiCat ? `${topAiCat.category} (${fmtNum(topAiCat.ai)} ideas)` : 'technology sectors'}—while physical robotics (${fmtNum(totalRobots)} ideas, ${robotPct}%) is concentrated in ${topRobotsCat ? `${topRobotsCat.category} (${concPct}%)` : 'industrial segments'}.`);

            const schemaInd = document.getElementById('schema-badge-ind');
            if (schemaInd) schemaInd.innerHTML = `<i class="fa-solid fa-table text-success me-2"></i>business_ideas: ${fmtNum(total)}`;

            // Populate Dropdowns once / keep up to date
            const sectors = stats.sectors || [];
            populateSelect('explorer-filter-sector', sectors, 'All Sectors', 'All');

            const rawCats = catRes.categories || [];
            const cats = rawCats.map(c => ({
                value: c.category,
                label: `${c.category} (${fmtNum(c.total_ideas)})`,
                sector: c.economic_sector || '',
                count: Number(c.total_ideas || 0),
            }));
            const currentSec = document.getElementById('explorer-filter-sector')?.value || 'All';
            if (currentSec === 'All') {
                indiaExplorerCatPicker.setCategories(cats);
            }
            indiaSubsecCatPicker.setCategories(cats);
            populateSelect('inv-filter-category', cats, `All Categories (${cats.length})`, 'All');
            populateSelect('gov-filter-category', cats, `All Categories (${cats.length})`, 'All');
            populateSelect('loc-filter-category', cats, `All Categories (${cats.length})`, 'All');

            const states = (locRes.states || []).map(s => ({
                value: s.state,
                label: `${s.state} (${fmtNum(s.total_ideas)})`,
            }));
            populateSelect('explorer-filter-state', states, 'All States', 'All');

            const cities = (locRes.cities || []).map(c => ({
                value: c.city,
                label: `${c.city} (${fmtNum(c.total_ideas)})`,
            }));
            populateSelect('explorer-filter-city', cities, 'All Cities', 'All');

            const btypes = stats.business_types || [];
            populateSelect('explorer-filter-type', btypes, 'All Business Types', 'All');
            if (optRes) {
                populateSelect('explorer-filter-area', optRes.areas || [], 'All Areas', 'All');
                populateSelect('explorer-filter-finance', optRes.finance_sources || [], 'All Finance', 'All');
                populateSelect('explorer-filter-tech', optRes.technologies || [], 'All Tech', 'All');
            }
            if (state.lastKnownIndiaCount !== null && state.lastKnownIndiaCount !== total) {
                indiaSubPicker.reload();
            } else {
                await updateIndiaSubcategoryDropdown();
            }
            state.lastKnownIndiaCount = total;

            // Populate Section 1 Breakdown Tables (Category, Subcategory, State, City, Recently Added)
            const catBody = document.getElementById('india-cat-table-body');
            if (catBody) {
                const catRows = (catRes.categories || []).slice(0, 50);
                catBody.innerHTML = catRows.length
                    ? catRows.map(c => `<tr><td class="fw-semibold">${escHtml(c.category)}</td><td>${escHtml(c.economic_sector || '')}</td><td><span class="badge bg-primary-subtle text-primary">${fmtNum(c.total_ideas)}</span></td><td>${fmtNum(c.subcategories_count || 0)}</td><td>${fmtNum(c.ai_enabled || 0)}</td></tr>`).join('')
                    : '<tr><td colspan="5" class="text-center text-muted py-3">No Indian categories found.</td></tr>';
            }
            const subBody = document.getElementById('india-sub-table-body');
            if (subBody) {
                const subRows = (subRes.subcategories || []).slice(0, 50);
                subBody.innerHTML = subRows.length
                    ? subRows.map(s => `<tr style="cursor:pointer;" class="sub-jump-ind" data-cat="${escHtml(s.category || '')}" data-sub="${escHtml(s.subcategory || '')}">
                        <td class="fw-semibold text-primary">${escHtml(s.subcategory)}</td>
                        <td>${escHtml(s.category || '')}</td>
                        <td>${escHtml(s.economic_sector || '')}</td>
                        <td><span class="badge bg-success-subtle text-success">${fmtNum(s.total_ideas)}</span></td>
                    </tr>`).join('')
                    : '<tr><td colspan="4" class="text-center text-muted py-3">No Indian subcategories found.</td></tr>';
                subBody.querySelectorAll('.sub-jump-ind').forEach(tr => {
                    tr.addEventListener('click', () => openSubcategorySection('india', tr.dataset.cat, tr.dataset.sub));
                });
            }
            const stBody = document.getElementById('india-state-table-body');
            if (stBody) {
                const stRows = locRes.states || [];
                stBody.innerHTML = stRows.length
                    ? stRows.map(s => `<tr><td class="fw-semibold">${escHtml(s.state)}</td><td><span class="badge bg-primary-subtle text-primary">${fmtNum(s.total_ideas)}</span></td><td>${fmtNum(s.categories_count || 0)}</td></tr>`).join('')
                    : '<tr><td colspan="3" class="text-center text-muted py-3">No state distribution available.</td></tr>';
            }
            const ctBody = document.getElementById('india-city-table-body');
            if (ctBody) {
                const ctRows = locRes.cities || [];
                ctBody.innerHTML = ctRows.length
                    ? ctRows.map(c => `<tr><td class="fw-semibold">${escHtml(c.city)}</td><td>${escHtml(c.state || '')}</td><td><span class="badge bg-info-subtle text-info">${fmtNum(c.total_ideas)}</span></td><td>${fmtNum(c.categories_count || 0)}</td></tr>`).join('')
                    : '<tr><td colspan="4" class="text-center text-muted py-3">No city distribution available.</td></tr>';
            }
            const recBody = document.getElementById('india-recent-table-body');
            if (recBody) {
                const recRows = stats.recently_added_ideas || [];
                recBody.innerHTML = recRows.length
                    ? recRows.map(r => `<tr><td class="text-muted">#${escHtml(r.sr_no || r.id)}</td><td class="fw-semibold">${escHtml(r.business_name || r.subcategory)}</td><td>${escHtml(r.category || '')}</td><td class="small">${escHtml([r.source_city, r.source_state].filter(Boolean).join(', '))}</td><td><span class="inv-pill">${escHtml(String(r.investment_required || 'N/A').split('(')[0])}</span></td><td><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIndiaIdeaModal(${Number(r.id)})">View</button></td></tr>`).join('')
                    : '<tr><td colspan="6" class="text-center text-muted py-3">No recent Indian ideas found.</td></tr>';
            }

            renderIndiaOverviewChartsLive(stats);
            renderIndiaTechChartsLive(stats);
            if (!getIndiaExplorerState().hasFilters) {
                renderIndiaFilterPrompt(false);
            }
            showConnectionBanner(null);
        } catch (err) {
            console.error('[LiveMatrix] India dashboard error:', err);
            showConnectionBanner(`Start or restart the backend server on http://127.0.0.1:8000 (${err.message}).`);
        } finally {
            state.indiaDashboardPromise = null;
        }
        })();
        return state.indiaDashboardPromise;
    }

    function renderIndiaOverviewChartsLive(stats) {
        if (!window.Chart || !stats) return;
        const { text, grid } = chartColors();

        destroyChart('topCat');
        const c1 = document.getElementById('chart-top-categories')?.getContext('2d');
        const top10 = (stats.top_categories || []).slice(0, 10);
        if (c1) {
            setChart('topCat', new Chart(c1, {
                type: 'bar',
                data: {
                    labels: top10.map(c => c.category.length > 24 ? c.category.slice(0, 21) + '...' : c.category),
                    datasets: [{
                        label: 'Business Ideas (MySQL)',
                        data: top10.map(c => Number(c.total || 0)),
                        backgroundColor: '#2563eb',
                        borderRadius: 6,
                    }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { display: false } },
                    scales: {
                        x: { ticks: { color: text, font: { size: 10 } }, grid: { display: false } },
                        y: { ticks: { color: text }, grid: { color: grid } },
                    },
                },
            }));
        }

        destroyChart('scaleDist');
        const c2 = document.getElementById('chart-scale-distribution')?.getContext('2d');
        const scales = stats.scales || [];
        if (c2) {
            setChart('scaleDist', new Chart(c2, {
                type: 'doughnut',
                data: {
                    labels: scales.map(s => s.scale),
                    datasets: [{
                        data: scales.map(s => Number(s.count || 0)),
                        backgroundColor: ['#2563eb', '#0d9488', '#f59e0b', '#8b5cf6'],
                    }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { position: 'bottom', labels: { color: text } } },
                },
            }));
        }
    }

    function renderIndiaTechChartsLive(stats) {
        if (!window.Chart || !stats) return;
        const { text } = chartColors();

        destroyChart('aiDist');
        const c1 = document.getElementById('chart-ai-distribution')?.getContext('2d');
        if (c1) {
            const ai = Number(stats.ai_enabled || 0);
            const nonAi = Number(stats.non_ai || 0);
            setChart('aiDist', new Chart(c1, {
                type: 'doughnut',
                data: {
                    labels: [`AI Enabled (${fmtNum(ai)})`, `Non-AI (${fmtNum(nonAi)})`],
                    datasets: [{ data: [ai, nonAi], backgroundColor: ['#3b82f6', '#cbd5e1'] }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { position: 'bottom', labels: { color: text } } },
                },
            }));
        }

        destroyChart('robotDist');
        const c2 = document.getElementById('chart-robotics-distribution')?.getContext('2d');
        if (c2) {
            const rob = Number(stats.robots_used || 0);
            const nonRob = Number(stats.non_robots || 0);
            setChart('robotDist', new Chart(c2, {
                type: 'doughnut',
                data: {
                    labels: [`Robotics Used (${fmtNum(rob)})`, `No Robotics (${fmtNum(nonRob)})`],
                    datasets: [{ data: [rob, nonRob], backgroundColor: ['#f59e0b', '#cbd5e1'] }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { position: 'bottom', labels: { color: text } } },
                },
            }));
        }
    }

    function renderActiveFilterBadges(boxId, pairs, emptyHtml) {
        const box = document.getElementById(boxId);
        if (!box) return;
        const active = pairs.filter(([, val]) => val && val !== 'All');
        if (!active.length) {
            box.innerHTML = emptyHtml;
            return;
        }
        box.innerHTML = '<span class="fw-semibold text-primary me-1">Selected Filters:</span>' +
            active.map(([lbl, val]) => {
                const displayVal = (lbl === 'Investment' && INVESTMENT_RANGE_LABELS[val])
                    ? INVESTMENT_RANGE_LABELS[val]
                    : val;
                return `<span class="badge bg-primary-subtle text-primary border border-primary-subtle">${escHtml(lbl)}: ${escHtml(displayVal)}</span>`;
            }).join(' ');
    }

    function setDownloadExcelButton(btnId, visible, totalCount = 0) {
        const btn = document.getElementById(btnId);
        if (!btn) return;
        if (!visible || totalCount <= 0) {
            btn.classList.add('d-none');
            btn.disabled = true;
            btn.innerHTML = '<i class="fa-solid fa-file-excel me-1"></i>Download Excel';
            return;
        }
        btn.classList.remove('d-none');
        btn.disabled = false;
        btn.innerHTML = `<i class="fa-solid fa-file-excel me-1"></i>Download Excel (${fmtNum(totalCount)})`;
        btn.title = `Download all ${fmtNum(totalCount)} filtered MySQL records as Excel (.xlsx)`;
    }

    async function downloadFilteredExcel(cfg) {
        const st = cfg.getState();
        const lim = getUserSubscriptionLimits();
        const hasQuotaFilter = lim.isStandardUser && (lim.maxIdeas > 0 || lim.allowedScale.toLowerCase() !== 'all');
        if (!st.hasFilters && !hasQuotaFilter) {
            cfg.renderPrompt(true);
            return;
        }
        const btn = document.getElementById(cfg.btnId);
        const origHtml = btn ? btn.innerHTML : '';
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status"></span>Preparing Excel...';
        }
        try {
            const params = cfg.buildParams(st);
            params.set('filtered', '1');
            const res = await fetch(`${API_BASE}${cfg.endpoint}?${params.toString()}`, { credentials: 'include' });
            if (res.status === 401) {
                if (window.AuthPortal && typeof window.AuthPortal.onUnauthorized === 'function') {
                    window.AuthPortal.onUnauthorized();
                }
                throw new Error('Authentication required. Please log in again.');
            }
            if (!res.ok) {
                let errMsg = `HTTP ${res.status}`;
                try {
                    const errJson = await res.json();
                    errMsg = errJson.error || errJson.message || errMsg;
                } catch (_e) {}
                throw new Error(errMsg);
            }
            const blob = await res.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = cfg.filename;
            document.body.appendChild(a);
            a.click();
            a.remove();
            URL.revokeObjectURL(url);
        } catch (err) {
            alert(`Excel download failed: ${err.message}`);
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerHTML = origHtml || '<i class="fa-solid fa-file-excel me-1"></i>Download Excel';
            }
        }
    }

    function buildIndiaExplorerParams(st) {
        const params = new URLSearchParams();
        if (st.search) params.set('search', st.search);
        if (st.sector !== 'All') params.set('sector', st.sector);
        if (st.category !== 'All') params.set('category', st.category);
        if (st.subcategory !== 'All') params.set('subcategory', st.subcategory);
        if (st.scale !== 'All') params.set('scale', st.scale);
        if (st.stateName !== 'All') params.set('state', st.stateName);
        if (st.cityName !== 'All') params.set('city', st.cityName);
        if (st.locationKw) params.set('location', st.locationKw);
        if (st.area !== 'All') params.set('area', st.area);
        if (st.finance !== 'All') params.set('source_of_finance', st.finance);
        if (st.tech !== 'All') params.set('technology', st.tech);
        if (st.businessType !== 'All') params.set('business_type', st.businessType);
        if (st.inv && st.inv !== 'All') params.set('investment', st.inv);
        if (st.ai !== 'All') params.set('ai', st.ai);
        if (st.robots !== 'All') params.set('robots', st.robots);
        params.set('sort_by', st.sortBy);
        params.set('sort_dir', st.sortDir);
        return params;
    }

    function buildOutExplorerParams(st) {
        const params = new URLSearchParams();
        if (st.search) params.set('search', st.search);
        if (st.country !== 'All') params.set('country', st.country);
        if (st.sector !== 'All') params.set('sector', st.sector);
        if (st.category !== 'All') params.set('category', st.category);
        if (st.sub !== 'All') params.set('subcategory', st.sub);
        if (st.scale !== 'All') params.set('scale', st.scale);
        if (st.adapt !== 'All') params.set('adaptation', st.adapt);
        if (st.currency !== 'All') params.set('currency', st.currency);
        if (st.inv && st.inv !== 'All') params.set('investment', st.inv);
        if (st.locationKw) params.set('location', st.locationKw);
        if (st.tech !== 'All') params.set('technology', st.tech);
        if (st.ai !== 'All') params.set('ai', st.ai);
        if (st.robots !== 'All') params.set('robots', st.robots);
        params.set('sort_by', st.sortBy);
        params.set('sort_dir', st.sortDir);
        return params;
    }

    function syncTopExportLink(linkId, endpoint, hasFilters, buildParams, st) {
        const a = document.getElementById(linkId);
        if (!a) return;
        if (hasFilters) {
            const p = buildParams(st);
            p.set('filtered', '1');
            a.href = `${API_BASE}${endpoint}?${p.toString()}`;
        } else {
            a.href = `${API_BASE}${endpoint}`;
        }
    }

    function renderFilterPromptState(cfg) {
        const headEl = document.getElementById(cfg.headId);
        if (headEl) {
            headEl.innerHTML = '<i class="fa-solid fa-table text-primary me-2"></i>Detailed Business Ideas Table';
        }
        if (cfg.downloadBtnId) setDownloadExcelButton(cfg.downloadBtnId, false, 0);
        const availText = cfg.availableCount > 0 ? ` (${fmtNum(cfg.availableCount)} MySQL records available)` : '';
        const cntEl = document.getElementById(cfg.countId);
        if (cntEl) {
            cntEl.textContent = `No filter selected — select a filter & click Apply Filter${availText}`;
        }
        const pageEl = document.getElementById(cfg.pageStatusId);
        if (pageEl) pageEl.textContent = 'Select a filter & click Apply Filter';
        const prevBtn = document.getElementById(cfg.prevBtnId);
        const nextBtn = document.getElementById(cfg.nextBtnId);
        if (prevBtn) prevBtn.disabled = true;
        if (nextBtn) nextBtn.disabled = true;

        renderActiveFilterBadges(
            cfg.badgesId,
            [],
            cfg.warned
                ? '<span class="text-warning fw-semibold"><i class="fa-solid fa-circle-exclamation me-1"></i>Please select at least one filter above, then click Apply Filter to display matching records.</span>'
                : '<span>Select one or more filters above and click <strong>Apply Filter</strong> to show matching MySQL records.</span>'
        );

        const tbody = document.getElementById(cfg.tbodyId);
        if (tbody) {
            tbody.innerHTML = `<tr><td colspan="9" class="text-center text-muted py-5">
                <div class="mb-2"><i class="fa-solid fa-filter fs-3 text-primary opacity-75"></i></div>
                <div class="fw-semibold mb-1">${cfg.warned ? 'Please select at least one filter first.' : 'No filter selected yet.'}</div>
                <div class="small">Choose filters (Category, Subcategory, Scale, Investment, Location, AI, Robots, etc.) and click <strong>Apply Filter</strong> to view information in the Detailed Business Ideas Table.</div>
            </td></tr>`;
        }
    }

    function getIndiaExplorerState() {
        const val = id => (document.getElementById(id)?.value || '').trim();
        const search = val('explorer-search');
        const sector = val('explorer-filter-sector') || 'All';
        const category = val('explorer-filter-category') || 'All';
        const subcategory = val('explorer-filter-sub') || 'All';
        const scale = val('explorer-filter-scale') || 'All';
        const stateName = val('explorer-filter-state') || 'All';
        const cityName = val('explorer-filter-city') || 'All';
        const locationKw = val('explorer-filter-location');
        const area = val('explorer-filter-area') || 'All';
        const finance = val('explorer-filter-finance') || 'All';
        const tech = val('explorer-filter-tech') || 'All';
        const businessType = val('explorer-filter-type') || 'All';
        const inv = val('explorer-filter-inv') || 'All';
        const ai = val('explorer-filter-ai') || 'All';
        const robots = val('explorer-filter-robots') || 'All';
        const sortBy = val('explorer-sort-by') || state.indiaSortBy || 'id';
        const sortDir = val('explorer-sort-dir') || state.indiaSortDir || 'desc';

        const filterPairs = [
            ['Sector', sector],
            ['Category', category],
            ['Subcategory', subcategory],
            ['Business Type', businessType],
            ['Scale', scale],
            ['Investment', inv],
            ['State', stateName],
            ['City', cityName],
            ['Location', locationKw],
            ['Area', area],
            ['Finance', finance],
            ['Technology', tech],
            ['AI', ai],
            ['Robots', robots],
            ['Search', search],
        ];
        const hasFilters = filterPairs.some(([, v]) => v && v !== 'All');
        return {
            search, sector, category, subcategory, scale, stateName, cityName,
            locationKw, area, finance, tech, businessType, inv, ai, robots,
            sortBy, sortDir, filterPairs, hasFilters,
        };
    }

    function renderIndiaFilterPrompt(warned = false) {
        syncTopExportLink('link-export-india-top', '/api/india/export', false);
        renderFilterPromptState({
            headId: 'explorer-table-heading',
            countId: 'explorer-table-count',
            pageStatusId: 'pagination-status',
            prevBtnId: 'btn-prev-page',
            nextBtnId: 'btn-next-page',
            badgesId: 'explorer-applied-filters',
            tbodyId: 'table-explorer-body',
            downloadBtnId: 'btn-download-india-excel',
            availableCount: Number(state.indiaStats?.total_indian_ideas || 0),
            warned,
        });
    }

    function previewIndiaPendingFilters() {
        const st = getIndiaExplorerState();
        if (!st.hasFilters) {
            renderIndiaFilterPrompt(false);
            return;
        }
        renderActiveFilterBadges('explorer-applied-filters', st.filterPairs, '');
        const box = document.getElementById('explorer-applied-filters');
        if (box) {
            box.insertAdjacentHTML('beforeend', ' <span class="badge bg-warning-subtle text-warning border border-warning-subtle">Click Apply Filter to load</span>');
        }
    }

    async function refreshIndiaExplorer(page, opts = {}) {
        if (typeof page === 'number' && page >= 1) state.indiaPage = page;
        const st = getIndiaExplorerState();

        const lim = getUserSubscriptionLimits();
        const hasQuotaFilter = lim.isStandardUser && (lim.maxIdeas > 0 || lim.allowedScale.toLowerCase() !== 'all');
        if (!st.hasFilters && !hasQuotaFilter) {
            state.indiaTotal = 0;
            renderIndiaFilterPrompt(Boolean(opts.fromApply));
            return;
        }

        syncTopExportLink('link-export-india-top', '/api/india/export', st.hasFilters, buildIndiaExplorerParams, st);
        const params = buildIndiaExplorerParams(st);
        params.set('limit', String(state.indiaPageSize));
        params.set('offset', String((state.indiaPage - 1) * state.indiaPageSize));

        const headEl = document.getElementById('explorer-table-heading');
        if (headEl) {
            const suffix = st.subcategory !== 'All'
                ? ` — ${st.subcategory}`
                : (st.category !== 'All' ? ` — ${st.category}` : '');
            headEl.innerHTML = `<i class="fa-solid fa-table text-primary me-2"></i>Detailed Business Ideas Table${suffix ? `<span class="text-primary">${escHtml(suffix)}</span>` : ''}`;
        }
        renderActiveFilterBadges('explorer-applied-filters', st.filterPairs, '');
        if (hasQuotaFilter) {
            const box = document.getElementById('explorer-applied-filters');
            if (box) {
                const quotaBadges = [];
                if (lim.maxIdeas > 0) quotaBadges.push(`<span class="badge bg-warning-subtle text-warning border border-warning-subtle">Plan Limit: ${fmtNum(lim.maxIdeas)} Ideas</span>`);
                if (lim.allowedScale.toLowerCase() !== 'all') quotaBadges.push(`<span class="badge bg-info-subtle text-info border border-info-subtle">Plan Scale: ${escHtml(lim.allowedScale)}</span>`);
                box.insertAdjacentHTML('beforeend', ' ' + quotaBadges.join(' '));
            }
        }

        const tbody = document.getElementById('table-explorer-body');
        if (tbody) {
            tbody.innerHTML = '<tr><td colspan="9" class="text-center text-muted py-4"><span class="spinner-border spinner-border-sm text-primary me-2" role="status"></span>Fetching matching Indian records from MySQL...</td></tr>';
        }

        try {
            const data = await apiJson(`/api/india/ideas?${params.toString()}`);
            const items = data.items || [];
            const total = Number(data.total || 0);
            state.indiaTotal = total;

            const startIdx = total === 0 ? 0 : (state.indiaPage - 1) * state.indiaPageSize + 1;
            const endIdx = Math.min(total, state.indiaPage * state.indiaPageSize);
            const totalPages = Math.max(1, Math.ceil(total / state.indiaPageSize));

            const cntEl = document.getElementById('explorer-table-count');
            if (cntEl) {
                const remHtml = (lim.isStandardUser && lim.maxIdeas > 0)
                    ? ` (Remaining limit: ${fmtNum(Math.max(0, lim.maxIdeas - endIdx))} of ${fmtNum(lim.maxIdeas)})`
                    : '';
                cntEl.textContent = `Showing ${fmtNum(startIdx)}-${fmtNum(endIdx)} of ${fmtNum(total)} filtered MySQL records${remHtml}`;
            }

            const pageEl = document.getElementById('pagination-status');
            if (pageEl) pageEl.textContent = `Page ${state.indiaPage} of ${fmtNum(totalPages)} (${fmtNum(total)} rows)`;

            const prevBtn = document.getElementById('btn-prev-page');
            const nextBtn = document.getElementById('btn-next-page');
            if (prevBtn) prevBtn.disabled = state.indiaPage <= 1;
            if (nextBtn) nextBtn.disabled = state.indiaPage >= totalPages;
            setDownloadExcelButton('btn-download-india-excel', total > 0, total);

            if (!tbody) return;
            if (!items.length) {
                tbody.innerHTML = `<tr><td colspan="9" class="text-center text-muted py-5">
                    <div class="mb-2"><i class="fa-solid fa-magnifying-glass fs-4 text-muted"></i></div>
                    <div class="fw-semibold mb-1">No Indian business ideas matched your selected filters.</div>
                    <div class="small mb-3">Try broadening one or more criteria or clear all filters.</div>
                    <button type="button" class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.clearIndiaFilters()"><i class="fa-solid fa-rotate-left me-1"></i>Clear Filters</button>
                </td></tr>`;
                return;
            }

            tbody.innerHTML = items.map(item => {
                const name = item.business_name || item.subcategory || 'Business Idea';
                const sub = item.subcategory && item.subcategory !== name ? `<div class="small text-muted">${escHtml(item.subcategory)}</div>` : '';
                const loc = [item.source_city, item.source_state].filter(Boolean).join(', ') || item.location || 'India';
                const invStr = item.investment_required ? String(item.investment_required).split('(')[0].trim() : 'N/A';
                const aiBadge = item.ai_implementation === 'Yes'
                    ? '<span class="badge-ai">Yes</span>'
                    : '<span class="badge bg-secondary-subtle text-secondary">No</span>';
                const robBadge = item.robots_used === 'Yes'
                    ? '<span class="badge-robot">Yes</span>'
                    : '<span class="badge bg-secondary-subtle text-secondary">No</span>';
                return `<tr>
                    <td class="text-muted fw-semibold">#${escHtml(item.sr_no || item.id)}</td>
                    <td><span class="fw-semibold">${escHtml(item.category || '')}</span><div class="small text-muted">${escHtml(item.economic_sector || '')}</div></td>
                    <td><div class="fw-semibold">${escHtml(name)}</div>${sub}</td>
                    <td><span class="badge bg-primary-subtle text-primary" style="white-space: normal; text-align: left;">${escHtml(item.scale_of_business || 'Micro')}</span></td>
                    <td><span class="inv-pill">${escHtml(invStr)}</span></td>
                    <td>${aiBadge}</td>
                    <td>${robBadge}</td>
                    <td class="small">${escHtml(loc)}</td>
                    <td><div class="d-flex gap-1"><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIndiaIdeaModal(${Number(item.id)})"><i class="fa-solid fa-eye me-1"></i>View</button>${favBtnHtml('india', item)}</div></td>
                </tr>`;
            }).join('');
        } catch (err) {
            console.error('[LiveMatrix] India explorer error:', err);
            if (tbody) tbody.innerHTML = `<tr><td colspan="9" class="text-center text-danger py-4">Failed to query MySQL /api/india/ideas: ${escHtml(err.message)}</td></tr>`;
        }
    }

    async function refreshIndiaFinancials() {
        const category = document.getElementById('inv-filter-category')?.value || 'All';
        const scale = document.getElementById('inv-filter-scale')?.value || 'All';
        const params = new URLSearchParams({ limit: '500', offset: '0' });
        if (category !== 'All') params.set('category', category);
        if (scale !== 'All') params.set('scale', scale);

        try {
            const data = await apiJson(`/api/india/ideas?${params.toString()}`);
            const items = data.items || [];
            const total = Number(data.total || items.length);
            const stats = bucketizeInvestments(items, 'investment_required', false);

            const setText = (id, txt) => {
                const el = document.getElementById(id);
                if (el) el.textContent = txt;
            };
            const avgFc = stats.avg * 0.70;
            const avgWc = stats.avg * 0.30;
            setText('inv-kpi-min', formatCurrencyShort(stats.min));
            setText('inv-kpi-max', formatCurrencyShort(stats.max));
            setText('inv-kpi-avg', formatCurrencyShort(stats.avg));
            setText('inv-kpi-count-sub', `${fmtNum(total)} MySQL Records Analyzed`);
            setText('inv-kpi-fc', formatCurrencyShort(avgFc));
            setText('inv-kpi-wc', formatCurrencyShort(avgWc));
            setText('inv-kpi-ratio', '70.0% / 30.0% (Standard Benchmark)');
            setText('inv-dynamic-summary', `Live MySQL analysis across ${fmtNum(total)} records in Category "${category}" and Scale "${scale}". Average investment is ${formatCurrencyShort(stats.avg)} with minimum entry ${formatCurrencyShort(stats.min)} and upper tier ${formatCurrencyShort(stats.max)}.`);

            if (!window.Chart) return;
            const { text, grid } = chartColors();

            destroyChart('invDist');
            const c1 = document.getElementById('chart-inv-distribution')?.getContext('2d');
            if (c1) {
                setChart('invDist', new Chart(c1, {
                    type: 'bar',
                    data: {
                        labels: Object.keys(stats.buckets),
                        datasets: [{ label: 'Business Ideas', data: Object.values(stats.buckets), backgroundColor: '#0d9488', borderRadius: 6 }],
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                        plugins: { legend: { display: false } },
                        scales: { x: { ticks: { color: text, font: { size: 10 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid } } },
                    },
                }));
            }

            destroyChart('fcWc');
            const c2 = document.getElementById('chart-fc-wc')?.getContext('2d');
            if (c2) {
                setChart('fcWc', new Chart(c2, {
                    type: 'doughnut',
                    data: {
                        labels: ['Fixed Capital (~70%)', 'Working Capital (~30%)'],
                        datasets: [{ data: [Math.round(avgFc || 70), Math.round(avgWc || 30)], backgroundColor: ['#2563eb', '#10b981'] }],
                    },
                    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'bottom', labels: { color: text } } } },
                }));
            }
        } catch (err) {
            console.error('[LiveMatrix] India financials error:', err);
        }
    }

    async function refreshIndiaSchemes() {
        const category = document.getElementById('gov-filter-category')?.value || 'All';
        const scale = document.getElementById('gov-filter-scale')?.value || 'All';
        const params = new URLSearchParams({ limit: '50', offset: '0' });
        if (category !== 'All') params.set('category', category);
        if (scale !== 'All') params.set('scale', scale);

        const tbody = document.getElementById('gov-table-ideas-body');
        try {
            const data = await apiJson(`/api/india/ideas?${params.toString()}`);
            const items = data.items || [];
            const total = Number(data.total || 0);

            const firstValid = (field, fallback) => {
                for (const it of items) {
                    const v = String(it[field] || '').trim();
                    if (v && !/information not verified/i.test(v)) return v;
                }
                return fallback;
            };
            const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };

            setText('gov-card-policy', firstValid('government_policies', firstValid('government_schemes', 'MSME Act & Industrial Promotion Policy')));
            setText('gov-card-subsidy', firstValid('government_subsidies', 'PMEGP / State Industrial Capital Subsidy'));
            setText('gov-card-loan', firstValid('bank_loan_facilities', 'SIDBI / Mudra / MSME Term Loan & Working Capital'));
            setText('gov-card-docs', firstValid('documents_required', 'Udyam Registration, PAN, GSTIN, Detailed Project Report'));
            setText('gov-table-count', `Showing top ${items.length} of ${fmtNum(total)} MySQL records for "${category}" (${scale})`);

            if (!tbody) return;
            if (!items.length) {
                tbody.innerHTML = '<tr><td colspan="8" class="text-center text-muted py-4">No matching scheme records in MySQL.</td></tr>';
                return;
            }
            tbody.innerHTML = items.map(it => {
                const pol = it.government_policies || it.government_schemes || 'State & Central MSME Policy';
                const sub = it.government_subsidies || 'Capital & Interest Subsidy';
                const loan = it.bank_loan_facilities || 'MSME Term Loan';
                return `<tr>
                    <td class="text-muted fw-semibold">#${escHtml(it.sr_no || it.id)}</td>
                    <td><div class="fw-semibold">${escHtml(it.business_name || it.subcategory)}</div><div class="small text-muted">${escHtml(it.category || '')}</div></td>
                    <td><span class="badge bg-primary-subtle text-primary">${escHtml(it.scale_of_business || 'Micro')}</span></td>
                    <td><span class="inv-pill">${escHtml(String(it.investment_required || 'N/A').split('(')[0])}</span></td>
                    <td class="small">${escHtml(pol)}</td>
                    <td class="small">${escHtml(sub)}</td>
                    <td class="small">${escHtml(loan)}</td>
                    <td><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIndiaIdeaModal(${Number(it.id)})">Details</button></td>
                </tr>`;
            }).join('');
        } catch (err) {
            console.error('[LiveMatrix] India schemes error:', err);
        }
    }

    async function refreshIndiaLocationOps() {
        const category = document.getElementById('loc-filter-category')?.value || 'All';
        const scale = document.getElementById('loc-filter-scale')?.value || 'All';
        const params = new URLSearchParams({ limit: '100', offset: '0' });
        if (category !== 'All') params.set('category', category);
        if (scale !== 'All') params.set('scale', scale);

        const tbody = document.getElementById('loc-table-ideas-body');
        try {
            const [ideasRes, locRes] = await Promise.all([
                apiJson(`/api/india/ideas?${params.toString()}`),
                state.indiaLocations.states.length ? Promise.resolve(state.indiaLocations) : apiJson('/api/india/locations'),
            ]);
            state.indiaLocations = locRes || state.indiaLocations;
            const items = ideasRes.items || [];
            const total = Number(ideasRes.total || 0);

            const cityCounts = {};
            const stateCounts = {};
            items.forEach(it => {
                const c = String(it.source_city || '').trim();
                const s = String(it.source_state || '').trim();
                if (c) cityCounts[c] = (cityCounts[c] || 0) + 1;
                if (s) stateCounts[s] = (stateCounts[s] || 0) + 1;
            });

            const citySorted = Object.entries(cityCounts).sort((a, b) => b[1] - a[1]);
            const stateSorted = Object.entries(stateCounts).sort((a, b) => b[1] - a[1]);

            const topCity = citySorted.length ? citySorted[0][0] : ((locRes.cities || [])[0]?.city || 'Pune');
            const topState = stateSorted.length ? stateSorted[0][0] : ((locRes.states || [])[0]?.state || 'Maharashtra');

            const firstSample = items.find(i => i.area && !/not verified/i.test(i.area)) || items[0] || {};
            const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
            setText('loc-kpi-top-city', topCity);
            setText('loc-kpi-region', `${topState} Industrial Belt`);
            setText('loc-kpi-cluster', `${topState} Cluster`);
            setText('loc-kpi-count-sub', `${fmtNum(total)} MySQL Records in Selection`);
            setText('loc-kpi-area', firstSample.area || '1,000 - 5,000 sq ft');
            setText('loc-kpi-emp', firstSample.employment || '5 - 25 employees');
            setText('loc-dynamic-summary', `Live MySQL geospatial distribution for Category "${category}" (${scale}): ${fmtNum(total)} businesses centered around ${topCity} (${topState}) and major Indian industrial corridors.`);
            setText('loc-table-count', `Showing ${Math.min(25, items.length)} of ${fmtNum(total)} MySQL location blueprints`);

            if (tbody) {
                tbody.innerHTML = items.slice(0, 25).map(it => `<tr>
                    <td class="text-muted fw-semibold">#${escHtml(it.sr_no || it.id)}</td>
                    <td><div class="fw-semibold">${escHtml(it.business_name || it.subcategory)}</div><div class="small text-muted">${escHtml(it.category || '')}</div></td>
                    <td><span class="badge bg-primary-subtle text-primary">${escHtml(it.scale_of_business || 'Micro')}</span></td>
                    <td class="small fw-semibold">${escHtml(it.source_city || 'India')}</td>
                    <td class="small">${escHtml(it.source_state || '')}</td>
                    <td class="small">${escHtml(it.area || 'Commercial Space')}</td>
                    <td class="small">${escHtml(it.employment || 'Team Based')}</td>
                    <td><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIndiaIdeaModal(${Number(it.id)})">View</button></td>
                </tr>`).join('');
            }

            if (!window.Chart) return;
            const { text, grid } = chartColors();

            const cityLabels = (category === 'All' && scale === 'All' && (locRes.cities || []).length)
                ? locRes.cities.slice(0, 8).map(c => c.city)
                : citySorted.slice(0, 8).map(x => x[0]);
            const cityValues = (category === 'All' && scale === 'All' && (locRes.cities || []).length)
                ? locRes.cities.slice(0, 8).map(c => Number(c.total_ideas || 0))
                : citySorted.slice(0, 8).map(x => x[1]);

            destroyChart('cityDist');
            const c1 = document.getElementById('chart-primary-cities')?.getContext('2d');
            if (c1) {
                setChart('cityDist', new Chart(c1, {
                    type: 'bar',
                    data: { labels: cityLabels.length ? cityLabels : ['No Data'], datasets: [{ label: 'Opportunities', data: cityValues.length ? cityValues : [0], backgroundColor: '#2563eb', borderRadius: 6 }] },
                    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { ticks: { color: text, font: { size: 10 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid } } } },
                }));
            }

            const stateLabels = (category === 'All' && scale === 'All' && (locRes.states || []).length)
                ? locRes.states.slice(0, 8).map(s => s.state)
                : stateSorted.slice(0, 8).map(x => x[0]);
            const stateValues = (category === 'All' && scale === 'All' && (locRes.states || []).length)
                ? locRes.states.slice(0, 8).map(s => Number(s.total_ideas || 0))
                : stateSorted.slice(0, 8).map(x => x[1]);

            destroyChart('stateDist');
            const c2 = document.getElementById('chart-secondary-states')?.getContext('2d');
            if (c2) {
                setChart('stateDist', new Chart(c2, {
                    type: 'bar',
                    data: { labels: stateLabels.length ? stateLabels : ['No Data'], datasets: [{ label: 'State Hubs', data: stateValues.length ? stateValues : [0], backgroundColor: '#10b981', borderRadius: 6 }] },
                    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { ticks: { color: text, font: { size: 10 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid } } } },
                }));
            }
        } catch (err) {
            console.error('[LiveMatrix] India location ops error:', err);
        }
    }

    async function openIndiaIdeaModal(id) {
        try {
            const idea = await apiJson(`/api/india/ideas/${Number(id)}`);
            fillBlueprintModal({
                section: 'india',
                ideaId: Number(idea.id || id),
                rawCategory: idea.category || '',
                rawSubcategory: idea.subcategory || '',
                title: idea.business_name || idea.subcategory || 'Indian Business Blueprint',
                category: `${idea.category || ''} (${idea.economic_sector || ''})`,
                scale: idea.scale_of_business || 'Micro',
                sectionBadge: 'MySQL: business_ideas (India Domestic)',
                investment: idea.investment_required || 'N/A',
                location: [idea.source_city, idea.source_state].filter(Boolean).join(', ') || idea.location || 'India',
                ai: idea.ai_implementation === 'Yes',
                robots: idea.robots_used === 'Yes',
                infra: idea.business_requirements || idea.requirement_of_business || idea.business_description || 'Standard commercial infrastructure required.',
                capital: idea.capital_investment || 'Fixed & working capital structured per business scale.',
                finance: idea.source_of_finance || 'Promoter equity & bank term loan.',
                loans: idea.bank_loan_facilities || 'MSME Term Loan & Working Capital Facility.',
                policies: idea.government_policies || idea.government_schemes || 'Applicable state and central MSME policies.',
                subsidies: idea.government_subsidies || idea.financial_assistance || 'Capital subsidy and interest subvention schemes.',
                docs: idea.documents_required || 'Udyam Registration, PAN, GST, Project Report.',
                machinery: idea.machinery_equipment || idea.machinery_and_equipment || 'Industry-standard equipment.',
                rawMaterial: idea.raw_material || idea.raw_material_requirement || 'Domestic supplier raw materials.',
                skills: idea.skills_required || 'Qualified operational & technical team.',
            });
        } catch (err) {
            console.error('[LiveMatrix] Open India modal failed:', err);
        }
    }

    // =========================================================================
    // SECTION 2: OUTSIDE INDIA BUSINESS IDEAS (`international_business_ideas`)
    // =========================================================================
    async function updateOutSubcategoryDropdown() {
        return outSubPicker.ensureLoaded();
    }

    async function refreshOutDashboard() {
        const lim = getUserSubscriptionLimits();
        if (!lim.isSubscriptionActive || lim.allowedSection === 'indian') return;
        if (state.outDashboardPromise) return state.outDashboardPromise;
        state.outDashboardPromise = (async () => {
        try {
            const [stats, countryRes, sectorRes, catRes, subRes, oppsRes, optRes] = await Promise.all([
                apiJson('/api/international/statistics'),
                apiJson('/api/international/countries'),
                apiJson('/api/international/sectors'),
                apiJson('/api/international/categories?only_active=true'),
                apiJson('/api/international/subcategories?only_active=true&limit=100'),
                apiJson('/api/international/opportunities?limit=50'),
                apiJson('/api/international/filter-options').catch(() => null),
            ]);
            state.outStats = stats;
            state.outCountries = countryRes.countries || [];
            state.outFilterOptions = optRes;
            state.outSubcategories = subRes.subcategories || [];
            state.outSubcategoryCache = {};

            const setText = (id, text) => {
                const el = document.getElementById(id);
                if (el) el.textContent = text;
            };
            const setStyleWidth = (id, pct) => {
                const el = document.getElementById(id);
                if (el) el.style.width = `${Math.max(0, Math.min(100, pct))}%`;
            };

            const total = Number(stats.total_international_ideas || 0);
            setText('out-kpi-total', fmtNum(total));
            setText('out-kpi-countries', fmtNum(stats.total_countries ?? stats.countries_covered ?? 0));
            setText('out-kpi-sectors', fmtNum(stats.total_economic_sectors ?? stats.total_sectors ?? 0));
            setText('out-kpi-cats', fmtNum(stats.total_categories || 0));
            setText('out-kpi-subs', fmtNum(stats.total_subcategories || 0));
            setText('out-kpi-adapt', fmtNum(stats.india_adaptation_opportunities || 0));
            const recentCnt = typeof stats.recently_added_count === 'number'
                ? stats.recently_added_count
                : (typeof stats.recently_added_ideas === 'number' ? stats.recently_added_ideas : 0);
            setText('out-kpi-recent', fmtNum(recentCnt));

            const aiCnt = Number(stats.ai_enabled || 0);
            const robCnt = Number(stats.robots_used || 0);
            const aiPct = Number(stats.ai_pct || 0);
            const robPct = Number(stats.robot_pct || 0);

            setText('out-kpi-ai-cnt', fmtNum(aiCnt));
            setText('out-kpi-ai-pct', `${aiPct}% AI`);
            setStyleWidth('out-kpi-ai-bar', aiPct);

            setText('out-kpi-robot-cnt', fmtNum(robCnt));
            setText('out-kpi-robot-pct', `${robPct}% Robotics`);
            setStyleWidth('out-kpi-robot-bar', robPct);

            // Page 5 Global Tech KPIs & comparative insight
            setText('out-tech-ai-cnt', fmtNum(aiCnt));
            setText('out-tech-ai-sub', `${aiPct}% Global AI Rate`);
            setText('out-tech-non-ai-cnt', fmtNum(Math.max(0, total - aiCnt)));
            setText('out-tech-non-ai-sub', `${(total ? (100 - aiPct).toFixed(2) : '0.00')}% Manual / Semi-Auto`);
            setText('out-tech-robot-cnt', fmtNum(robCnt));
            setText('out-tech-robot-sub', `${robPct}% Physical Automation`);

            const domRobPct = Number((state.indiaStats || {}).robot_pct || 0);
            const robGap = (robPct - domRobPct).toFixed(2);
            setText('out-tech-robot-gap', `${Number(robGap) >= 0 ? '+' : ''}${robGap}%`);
            setText('out-tech-robot-gap-sub', `vs. India Domestic (${domRobPct}%)`);
            const topGlobalCat = (stats.top_categories || [])[0];
            setText('out-tech-insight-text', `Live MySQL analysis across ${fmtNum(total)} international opportunities in ${fmtNum(stats.total_countries || 0)} countries: ${aiPct}% (${fmtNum(aiCnt)}) implement AI and ${robPct}% (${fmtNum(robCnt)}) use robotics${topGlobalCat ? `, led by ${topGlobalCat.category} (${topGlobalCat.ai_pct}% AI | ${topGlobalCat.robot_pct}% Robotics)` : ''}.`);

            setText('nav-out-count-badge', fmtNum(total));
            const schemaIntl = document.getElementById('schema-badge-intl');
            if (schemaIntl) schemaIntl.innerHTML = `<i class="fa-solid fa-globe text-info me-2"></i>international_business_ideas: ${fmtNum(total)}`;

            // Populate Out-of-India Dropdowns
            const countries = (countryRes.countries || []).map(c => ({
                value: c.country,
                label: `${c.country} (${fmtNum(c.total_ideas)})`,
            }));
            populateSelect('out-explorer-filter-country', countries, 'All Countries', 'All');

            const sectors = (sectorRes.sectors || []).map(s => s.economic_sector).filter(Boolean);
            populateSelect('out-explorer-filter-sector', sectors, 'All Sectors', 'All');

            const intlCats = (catRes.categories || [])
                .filter(c => Number(c.international_ideas_count || 0) > 0 || (stats.top_categories || []).some(tc => tc.category === c.category))
                .map(c => ({
                    value: c.category,
                    label: `${c.category} (${fmtNum(c.international_ideas_count || 0)})`,
                    sector: c.economic_sector || '',
                    count: Number(c.international_ideas_count || 0),
                }));
            const catList = intlCats.length
                ? intlCats
                : (stats.top_categories || []).map(c => ({
                    value: c.category,
                    label: `${c.category} (${fmtNum(c.total)})`,
                    sector: c.economic_sector || '',
                    count: Number(c.total || 0),
                }));
            const outCurrentSec = document.getElementById('out-explorer-filter-sector')?.value || 'All';
            if (outCurrentSec === 'All') {
                outExplorerCatPicker.setCategories(catList);
            }
            outSubsecCatPicker.setCategories(catList);
            populateSelect('out-inv-filter-category', catList, `All Categories (${catList.length})`, 'All');
            populateSelect('out-gov-filter-category', catList, `All Categories (${catList.length})`, 'All');
            populateSelect('out-loc-filter-category', catList, `All Categories (${catList.length})`, 'All');
            populateSelect('out-explorer-filter-currency', stats.currencies || [], 'All Currencies', 'All');
            if (optRes) {
                populateSelect('out-explorer-filter-tech', optRes.technologies || [], 'All Tech', 'All');
                if (Array.isArray(optRes.business_types) && optRes.business_types.length) {
                    populateSelect('out-explorer-filter-scale', optRes.business_types, 'All Scales', 'All');
                }
            }
            if (state.lastKnownOutCount !== null && state.lastKnownOutCount !== total) {
                outSubPicker.reload();
            } else {
                await updateOutSubcategoryDropdown();
            }
            state.lastKnownOutCount = total;

            // Populate Section 2 Breakdown Tables (Country, Category, Subcategory, Adaptation, Recently Added)
            const outCountryBody = document.getElementById('out-country-table-body');
            if (outCountryBody) {
                const cRows = countryRes.countries || [];
                outCountryBody.innerHTML = cRows.length
                    ? cRows.map(c => `<tr><td class="fw-semibold text-primary">${escHtml(c.country)}</td><td><span class="badge bg-primary-subtle text-primary">${fmtNum(c.total_ideas)}</span></td><td>${fmtNum(c.high_adaptation || 0)}</td><td>${fmtNum(c.ai_enabled || 0)}</td><td>${fmtNum(c.robotics_enabled || 0)}</td><td class="small">${escHtml(c.latest_research_date || '')}</td></tr>`).join('')
                    : '<tr><td colspan="6" class="text-center text-muted py-3">No international countries found.</td></tr>';
            }
            const outCatBody = document.getElementById('out-cat-table-body');
            if (outCatBody) {
                const activeCats = (catRes.categories || []).filter(c => Number(c.international_ideas_count || 0) > 0);
                outCatBody.innerHTML = activeCats.length
                    ? activeCats.map(c => `<tr><td class="fw-semibold">${escHtml(c.category)}</td><td>${escHtml(c.economic_sector || '')}</td><td>${fmtNum(c.subcategories_count || 0)}</td><td><span class="badge bg-success-subtle text-success">${fmtNum(c.international_ideas_count)}</span></td></tr>`).join('')
                    : '<tr><td colspan="4" class="text-center text-muted py-3">No international categories found.</td></tr>';
            }
            const outSubBody = document.getElementById('out-sub-table-body');
            if (outSubBody) {
                const activeSubs = (subRes.subcategories || []).filter(s => Number(s.international_ideas_count || 0) > 0);
                outSubBody.innerHTML = activeSubs.length
                    ? activeSubs.map(s => `<tr style="cursor:pointer;" class="sub-jump-out" data-cat="${escHtml(s.category || '')}" data-sub="${escHtml(s.subcategory || '')}">
                        <td class="fw-semibold text-primary">${escHtml(s.subcategory)}</td>
                        <td>${escHtml(s.category || '')}</td>
                        <td>${escHtml(s.economic_sector || '')}</td>
                        <td><span class="badge bg-info-subtle text-info">${fmtNum(s.international_ideas_count)}</span></td>
                    </tr>`).join('')
                    : '<tr><td colspan="4" class="text-center text-muted py-3">No international subcategories found.</td></tr>';
                outSubBody.querySelectorAll('.sub-jump-out').forEach(tr => {
                    tr.addEventListener('click', () => openSubcategorySection('international', tr.dataset.cat, tr.dataset.sub));
                });
            }
            const outAdaptBody = document.getElementById('out-adapt-table-body');
            if (outAdaptBody) {
                const oppRows = oppsRes.items || [];
                outAdaptBody.innerHTML = oppRows.length
                    ? oppRows.map(o => `<tr><td class="text-muted">#${escHtml(o.sr_no || o.id)}</td><td class="fw-semibold">${escHtml(o.business_name)}</td><td>${escHtml(o.source_country || '')}</td><td><span class="badge bg-success-subtle text-success">${escHtml(o.india_adaptation_possibility)}</span></td><td>${escHtml(o.investment_required_in_india || 'N/A')}</td><td class="small">${escHtml(o.suitable_indian_locations || '')}</td><td><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIntlIdeaModal(${Number(o.id)})">View</button></td></tr>`).join('')
                    : '<tr><td colspan="7" class="text-center text-muted py-3">No India adaptation opportunities found.</td></tr>';
            }
            const outRecBody = document.getElementById('out-recent-table-body');
            if (outRecBody) {
                const recRows = stats.recently_added_ideas || [];
                outRecBody.innerHTML = recRows.length
                    ? recRows.map(r => `<tr><td class="text-muted">#${escHtml(r.sr_no || r.id)}</td><td class="fw-semibold">${escHtml(r.business_name)}</td><td>${escHtml(r.source_country || '')}</td><td>${escHtml(r.category || '')}</td><td class="small">${escHtml(r.original_investment || '')} ${escHtml(r.original_currency || '')}</td><td class="small">${escHtml(r.investment_required_in_india || 'N/A')}</td><td><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIntlIdeaModal(${Number(r.id)})">View</button></td></tr>`).join('')
                    : '<tr><td colspan="7" class="text-center text-muted py-3">No recent international ideas found.</td></tr>';
            }

            renderOutOverviewChartsLive(stats);
            renderOutTechChartsLive(stats);
            if (!getOutExplorerState().hasFilters) {
                renderOutFilterPrompt(false);
            }
            showConnectionBanner(null);
        } catch (err) {
            console.error('[LiveMatrix] International dashboard error:', err);
            showConnectionBanner(`Start or restart the backend server on http://127.0.0.1:8000 (${err.message}).`);
        } finally {
            state.outDashboardPromise = null;
        }
        })();
        return state.outDashboardPromise;
    }

    function renderOutOverviewChartsLive(stats) {
        if (!window.Chart || !stats) return;
        const { text, grid } = chartColors();

        destroyChart('outCat');
        const c1 = document.getElementById('chart-out-categories')?.getContext('2d');
        const cats = (stats.top_categories || []).slice(0, 12);
        if (c1) {
            setChart('outCat', new Chart(c1, {
                type: 'bar',
                data: {
                    labels: cats.length ? cats.map(c => c.category.length > 22 ? c.category.slice(0, 19) + '...' : c.category) : ['No Records'],
                    datasets: [{ label: 'Global Opportunities (MySQL)', data: cats.length ? cats.map(c => Number(c.total || 0)) : [0], backgroundColor: '#2563eb', borderRadius: 6 }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { display: false } },
                    scales: { x: { ticks: { color: text, font: { size: 9 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid } } },
                },
            }));
        }

        destroyChart('outScale');
        const c2 = document.getElementById('chart-out-scale')?.getContext('2d');
        const scales = stats.scales || [];
        if (c2) {
            setChart('outScale', new Chart(c2, {
                type: 'doughnut',
                data: {
                    labels: scales.length ? scales.map(s => `${s.scale} Adaptation`) : ['No Data'],
                    datasets: [{ data: scales.length ? scales.map(s => Number(s.count || 0)) : [0], backgroundColor: ['#10b981', '#2563eb', '#f59e0b', '#8b5cf6'] }],
                },
                options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'bottom', labels: { color: text } } } },
            }));
        }
    }

    function renderOutTechChartsLive(stats) {
        if (!window.Chart || !stats) return;
        const { text, grid } = chartColors();
        const cats = (stats.top_categories || []).slice(0, 10);

        destroyChart('outAiSec');
        const c1 = document.getElementById('chart-out-ai-sectors')?.getContext('2d');
        if (c1) {
            setChart('outAiSec', new Chart(c1, {
                type: 'bar',
                data: {
                    labels: cats.length ? cats.map(c => c.category.slice(0, 18)) : ['No Data'],
                    datasets: [{ label: 'AI Adoption Rate (%)', data: cats.length ? cats.map(c => Number(c.ai_pct || 0)) : [0], backgroundColor: '#3b82f6', borderRadius: 6 }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { display: false } },
                    scales: { x: { ticks: { color: text, font: { size: 9 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid }, max: 100 } },
                },
            }));
        }

        destroyChart('outRobSec');
        const c2 = document.getElementById('chart-out-robotics-sectors')?.getContext('2d');
        if (c2) {
            setChart('outRobSec', new Chart(c2, {
                type: 'bar',
                data: {
                    labels: cats.length ? cats.map(c => c.category.slice(0, 18)) : ['No Data'],
                    datasets: [{ label: 'Robotics Adoption Rate (%)', data: cats.length ? cats.map(c => Number(c.robot_pct || 0)) : [0], backgroundColor: '#f59e0b', borderRadius: 6 }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { display: false } },
                    scales: { x: { ticks: { color: text, font: { size: 9 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid }, max: 100 } },
                },
            }));
        }
    }

    function getOutExplorerState() {
        const val = id => (document.getElementById(id)?.value || '').trim();
        const search = val('out-explorer-search');
        const country = val('out-explorer-filter-country') || 'All';
        const sector = val('out-explorer-filter-sector') || 'All';
        const category = val('out-explorer-filter-category') || 'All';
        const sub = val('out-explorer-filter-sub') || 'All';
        const scale = val('out-explorer-filter-scale') || 'All';
        const adapt = val('out-explorer-filter-adapt') || 'All';
        const currency = val('out-explorer-filter-currency') || 'All';
        const inv = val('out-explorer-filter-inv') || 'All';
        const locationKw = val('out-explorer-filter-location');
        const tech = val('out-explorer-filter-tech') || 'All';
        const ai = val('out-explorer-filter-ai') || 'All';
        const robots = val('out-explorer-filter-robots') || 'All';
        const sortBy = val('out-explorer-sort-by') || state.outSortBy || 'id';
        const sortDir = val('out-explorer-sort-dir') || state.outSortDir || 'desc';

        const filterPairs = [
            ['Country', country],
            ['Sector', sector],
            ['Category', category],
            ['Subcategory', sub],
            ['Scale', scale],
            ['Adaptation', adapt],
            ['Currency', currency],
            ['Investment', inv],
            ['Location', locationKw],
            ['Technology', tech],
            ['AI', ai],
            ['Robots', robots],
            ['Search', search],
        ];
        const hasFilters = filterPairs.some(([, v]) => v && v !== 'All');
        return {
            search, country, sector, category, sub, scale, adapt, currency,
            inv, locationKw, tech, ai, robots, sortBy, sortDir, filterPairs, hasFilters,
        };
    }

    function renderOutFilterPrompt(warned = false) {
        syncTopExportLink('link-export-out-top', '/api/international/export', false);
        renderFilterPromptState({
            headId: 'out-explorer-table-heading',
            countId: 'out-explorer-table-count',
            pageStatusId: 'out-pagination-status',
            prevBtnId: 'btn-out-prev-page',
            nextBtnId: 'btn-out-next-page',
            badgesId: 'out-explorer-applied-filters',
            tbodyId: 'table-out-explorer-body',
            downloadBtnId: 'btn-download-out-excel',
            availableCount: Number(state.outStats?.total_international_ideas || 0),
            warned,
        });
    }

    function previewOutPendingFilters() {
        const st = getOutExplorerState();
        if (!st.hasFilters) {
            renderOutFilterPrompt(false);
            return;
        }
        renderActiveFilterBadges('out-explorer-applied-filters', st.filterPairs, '');
        const box = document.getElementById('out-explorer-applied-filters');
        if (box) {
            box.insertAdjacentHTML('beforeend', ' <span class="badge bg-warning-subtle text-warning border border-warning-subtle">Click Apply Filter to load</span>');
        }
    }

    async function refreshOutExplorer(page, opts = {}) {
        if (typeof page === 'number' && page >= 1) state.outPage = page;
        const st = getOutExplorerState();

        const lim = getUserSubscriptionLimits();
        const hasQuotaFilter = lim.isStandardUser && (lim.maxIdeas > 0 || lim.allowedScale.toLowerCase() !== 'all');
        if (!st.hasFilters && !hasQuotaFilter) {
            state.outTotal = 0;
            renderOutFilterPrompt(Boolean(opts.fromApply));
            return;
        }

        syncTopExportLink('link-export-out-top', '/api/international/export', st.hasFilters, buildOutExplorerParams, st);
        const params = buildOutExplorerParams(st);
        params.set('limit', String(state.outPageSize));
        params.set('offset', String((state.outPage - 1) * state.outPageSize));

        const headEl = document.getElementById('out-explorer-table-heading');
        if (headEl) {
            const suffix = st.sub !== 'All'
                ? ` — ${st.sub}`
                : (st.category !== 'All' ? ` — ${st.category}` : '');
            headEl.innerHTML = `<i class="fa-solid fa-table text-primary me-2"></i>Detailed Business Ideas Table${suffix ? `<span class="text-primary">${escHtml(suffix)}</span>` : ''}`;
        }
        renderActiveFilterBadges('out-explorer-applied-filters', st.filterPairs, '');
        if (hasQuotaFilter) {
            const box = document.getElementById('out-explorer-applied-filters');
            if (box) {
                const quotaBadges = [];
                if (lim.maxIdeas > 0) quotaBadges.push(`<span class="badge bg-warning-subtle text-warning border border-warning-subtle">Plan Limit: ${fmtNum(lim.maxIdeas)} Ideas</span>`);
                if (lim.allowedScale.toLowerCase() !== 'all') quotaBadges.push(`<span class="badge bg-info-subtle text-info border border-info-subtle">Plan Scale: ${escHtml(lim.allowedScale)}</span>`);
                box.insertAdjacentHTML('beforeend', ' ' + quotaBadges.join(' '));
            }
        }

        const tbody = document.getElementById('table-out-explorer-body');
        if (tbody) {
            tbody.innerHTML = '<tr><td colspan="9" class="text-center text-muted py-4"><span class="spinner-border spinner-border-sm text-primary me-2" role="status"></span>Fetching matching International records from MySQL...</td></tr>';
        }

        try {
            const data = await apiJson(`/api/international/ideas?${params.toString()}`);
            const items = data.items || [];
            const total = Number(data.total || 0);
            state.outTotal = total;

            const startIdx = total === 0 ? 0 : (state.outPage - 1) * state.outPageSize + 1;
            const endIdx = Math.min(total, state.outPage * state.outPageSize);
            const totalPages = Math.max(1, Math.ceil(total / state.outPageSize));

            const cntEl = document.getElementById('out-explorer-table-count');
            if (cntEl) {
                const remHtml = (lim.isStandardUser && lim.maxIdeas > 0)
                    ? ` (Remaining limit: ${fmtNum(Math.max(0, lim.maxIdeas - endIdx))} of ${fmtNum(lim.maxIdeas)})`
                    : '';
                cntEl.textContent = `Showing ${fmtNum(startIdx)}-${fmtNum(endIdx)} of ${fmtNum(total)} filtered MySQL global records${remHtml}`;
            }

            const pageEl = document.getElementById('out-pagination-status');
            if (pageEl) pageEl.textContent = `Page ${state.outPage} of ${fmtNum(totalPages)} (${fmtNum(total)} rows)`;

            const prevBtn = document.getElementById('btn-out-prev-page');
            const nextBtn = document.getElementById('btn-out-next-page');
            if (prevBtn) prevBtn.disabled = state.outPage <= 1;
            if (nextBtn) nextBtn.disabled = state.outPage >= totalPages;
            setDownloadExcelButton('btn-download-out-excel', total > 0, total);

            if (!tbody) return;
            if (!items.length) {
                tbody.innerHTML = `<tr><td colspan="9" class="text-center text-muted py-5">
                    <div class="mb-2"><i class="fa-solid fa-magnifying-glass fs-4 text-muted"></i></div>
                    <div class="fw-semibold mb-1">No international business ideas matched your selected filters.</div>
                    <div class="small mb-3">Try broadening one or more criteria or clear all filters.</div>
                    <button type="button" class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.clearOutFilters()"><i class="fa-solid fa-rotate-left me-1"></i>Clear Filters</button>
                </td></tr>`;
                return;
            }

            tbody.innerHTML = items.map(item => {
                const name = item.business_name || item.subcategory || 'Global Idea';
                const invStr = item.investment_required_in_india || `${item.original_investment || 'N/A'} (${item.original_currency || 'USD'})`;
                const origin = [item.source_city, item.source_country].filter(Boolean).join(', ') || 'Global';
                const scaleStr = item.business_type || 'Micro';
                const adaptBadge = String(item.india_adaptation_possibility || 'Medium').toLowerCase() === 'high'
                    ? '<span class="badge bg-success-subtle text-success">High Fit</span>'
                    : `<span class="badge bg-info-subtle text-info">${escHtml(item.india_adaptation_possibility || 'Medium')}</span>`;
                const aiBadge = item.ai_implementation === 'Yes'
                    ? '<span class="badge-ai">Yes</span>'
                    : '<span class="badge bg-secondary-subtle text-secondary">No</span>';
                const robBadge = item.robots_used === 'Yes'
                    ? '<span class="badge-robot">Yes</span>'
                    : '<span class="badge bg-secondary-subtle text-secondary">No</span>';
                return `<tr>
                    <td class="text-muted fw-semibold">#${escHtml(item.sr_no || item.id)}</td>
                    <td><div class="fw-semibold">${escHtml(item.category || '')}</div><div class="small text-muted">${escHtml(origin)}</div></td>
                    <td><div class="fw-semibold">${escHtml(name)}</div><div class="small text-muted">${escHtml(item.subcategory || '')}</div></td>
                    <td><span class="badge bg-primary-subtle text-primary me-1">${escHtml(scaleStr)}</span>${adaptBadge}</td>
                    <td><span class="inv-pill">${escHtml(invStr)}</span><div class="small text-muted">${escHtml(item.original_investment || '')} ${escHtml(item.original_currency || '')}</div></td>
                    <td>${aiBadge}</td>
                    <td>${robBadge}</td>
                    <td class="small">${escHtml(item.suitable_indian_locations || 'India Hubs')}</td>
                    <td><div class="d-flex gap-1"><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIntlIdeaModal(${Number(item.id)})"><i class="fa-solid fa-eye me-1"></i>View</button>${favBtnHtml('international', item)}</div></td>
                </tr>`;
            }).join('');
        } catch (err) {
            console.error('[LiveMatrix] Out explorer error:', err);
            if (tbody) tbody.innerHTML = `<tr><td colspan="9" class="text-center text-danger py-4">Failed to query MySQL /api/international/ideas: ${escHtml(err.message)}</td></tr>`;
        }
    }

    async function refreshOutFinancials() {
        const category = document.getElementById('out-inv-filter-category')?.value || 'All';
        const scale = document.getElementById('out-inv-filter-scale')?.value || 'All';
        const params = new URLSearchParams({ limit: '500', offset: '0' });
        if (category !== 'All') params.set('category', category);

        try {
            const data = await apiJson(`/api/international/ideas?${params.toString()}`);
            let items = data.items || [];
            if (scale !== 'All') {
                items = items.filter(it => String(it.business_type || '').toLowerCase().includes(scale.toLowerCase()) || String(it.india_adaptation_possibility || '').toLowerCase() === scale.toLowerCase());
            }
            const stats = bucketizeInvestments(items, 'investment_required_in_india', true);
            const avgFc = stats.avg * 0.65;
            const avgWc = stats.avg * 0.35;

            const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
            setText('out-inv-kpi-min', formatCurrencyShort(stats.min));
            setText('out-inv-kpi-max', formatCurrencyShort(stats.max));
            setText('out-inv-kpi-avg', formatCurrencyShort(stats.avg));
            setText('out-inv-kpi-count-sub', `${fmtNum(items.length)} MySQL Global Ideas`);
            setText('out-inv-kpi-fc', formatCurrencyShort(avgFc));
            setText('out-inv-kpi-wc', formatCurrencyShort(avgWc));
            setText('out-inv-kpi-ratio', '65% Equipment / 35% Trade Lines');
            setText('out-inv-dynamic-summary', `Live MySQL capital analysis across ${fmtNum(items.length)} international opportunities in "${category}" (${scale}). Average India-adapted capital need is ${formatCurrencyShort(stats.avg)}.`);

            if (!window.Chart) return;
            const { text, grid } = chartColors();
            destroyChart('outInvDist');
            const c1 = document.getElementById('chart-out-inv-distribution')?.getContext('2d');
            if (c1) {
                setChart('outInvDist', new Chart(c1, {
                    type: 'bar',
                    data: { labels: Object.keys(stats.buckets), datasets: [{ label: 'Global Opportunities', data: Object.values(stats.buckets), backgroundColor: '#0d9488', borderRadius: 6 }] },
                    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { ticks: { color: text, font: { size: 10 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid } } } },
                }));
            }

            destroyChart('outFcWc');
            const c2 = document.getElementById('chart-out-fc-wc')?.getContext('2d');
            if (c2) {
                setChart('outFcWc', new Chart(c2, {
                    type: 'doughnut',
                    data: { labels: ['Fixed Capital (Machinery)', 'Working Capital (Trade Lines)'], datasets: [{ data: [Math.round(avgFc || 65), Math.round(avgWc || 35)], backgroundColor: ['#2563eb', '#10b981'] }] },
                    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: 'bottom', labels: { color: text } } } },
                }));
            }
        } catch (err) {
            console.error('[LiveMatrix] Out financials error:', err);
        }
    }

    async function refreshOutSchemes() {
        const category = document.getElementById('out-gov-filter-category')?.value || 'All';
        const params = new URLSearchParams({ limit: '50', offset: '0' });
        if (category !== 'All') params.set('category', category);

        const tbody = document.getElementById('out-gov-table-ideas-body');
        try {
            const data = await apiJson(`/api/international/ideas?${params.toString()}`);
            const items = data.items || [];
            const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };

            const sample = items[0] || {};
            setText('out-gov-card-policy', `Make in India Localization: ${sample.required_changes_for_india || 'PLI, RoDTEP & Export Incentives'}`);
            setText('out-gov-card-subsidy', `Market Demand: ${sample.indian_market_potential || 'High Domestic & Export Substitution Potential'}`);
            setText('out-gov-card-loan', 'EXIM Bank Overseas & Indian Bank Term Facilities');
            setText('out-gov-card-docs', 'IEC Code, FEMA/RBI Compliance, BIS Standards, GST & Udyam');
            setText('out-gov-table-count', `Showing ${items.length} of ${fmtNum(data.total || items.length)} MySQL international records`);

            if (!tbody) return;
            if (!items.length) {
                tbody.innerHTML = '<tr><td colspan="8" class="text-center text-muted py-4">No international records found for selected filter.</td></tr>';
                return;
            }
            tbody.innerHTML = items.map(it => `<tr>
                <td class="text-muted fw-semibold">#${escHtml(it.sr_no || it.id)}</td>
                <td><div class="fw-semibold">${escHtml(it.business_name || it.subcategory)}</div><div class="small text-muted">${escHtml(it.source_country || '')} • ${escHtml(it.category || '')}</div></td>
                <td><span class="badge bg-info-subtle text-info">${escHtml(it.india_adaptation_possibility || 'Medium')}</span></td>
                <td><span class="inv-pill">${escHtml(it.investment_required_in_india || it.original_investment || 'N/A')}</span></td>
                <td class="small">${escHtml(it.required_changes_for_india || 'BIS & Localization Adaptation')}</td>
                <td class="small">${escHtml(it.indian_market_potential || 'Growing Domestic Demand')}</td>
                <td class="small">${escHtml(it.indian_competitors || 'Emerging Segment')}</td>
                <td><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIntlIdeaModal(${Number(it.id)})">Details</button></td>
            </tr>`).join('');
        } catch (err) {
            console.error('[LiveMatrix] Out schemes error:', err);
        }
    }

    async function refreshOutLocationOps() {
        const category = document.getElementById('out-loc-filter-category')?.value || 'All';
        const params = new URLSearchParams({ limit: '100', offset: '0' });
        if (category !== 'All') params.set('category', category);

        const tbody = document.getElementById('out-loc-table-ideas-body');
        try {
            const [ideasRes, countryRes] = await Promise.all([
                apiJson(`/api/international/ideas?${params.toString()}`),
                apiJson('/api/international/countries'),
            ]);
            const items = ideasRes.items || [];
            const total = Number(ideasRes.total || items.length);

            const originCounts = {};
            const indiaHubCounts = {};
            items.forEach(it => {
                const src = it.source_country || 'Global';
                originCounts[src] = (originCounts[src] || 0) + 1;
                String(it.suitable_indian_locations || 'Pune, Bengaluru')
                    .split(',')
                    .map(s => s.trim())
                    .filter(Boolean)
                    .forEach(hub => { indiaHubCounts[hub] = (indiaHubCounts[hub] || 0) + 1; });
            });

            const originSorted = Object.entries(originCounts).sort((a, b) => b[1] - a[1]);
            const hubSorted = Object.entries(indiaHubCounts).sort((a, b) => b[1] - a[1]);

            const topHub = hubSorted.length ? hubSorted[0][0] : 'Pune';
            const topOrigin = originSorted.length ? originSorted[0][0] : 'Global';
            const sample = items[0] || {};

            const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
            setText('out-loc-kpi-top-hub', topHub);
            setText('out-loc-kpi-count-sub', `${fmtNum(total)} MySQL Global Ideas`);
            setText('out-loc-kpi-corridor', `${topOrigin} → ${topHub}`);
            setText('out-loc-kpi-area', '2,500 - 12,000 sq ft');
            setText('out-loc-kpi-emp', sample.employment || '10 - 30 specialists');
            setText('out-loc-dynamic-summary', `Live MySQL cross-border deployment corridors for "${category}": ${fmtNum(total)} ideas originating from ${originSorted.map(x => x[0]).slice(0, 4).join(', ')} targeting Indian hubs led by ${topHub}.`);
            setText('out-loc-table-count', `Showing ${Math.min(25, items.length)} of ${fmtNum(total)} MySQL global corridors`);

            if (tbody) {
                tbody.innerHTML = items.slice(0, 25).map(it => `<tr>
                    <td class="text-muted fw-semibold">#${escHtml(it.sr_no || it.id)}</td>
                    <td><div class="fw-semibold">${escHtml(it.business_name || it.subcategory)}</div><div class="small text-muted">${escHtml(it.category || '')}</div></td>
                    <td><span class="badge bg-info-subtle text-info">${escHtml(it.india_adaptation_possibility || 'Medium')}</span></td>
                    <td class="small fw-semibold">${escHtml(it.suitable_indian_locations || 'Pune, Bengaluru')}</td>
                    <td class="small">${escHtml([it.source_city, it.source_country].filter(Boolean).join(', '))}</td>
                    <td class="small">${escHtml(it.machinery_and_equipment || 'Specialized Equipment')}</td>
                    <td class="small">${escHtml(it.employment || 'Technical Team')}</td>
                    <td><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIntlIdeaModal(${Number(it.id)})">View</button></td>
                </tr>`).join('');
            }

            if (!window.Chart) return;
            const { text, grid } = chartColors();
            destroyChart('outHubDist');
            const c1 = document.getElementById('chart-out-primary-hubs')?.getContext('2d');
            if (c1) {
                setChart('outHubDist', new Chart(c1, {
                    type: 'bar',
                    data: { labels: hubSorted.length ? hubSorted.slice(0, 8).map(x => x[0]) : ['No Data'], datasets: [{ label: 'Indian Hubs', data: hubSorted.length ? hubSorted.slice(0, 8).map(x => x[1]) : [0], backgroundColor: '#2563eb', borderRadius: 6 }] },
                    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { ticks: { color: text, font: { size: 10 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid } } } },
                }));
            }

            destroyChart('outExpDist');
            const c2 = document.getElementById('chart-out-expansion-hubs')?.getContext('2d');
            const cData = countryRes.countries || [];
            if (c2) {
                setChart('outExpDist', new Chart(c2, {
                    type: 'bar',
                    data: { labels: cData.length ? cData.slice(0, 8).map(c => c.country) : ['No Data'], datasets: [{ label: 'Source Countries', data: cData.length ? cData.slice(0, 8).map(c => Number(c.total_ideas || 0)) : [0], backgroundColor: '#10b981', borderRadius: 6 }] },
                    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { ticks: { color: text, font: { size: 10 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid } } } },
                }));
            }

            const corridorsBody = document.getElementById('out-corridors-body');
            if (corridorsBody) {
                const totalCountryIdeas = cData.reduce((a, c) => a + Number(c.total_ideas || 0), 0);
                if (!cData.length) {
                    corridorsBody.innerHTML = '<tr><td colspan="6" class="text-center text-muted py-3">No country corridors recorded in MySQL international_business_ideas.</td></tr>';
                } else {
                    corridorsBody.innerHTML = cData.map(c => {
                        const cnt = Number(c.total_ideas || 0);
                        const share = totalCountryIdeas > 0 ? ((cnt / totalCountryIdeas) * 100).toFixed(1) : '0.0';
                        return `<tr>
                            <td><strong class="text-primary">${escHtml(c.country || 'Global')}</strong></td>
                            <td><span class="badge bg-primary-subtle text-primary">${share}%</span></td>
                            <td class="fw-semibold">${fmtNum(cnt)} Ideas</td>
                            <td><span class="badge bg-success-subtle text-success">${fmtNum(c.high_adaptation || 0)} High Fit</span></td>
                            <td><span class="badge-ai">${fmtNum(c.ai_enabled || 0)} AI</span></td>
                            <td><span class="badge-robot">${fmtNum(c.robotics_enabled || 0)} Robotics</span></td>
                        </tr>`;
                    }).join('');
                }
            }
        } catch (err) {
            console.error('[LiveMatrix] Out location ops error:', err);
        }
    }

    function cleanIntlField(val, fallback) {
        const s = String(val ?? '').trim();
        if (!s || s === 'Information Not Verified' || s === 'N/A' || s === 'null' || s === 'None') {
            return fallback;
        }
        return s;
    }

    async function openIntlIdeaModal(id) {
        try {
            const idea = await apiJson(`/api/international/ideas/${Number(id)}`);
            const origin = [idea.source_city, idea.source_country].map(v => String(v || '').trim()).filter(Boolean).join(', ');
            const origAmt = cleanIntlField(idea.original_investment, '');
            const origCur = cleanIntlField(idea.original_currency, '');
            const origInvText = origAmt ? `${origAmt}${origCur ? ' ' + origCur : ''}` : 'Benchmark not reported';
            const indiaInvText = cleanIntlField(idea.investment_required_in_india, '');
            const hubsText = cleanIntlField(idea.suitable_indian_locations, 'Pune, Bengaluru, Chennai, NCR');
            const fitLevel = cleanIntlField(idea.india_adaptation_possibility, 'Medium');
            const bType = cleanIntlField(idea.business_type, '');
            const empText = cleanIntlField(idea.employment, 'Unit-scale dependent staffing');
            const srcUrl = cleanIntlField(idea.source_url, 'Verified Industry Benchmark');
            const resDate = cleanIntlField(idea.research_date, 'Current Registry');

            const descParts = [
                cleanIntlField(idea.business_description, 'International business model benchmarked for India deployment.'),
                bType ? `Business Type: ${bType}` : '',
                origin ? `Global Origin: ${origin}` : '',
            ].filter(Boolean);

            const capitalParts = [
                `Original Global Investment (${origCur || 'Foreign'}): ${origInvText}`,
                `Estimated India Investment: ${indiaInvText || origInvText}`,
                `Economic Sector: ${cleanIntlField(idea.economic_sector, 'General')}`,
            ];

            const marketParts = [
                `India Adaptation Possibility: ${fitLevel}`,
                `Indian Market Potential: ${cleanIntlField(idea.indian_market_potential, 'Growing Domestic Demand')}`,
            ];

            const locParts = [
                `Suitable Indian Hubs: ${hubsText}`,
                `Origin Benchmark Location: ${origin || 'Global Market'}`,
            ];

            const sourceParts = [
                `Source URL: ${srcUrl}`,
                `Research Date: ${resDate}`,
                `Database Record: #${Number(idea.id || id)}${idea.sr_no ? ` (SR #${idea.sr_no})` : ''}`,
            ];

            const skillParts = [
                `Employment Generation: ${empText}`,
                `Skills & Roles Required: ${cleanIntlField(idea.skills_required, 'Engineering, Operations & Commercial Specialists')}`,
            ];

            fillBlueprintModal({
                section: 'international',
                ideaId: Number(idea.id || id),
                rawCategory: idea.category || '',
                rawSubcategory: idea.subcategory || '',
                title: idea.business_name || idea.subcategory || 'Global Business Blueprint',
                category: `${idea.category || 'Global'}${idea.economic_sector ? ` (${idea.economic_sector})` : ''}`,
                scale: `${fitLevel} India Fit`,
                sectionBadge: 'Global Ideas • international_business_ideas',
                investmentLabel: 'India Est. Investment',
                locationLabel: 'Origin → Indian Hubs',
                investment: indiaInvText || origInvText,
                location: `${origin || 'Global'} → ${hubsText}`,
                ai: String(idea.ai_implementation || '').toLowerCase() === 'yes',
                robots: String(idea.robots_used || '').toLowerCase() === 'yes',
                infra: descParts.join('\n'),
                capital: capitalParts.join('\n'),
                finance: marketParts.join('\n'),
                loans: cleanIntlField(idea.indian_competitors, 'Emerging Competitive Segment in India'),
                policies: cleanIntlField(idea.required_changes_for_india, 'Regulatory, Pricing & Supply-Chain Localization for India'),
                subsidies: locParts.join('\n'),
                docs: sourceParts.join('\n'),
                machinery: cleanIntlField(idea.machinery_and_equipment, 'Imported / Localized Industrial Equipment'),
                rawMaterial: cleanIntlField(idea.raw_material, 'Domestic & Import-Substituted Feedstock'),
                skills: skillParts.join('\n'),
                sectionMeta: [
                    { num: 1, title: '1. Global Business Concept & Description', icon: 'fa-globe' },
                    { num: 2, title: '2. Original Global vs. India Investment', icon: 'fa-coins' },
                    { num: 3, title: '3. Indian Market Potential & Adaptation Fit', icon: 'fa-chart-line' },
                    { num: 4, title: '4. Indian Competitors & Landscape', icon: 'fa-users' },
                    { num: 5, title: '5. Required Localization & Changes for India', icon: 'fa-sliders' },
                    { num: 6, title: '6. Suitable Indian Hubs & Origin City', icon: 'fa-map-location-dot' },
                    { num: 7, title: '7. Global Benchmark Source & Research Info', icon: 'fa-link' },
                    { num: 8, title: '8. Machinery & Equipment Details', icon: 'fa-gears' },
                    { num: 9, title: '9. Raw Material Requirements', icon: 'fa-boxes-stacked' },
                    { num: 10, title: '10. Workforce, Employment & Skills Required', icon: 'fa-user-gear' },
                ],
            });
        } catch (err) {
            console.error('[LiveMatrix] Open International modal failed:', err);
            alert('Unable to load Global Business Idea details: ' + (err.message || err));
        }
    }

    function fillBlueprintModal(data) {
        const set = (id, txt) => {
            const el = document.getElementById(id);
            if (el) el.textContent = txt || 'N/A';
        };
        set('modal-title', data.title);
        set('modal-category', data.category);
        set('modal-scale', data.scale);
        set('modal-section-badge', data.sectionBadge);
        set('modal-investment-label', data.investmentLabel || 'Total Investment');
        set('modal-location-label', data.locationLabel || 'Location / Corridor Hub');
        set('modal-investment', data.investment);
        set('modal-location', data.location);

        const aiElem = document.getElementById('modal-ai');
        if (aiElem) {
            aiElem.textContent = data.ai ? 'Enabled' : 'None';
            aiElem.className = 'fw-bold fs-6 ' + (data.ai ? 'text-primary' : 'text-muted');
        }
        const robotElem = document.getElementById('modal-robots');
        if (robotElem) {
            robotElem.textContent = data.robots ? 'Utilized' : 'None';
            robotElem.className = 'fw-bold fs-6 ' + (data.robots ? 'text-warning' : 'text-muted');
        }

        const secList = buildDprSectionList(data);
        secList.forEach(sec => {
            const hEl = document.getElementById(`modal-sec-title-${sec.num}`);
            if (hEl) {
                hEl.innerHTML = `<i class="fa-solid ${escHtml(sec.icon)} me-2"></i>${escHtml(sec.title)}`;
            }
        });

        set('modal-infra', data.infra);
        set('modal-capital', data.capital);
        set('modal-finance', data.finance);
        set('modal-loans', data.loans);
        set('modal-policies', data.policies);
        set('modal-subsidies', data.subsidies);
        set('modal-docs', data.docs);
        set('modal-machinery', data.machinery);
        set('modal-raw-material', data.rawMaterial);
        set('modal-skills', data.skills);

        const modalFavBtn = document.getElementById('modal-fav-btn');
        if (modalFavBtn && data.section && data.ideaId) {
            const isSaved = window.AuthPortal && typeof window.AuthPortal.isFavourite === 'function'
                ? window.AuthPortal.isFavourite(data.section, data.ideaId)
                : false;
            modalFavBtn.style.display = 'inline-flex';
            modalFavBtn.dataset.favSection = data.section;
            modalFavBtn.dataset.favId = String(data.ideaId);
            modalFavBtn.dataset.bname = data.title || '';
            modalFavBtn.dataset.cat = data.rawCategory || '';
            modalFavBtn.dataset.sub = data.rawSubcategory || '';
            modalFavBtn.dataset.inv = data.investment || '';
            modalFavBtn.className = `btn btn-sm ${isSaved ? 'btn-danger' : 'btn-outline-danger'} align-items-center gap-1`;
            modalFavBtn.innerHTML = `<i class="${isSaved ? 'fa-solid' : 'fa-regular'} fa-heart"></i> <span>${isSaved ? 'Saved' : 'Save Favourite'}</span>`;
            modalFavBtn.onclick = () => {
                if (window.AuthPortal && typeof window.AuthPortal.toggleFavourite === 'function') {
                    window.AuthPortal.toggleFavourite(data.section, Number(data.ideaId), modalFavBtn, true);
                }
            };
        } else if (modalFavBtn) {
            modalFavBtn.style.display = 'none';
        }

        const modalEl = document.getElementById('blueprintModal');
        state.currentBlueprintData = data;
        state.dprPrintPage = 1;
        state.dprPrintPreviewVisible = false;
        const stdView = document.getElementById('dpr-standard-view');
        const prevWrap = document.getElementById('dpr-print-preview-wrap');
        const prevBtn = document.getElementById('btn-dpr-print-preview');
        if (stdView) stdView.style.display = 'block';
        if (prevWrap) {
            prevWrap.style.display = 'none';
            prevWrap.classList.remove('bm-print-single-mode');
        }
        if (prevBtn) prevBtn.innerHTML = '<i class="fa-solid fa-eye me-1"></i>Show Print Pages';
        renderDprPrintPages();

        if (modalEl && window.bootstrap) {
            bootstrap.Modal.getOrCreateInstance(modalEl).show();
        }
    }

    function buildDprSectionList(data) {
        const textFields = [
            data.infra,
            data.capital,
            data.finance,
            data.loans,
            data.policies,
            data.subsidies,
            data.docs,
            data.machinery,
            data.rawMaterial,
            data.skills,
        ];
        const defaultMeta = [
            { num: 1, title: '1. Infrastructure & Space Requirements', icon: 'fa-building' },
            { num: 2, title: '2. Capital Investment Breakdown', icon: 'fa-coins' },
            { num: 3, title: '3. Source of Finance & Equity', icon: 'fa-hand-holding-dollar' },
            { num: 4, title: '4. Bank Loan Facilities', icon: 'fa-building-columns' },
            { num: 5, title: '5. Government Policies Framework', icon: 'fa-landmark' },
            { num: 6, title: '6. Government Subsidies & Grants', icon: 'fa-gift' },
            { num: 7, title: '7. Documentation & Compliance Required', icon: 'fa-file-shield' },
            { num: 8, title: '8. Machinery & Equipment Details', icon: 'fa-gears' },
            { num: 9, title: '9. Raw Material Requirements', icon: 'fa-boxes-stacked' },
            { num: 10, title: '10. Skills, Certifications & Personnel', icon: 'fa-user-gear' },
        ];
        const meta = Array.isArray(data.sectionMeta) && data.sectionMeta.length === 10 ? data.sectionMeta : defaultMeta;
        return meta.map((m, i) => ({
            num: m.num || (i + 1),
            title: m.title,
            icon: m.icon,
            text: textFields[i],
        }));
    }

    function updateDprPrintPageVisibility() {
        const container = document.getElementById('dpr-print-pages-container');
        if (!container) return;
        const sheets = Array.from(container.querySelectorAll('.bm-dpr-sheet'));
        const total = sheets.length || 1;
        state.dprPrintTotalPages = total;
        state.dprPrintPage = Math.max(1, Math.min(total, state.dprPrintPage || 1));
        const showAll = Boolean(document.getElementById('dpr-print-show-all')?.checked);
        sheets.forEach((sheet, idx) => {
            const pageNo = idx + 1;
            const visible = showAll || pageNo === state.dprPrintPage;
            sheet.style.display = visible ? 'block' : 'none';
            sheet.classList.toggle('bm-print-target-sheet', pageNo === state.dprPrintPage);
        });
        const indEl = document.getElementById('dpr-print-page-indicator');
        if (indEl) indEl.textContent = `Page ${state.dprPrintPage} of ${total}`;
        const prevBtn = document.getElementById('btn-dpr-page-prev');
        const nextBtn = document.getElementById('btn-dpr-page-next');
        if (prevBtn) prevBtn.disabled = showAll || state.dprPrintPage <= 1;
        if (nextBtn) nextBtn.disabled = showAll || state.dprPrintPage >= total;
    }

    function renderDprPrintPages() {
        const container = document.getElementById('dpr-print-pages-container');
        const data = state.currentBlueprintData;
        if (!container || !data) return;

        const mode = document.getElementById('dpr-print-layout-mode')?.value || '3page';
        const allSecs = buildDprSectionList(data);
        let chunks = [];
        if (mode === '3page') {
            chunks = [
                allSecs.slice(0, 3),  // Page 1: Header + Key Specs + Sections 1-3
                allSecs.slice(3, 7),  // Page 2: Sections 4-7 (no page heading)
                allSecs.slice(7, 10), // Page 3: Sections 8-10 (no page heading)
            ].filter(g => g.length > 0);
        } else {
            const perPage = mode === '1per' ? 1 : 2;
            for (let i = 0; i < allSecs.length; i += perPage) {
                chunks.push(allSecs.slice(i, i + perPage));
            }
        }

        const totalPages = chunks.length;
        const specsStripHtml = `
            <div class="row g-2 mb-3 p-2 rounded-2" style="background: rgba(241, 245, 249, 0.85); border: 1px solid #cbd5e1;">
                <div class="col-3"><div class="small text-muted fw-bold">${escHtml(data.investmentLabel || 'Total Investment')}</div><div class="fw-bold text-primary small">${escHtml(data.investment || 'N/A')}</div></div>
                <div class="col-3"><div class="small text-muted fw-bold">${escHtml(data.locationLabel || 'Location / Hub')}</div><div class="fw-bold small text-dark">${escHtml(data.location || 'India')}</div></div>
                <div class="col-3"><div class="small text-muted fw-bold">AI Implementation</div><div class="fw-bold small text-dark">${data.ai ? 'Enabled' : 'None'}</div></div>
                <div class="col-3"><div class="small text-muted fw-bold">Robots Used</div><div class="fw-bold small text-dark">${data.robots ? 'Utilized' : 'None'}</div></div>
            </div>
        `;

        container.innerHTML = chunks.map((group, idx) => {
            const pageNo = idx + 1;
            const headerHtml = pageNo === 1
                ? `
                    <div class="d-flex justify-content-between align-items-start pb-2 mb-3 border-bottom border-secondary-subtle">
                        <div>
                            <div class="d-flex align-items-center gap-1 flex-wrap mb-1">
                                <span class="badge bg-primary">${escHtml(data.category || '')}</span>
                                <span class="badge bg-secondary">${escHtml(data.scale || '')}</span>
                                <span class="badge bg-info text-dark">${escHtml(data.sectionBadge || '')}</span>
                            </div>
                            <h5 class="fw-bold m-0 text-dark">${escHtml(data.title || 'Business Blueprint')}</h5>
                        </div>
                        <div class="text-end">
                            <div class="small fw-bold text-primary">KNOWLETIVE • DPR BLUEPRINT</div>
                            <div class="small text-muted">Page ${pageNo} of ${totalPages}</div>
                            <button type="button" class="btn btn-sm btn-outline-primary py-0 px-2 mt-1 bm-dpr-no-print" onclick="window.LiveMatrix.printSingleDprPage(${pageNo})"><i class="fa-solid fa-print me-1"></i>Print Page ${pageNo}</button>
                        </div>
                    </div>
                `
                : `
                    <div class="d-flex justify-content-end mb-2 bm-dpr-no-print">
                        <button type="button" class="btn btn-sm btn-outline-primary py-0 px-2" onclick="window.LiveMatrix.printSingleDprPage(${pageNo})"><i class="fa-solid fa-print me-1"></i>Print Page ${pageNo}</button>
                    </div>
                `;
            const secsHtml = group.map(sec => `
                <div class="bm-dpr-sec-card">
                    <h6 class="fw-bold text-primary mb-1"><i class="fa-solid ${sec.icon} me-2"></i>${escHtml(sec.title)}</h6>
                    <p class="mb-0 text-dark" style="font-size: 0.88rem; line-height: 1.48; white-space: pre-line;">${escHtml(sec.text || 'N/A')}</p>
                </div>
            `).join('');

            return `
                <div class="bm-dpr-sheet" data-dpr-page="${pageNo}">
                    <div class="bm-dpr-sheet-bg" aria-hidden="true"><img src="knowletive_print_bg.jpg" alt=""></div>
                    <div class="bm-dpr-sheet-inner">
                        ${headerHtml}
                        ${pageNo === 1 ? specsStripHtml : ''}
                        ${secsHtml}
                        <div class="d-flex justify-content-between align-items-center pt-2 mt-2 border-top border-secondary-subtle small text-muted">
                            <span>Business Matrix Intelligence Report</span>
                            <span>Page ${pageNo} / ${totalPages}</span>
                        </div>
                    </div>
                </div>
            `;
        }).join('');

        updateDprPrintPageVisibility();
    }

    function toggleDprPrintPreview() {
        const stdView = document.getElementById('dpr-standard-view');
        const prevWrap = document.getElementById('dpr-print-preview-wrap');
        const btn = document.getElementById('btn-dpr-print-preview');
        if (!stdView || !prevWrap) return;
        state.dprPrintPreviewVisible = !state.dprPrintPreviewVisible;
        if (state.dprPrintPreviewVisible) {
            renderDprPrintPages();
            stdView.style.display = 'none';
            prevWrap.style.display = 'block';
            if (btn) btn.innerHTML = '<i class="fa-solid fa-layer-group me-1"></i>Standard View';
        } else {
            stdView.style.display = 'block';
            prevWrap.style.display = 'none';
            if (btn) btn.innerHTML = '<i class="fa-solid fa-eye me-1"></i>Show Print Pages';
        }
    }

    function prevDprPrintPage() {
        if ((state.dprPrintPage || 1) > 1) {
            state.dprPrintPage -= 1;
            updateDprPrintPageVisibility();
        }
    }

    function nextDprPrintPage() {
        if ((state.dprPrintPage || 1) < (state.dprPrintTotalPages || 1)) {
            state.dprPrintPage += 1;
            updateDprPrintPageVisibility();
        }
    }

    function toggleDprShowAllPages() {
        updateDprPrintPageVisibility();
    }

    function printSingleDprPage(pageNum) {
        const prevWrap = document.getElementById('dpr-print-preview-wrap');
        if (!prevWrap) {
            window.print();
            return;
        }
        renderDprPrintPages();
        state.dprPrintPage = Number(pageNum || state.dprPrintPage || 1);
        updateDprPrintPageVisibility();
        prevWrap.classList.add('bm-print-single-mode');
        document.body.classList.add('bm-printing-dpr');
        const cleanup = () => {
            prevWrap.classList.remove('bm-print-single-mode');
            document.body.classList.remove('bm-printing-dpr');
            window.removeEventListener('afterprint', cleanup);
        };
        window.addEventListener('afterprint', cleanup);
        window.print();
    }

    function printCurrentDprPage() {
        printSingleDprPage(state.dprPrintPage || 1);
    }

    function printAllDprPages() {
        const prevWrap = document.getElementById('dpr-print-preview-wrap');
        if (prevWrap) {
            renderDprPrintPages();
            prevWrap.classList.remove('bm-print-single-mode');
        }
        document.body.classList.add('bm-printing-dpr');
        const cleanup = () => {
            document.body.classList.remove('bm-printing-dpr');
            window.removeEventListener('afterprint', cleanup);
        };
        window.addEventListener('afterprint', cleanup);
        window.print();
    }

    function printActiveWorkspace() {
        const bpModal = document.getElementById('blueprintModal');
        if (bpModal && bpModal.classList.contains('show')) {
            return printAllDprPages();
        }
        document.body.classList.remove('bm-printing-dpr');
        window.print();
    }

    if (typeof window !== 'undefined') {
        window.addEventListener('beforeprint', () => {
            const bpModal = document.getElementById('blueprintModal');
            if (bpModal && bpModal.classList.contains('show')) {
                document.body.classList.add('bm-printing-dpr');
                const prevWrap = document.getElementById('dpr-print-preview-wrap');
                if (prevWrap && !document.querySelector('#dpr-print-pages-container .bm-dpr-sheet')) {
                    renderDprPrintPages();
                }
            } else {
                document.body.classList.remove('bm-printing-dpr');
            }
        });
        window.addEventListener('afterprint', () => {
            document.body.classList.remove('bm-printing-dpr');
        });
    }

    // =========================================================================
    // SECTION 3: TWO CATEGORY & TWO SUBCATEGORY COMPARISON (/api/compare/*)
    // =========================================================================
    const compareState = {
        catCache: { india: null, international: null },
        catInitPromise: null,
        catInitialized: false,
        subInitPromise: null,
        subInitialized: false,
        lastSubPrimaryA: null,
        lastSubPrimaryB: null,
        compareApiAvailable: true,
    };

    function sourceDisplayName(src) {
        return src === 'international' ? 'Outside India (international_business_ideas)' : 'Indian Domestic (business_ideas)';
    }

    function sourceShortLabel(src) {
        return src === 'international' ? 'Outside India' : 'India Domestic';
    }

    function subPickerSourceCfg(src) {
        return src === 'international'
            ? {
                endpoint: '/api/international/subcategories?only_active=true',
                countField: 'international_ideas_count',
                expectedLabel: 'global ideas',
            }
            : {
                endpoint: '/api/india/subcategories',
                countField: 'total_ideas',
                expectedLabel: '20,000+ India ideas',
            };
    }

    async function fetchCompareCategories(src, force = false) {
        const key = src === 'international' ? 'international' : 'india';
        if (!force && Array.isArray(compareState.catCache[key])) {
            return compareState.catCache[key];
        }
        if (key === 'international') {
            const res = await apiJson('/api/international/categories?only_active=true');
            const list = (res.categories || [])
                .filter(c => Number(c.international_ideas_count || 0) > 0)
                .map(c => ({
                    value: c.category,
                    label: `${c.category} (${fmtNum(c.international_ideas_count || 0)})`,
                    sector: c.economic_sector || '',
                    count: Number(c.international_ideas_count || 0),
                }));
            compareState.catCache[key] = list;
            return list;
        }
        const res = await apiJson('/api/india/categories');
        const list = (res.categories || []).map(c => ({
            value: c.category,
            label: `${c.category} (${fmtNum(c.total_ideas || 0)})`,
            sector: c.economic_sector || '',
            count: Number(c.total_ideas || 0),
        }));
        compareState.catCache[key] = list;
        return list;
    }

    async function ensureCompareCategoriesInit() {
        if (compareState.catInitPromise) return compareState.catInitPromise;
        if (compareState.catInitialized) return refreshCategoryComparison();
        compareState.catInitPromise = (async () => {
            try {
                const srcA = document.getElementById('cmp-cat-source-a')?.value || 'india';
                const srcB = document.getElementById('cmp-cat-source-b')?.value || 'india';
                const [catsA, catsB] = await Promise.all([
                    fetchCompareCategories(srcA),
                    fetchCompareCategories(srcB),
                ]);
                cmpCatPickerA.setCategories(catsA);
                cmpCatPickerB.setCategories(catsB);

                const valAEl = document.getElementById('cmp-cat-value-a');
                const valBEl = document.getElementById('cmp-cat-value-b');
                if (valAEl && (!valAEl.value || valAEl.value === 'All') && catsA.length) {
                    cmpCatPickerA.setValue(catsA[0].value, true);
                }
                if (valBEl && (!valBEl.value || valBEl.value === 'All') && catsB.length) {
                    const idxB = (srcA === srcB && catsB.length > 1) ? 1 : 0;
                    cmpCatPickerB.setValue(catsB[idxB].value, true);
                }
                compareState.catInitialized = true;
                await refreshCategoryComparison();
            } catch (err) {
                console.error('[LiveMatrix] Compare categories init error:', err);
            } finally {
                compareState.catInitPromise = null;
            }
        })();
        return compareState.catInitPromise;
    }

    async function ensureCompareSubcategoriesInit() {
        if (compareState.subInitPromise) return compareState.subInitPromise;
        if (compareState.subInitialized) return refreshSubcategoryComparison();
        compareState.subInitPromise = (async () => {
            try {
                const srcA = document.getElementById('cmp-sub-source-a')?.value || 'india';
                const srcB = document.getElementById('cmp-sub-source-b')?.value || 'india';
                const [catsA, catsB] = await Promise.all([
                    fetchCompareCategories(srcA),
                    fetchCompareCategories(srcB),
                ]);
                cmpSubCatFilterPickerA.setCategories(catsA);
                cmpSubCatFilterPickerB.setCategories(catsB);

                await Promise.all([
                    cmpSubPickerA.ensureLoaded(),
                    cmpSubPickerB.ensureLoaded(),
                ]);

                const subAEl = document.getElementById('cmp-sub-value-a');
                const subBEl = document.getElementById('cmp-sub-value-b');
                const itemsA = cmpSubPickerA.getItems();
                const itemsB = cmpSubPickerB.getItems();
                if (subAEl && (!subAEl.value || subAEl.value === 'All') && itemsA.length) {
                    cmpSubPickerA.setValue(itemsA[0].subcategory, true);
                }
                if (subBEl && (!subBEl.value || subBEl.value === 'All') && itemsB.length) {
                    const idxB = (srcA === srcB && itemsB.length > 1) ? 1 : 0;
                    cmpSubPickerB.setValue(itemsB[idxB].subcategory, true);
                }
                compareState.subInitialized = true;
                await refreshSubcategoryComparison();
            } catch (err) {
                console.error('[LiveMatrix] Compare subcategories init error:', err);
            } finally {
                compareState.subInitPromise = null;
            }
        })();
        return compareState.subInitPromise;
    }

    function openIdeaModalForSource(source, id) {
        if (!id) return;
        if (source === 'international') return openIntlIdeaModal(id);
        return openIndiaIdeaModal(id);
    }

    async function sendSampleToSubcategoryCompare(side, source, category, subcategory) {
        if (typeof window.showPage === 'function') {
            window.showPage('page_compare_subcategories');
        }
        await ensureCompareSubcategoriesInit();
        const isA = side === 'a';
        const srcEl = document.getElementById(isA ? 'cmp-sub-source-a' : 'cmp-sub-source-b');
        const catPicker = isA ? cmpSubCatFilterPickerA : cmpSubCatFilterPickerB;
        const subPicker = isA ? cmpSubPickerA : cmpSubPickerB;
        if (srcEl) {
            srcEl.value = source === 'international' ? 'international' : 'india';
        }
        const cats = await fetchCompareCategories(srcEl?.value || 'india');
        catPicker.setCategories(cats);
        catPicker.setValue(category || 'All', true);
        subPicker.setSourceConfig(subPickerSourceCfg(srcEl?.value || 'india'));
        await subPicker.resetOnTaxonomyChange();
        subPicker.setValue(subcategory, true);
        await refreshSubcategoryComparison();
    }

    function renderCategorySampleList(containerId, items, source, targetSide) {
        const box = document.getElementById(containerId);
        if (!box) return;
        if (!items || !items.length) {
            box.innerHTML = '<div class="text-muted py-2">No sample subcategories available for this category.</div>';
            return;
        }
        box.innerHTML = items.map(it => {
            const inv = String(it.investment || 'N/A').split('(')[0].trim();
            return `<div class="p-2 rounded-2 d-flex justify-content-between align-items-center gap-2" style="background-color: var(--bg-subtle-box); border: 1px solid var(--border-color);">
                <div style="min-width: 0; flex: 1 1 auto;">
                    <div class="fw-semibold text-truncate">${escHtml(it.subcategory || it.business_name)}</div>
                    <div class="text-muted text-truncate" style="font-size: 0.72rem;">
                        ${escHtml(it.scale || 'N/A')} • ${escHtml(inv)} • AI: ${escHtml(it.ai || 'No')} • Robots: ${escHtml(it.robots || 'No')} • ${escHtml(it.location || '')}
                    </div>
                </div>
                <div class="d-flex gap-1 flex-shrink-0">
                    <button type="button" class="btn btn-sm btn-outline-primary py-0 px-2 cmp-cat-view-btn" data-src="${escHtml(source)}" data-id="${Number(it.id)}" title="View full 360° DPR"><i class="fa-solid fa-eye"></i></button>
                    <button type="button" class="btn btn-sm btn-outline-secondary py-0 px-2 cmp-cat-sub-btn" data-side="${escHtml(targetSide)}" data-src="${escHtml(source)}" data-sub="${escHtml(it.subcategory || '')}" title="Use in Subcategory Comparison">Compare</button>
                </div>
            </div>`;
        }).join('');

        box.querySelectorAll('.cmp-cat-view-btn').forEach(btn => {
            btn.addEventListener('click', () => openIdeaModalForSource(btn.dataset.src, Number(btn.dataset.id)));
        });
        box.querySelectorAll('.cmp-cat-sub-btn').forEach(btn => {
            const catVal = document.getElementById(btn.dataset.side === 'a' ? 'cmp-cat-value-a' : 'cmp-cat-value-b')?.value || 'All';
            btn.addEventListener('click', () => sendSampleToSubcategoryCompare(btn.dataset.side, btn.dataset.src, catVal, btn.dataset.sub));
        });
    }

    function buildClientSideInvSummary(items, isIntl) {
        const buckets = { '< ₹5L': 0, '₹5L–₹10L': 0, '₹10L–₹25L': 0, '₹25L–₹50L': 0, '₹50L–₹1Cr': 0, '> ₹1Cr': 0 };
        let min = null, max = null, sum = 0, parsedCount = 0;
        items.forEach(it => {
            const raw = isIntl ? (it.investment_required_in_india || it.original_investment) : it.investment_required;
            const v = parseInvestmentINR(raw);
            if (!v || v <= 0) return;
            min = min === null ? v : Math.min(min, v);
            max = max === null ? v : Math.max(max, v);
            sum += v;
            parsedCount++;
            if (v < 500000) buckets['< ₹5L']++;
            else if (v < 1000000) buckets['₹5L–₹10L']++;
            else if (v < 2500000) buckets['₹10L–₹25L']++;
            else if (v < 5000000) buckets['₹25L–₹50L']++;
            else if (v < 10000000) buckets['₹50L–₹1Cr']++;
            else buckets['> ₹1Cr']++;
        });
        return {
            min_inr: min || 0,
            max_inr: max || 0,
            avg_inr: parsedCount ? sum / parsedCount : 0,
            parsed_count: parsedCount,
            buckets,
        };
    }

    async function fallbackCategoryProfile(src, category) {
        const isIntl = src === 'international';
        const endpoint = isIntl ? '/api/international/ideas' : '/api/india/ideas';
        const [cats, ideasRes] = await Promise.all([
            fetchCompareCategories(src),
            apiJson(`${endpoint}?category=${encodeURIComponent(category)}&limit=500`),
        ]);
        const catMeta = cats.find(c => c.value === category) || {};
        const items = ideasRes.items || [];
        const total = Number(ideasRes.total || catMeta.count || items.length);
        const aiSample = items.filter(i => i.ai_implementation === 'Yes').length;
        const robSample = items.filter(i => i.robots_used === 'Yes').length;
        const denom = Math.max(1, items.length);
        const ratio = items.length ? total / items.length : 1;
        const countScale = kw => Math.round(items.filter(i => String((isIntl ? i.business_type : i.scale_of_business) || '').toLowerCase().includes(kw)).length * ratio);
        const locCounts = {};
        items.forEach(i => {
            const loc = isIntl ? (i.source_country || '') : (i.source_city || i.source_state || '');
            if (loc) locCounts[loc] = (locCounts[loc] || 0) + 1;
        });
        return {
            found: total > 0,
            source: src,
            category,
            economic_sector: catMeta.sector || (items[0]?.economic_sector || ''),
            total_ideas: total,
            subcategories_count: total,
            ai_enabled: Math.round(aiSample * ratio),
            ai_pct: Number(((aiSample / denom) * 100).toFixed(2)),
            robots_used: Math.round(robSample * ratio),
            robot_pct: Number(((robSample / denom) * 100).toFixed(2)),
            scale_breakdown: { Micro: countScale('micro'), Small: countScale('small'), Medium: countScale('medium'), Startup: countScale('startup') },
            business_types: [],
            top_locations: Object.entries(locCounts).sort((a, b) => b[1] - a[1]).slice(0, 5).map(([label, count]) => ({ label, count })),
            investment: buildClientSideInvSummary(items, isIntl),
            top_subcategories: items.slice(0, 10).map(it => ({
                id: it.id,
                subcategory: it.subcategory || '',
                business_name: it.business_name || it.subcategory || '',
                scale: (isIntl ? it.business_type : it.scale_of_business) || '',
                investment: (isIntl ? it.investment_required_in_india : it.investment_required) || 'N/A',
                ai: it.ai_implementation || 'No',
                robots: it.robots_used || 'No',
                location: isIntl ? [it.source_city, it.source_country].filter(Boolean).join(', ') : [it.source_city, it.source_state].filter(Boolean).join(', '),
            })),
            sample_policies: items[0]?.government_policies || items[0]?.required_changes_for_india || 'Refer detailed ideas',
            sample_finance: items[0]?.source_of_finance || items[0]?.indian_market_potential || 'Refer detailed ideas',
        };
    }

    async function fallbackSubcategoryProfile(src, category, subcategory) {
        const isIntl = src === 'international';
        const endpoint = isIntl ? '/api/international/ideas' : '/api/india/ideas';
        const p = new URLSearchParams({ subcategory, limit: '25' });
        if (category && category !== 'All') p.set('category', category);
        const res = await apiJson(`${endpoint}?${p.toString()}`);
        const items = res.items || [];
        const total = Number(res.total || items.length);
        const normalize = it => ({
            id: it.id,
            sr_no: it.sr_no || it.id,
            business_name: it.business_name || it.subcategory || '',
            economic_sector: it.economic_sector || '',
            category: it.category || '',
            subcategory: it.subcategory || '',
            scale: (isIntl ? it.business_type : it.scale_of_business) || '',
            description: it.business_description || '',
            requirements: it.business_requirements || it.required_changes_for_india || '',
            investment_required: (isIntl ? (it.investment_required_in_india || it.original_investment) : it.investment_required) || '',
            original_investment: isIntl ? `${it.original_investment || ''} (${it.original_currency || ''})` : '',
            capital_investment: it.capital_investment || '',
            source_of_finance: it.source_of_finance || '',
            bank_loan_facilities: it.bank_loan_facilities || '',
            government_policies: it.government_policies || '',
            government_subsidies: it.government_subsidies || '',
            documents_required: it.documents_required || '',
            area: it.area || '',
            location: isIntl ? [it.source_city, it.source_country].filter(Boolean).join(', ') : (it.location || [it.source_city, it.source_state].filter(Boolean).join(', ')),
            suitable_indian_locations: it.suitable_indian_locations || '',
            india_adaptation_possibility: it.india_adaptation_possibility || 'Domestic (Native)',
            indian_market_potential: it.indian_market_potential || '',
            indian_competitors: it.indian_competitors || '',
            required_changes_for_india: it.required_changes_for_india || '',
            machinery_and_equipment: it.machinery_and_equipment || it.machinery_equipment || '',
            raw_material: it.raw_material || '',
            employment: it.employment || '',
            skills_required: it.skills_required || '',
            technology_required: it.technology_required || '',
            ai_implementation: it.ai_implementation || 'No',
            robots_used: it.robots_used || 'No',
        });
        const normItems = items.map(normalize);
        const aiCnt = items.filter(i => i.ai_implementation === 'Yes').length;
        const robCnt = items.filter(i => i.robots_used === 'Yes').length;
        return {
            found: total > 0,
            source: src,
            category: normItems[0]?.category || category,
            subcategory: normItems[0]?.subcategory || subcategory,
            economic_sector: normItems[0]?.economic_sector || '',
            total_ideas: total,
            ai_enabled: aiCnt,
            ai_pct: total ? Number(((aiCnt / Math.max(1, items.length)) * 100).toFixed(2)) : 0,
            robots_used: robCnt,
            robot_pct: total ? Number(((robCnt / Math.max(1, items.length)) * 100).toFixed(2)) : 0,
            investment: buildClientSideInvSummary(items, isIntl),
            primary_idea: normItems[0] || {},
            ideas: normItems,
        };
    }

    async function refreshCategoryComparison() {
        const srcA = document.getElementById('cmp-cat-source-a')?.value || 'india';
        const srcB = document.getElementById('cmp-cat-source-b')?.value || 'india';
        const catA = (document.getElementById('cmp-cat-value-a')?.value || '').trim();
        const catB = (document.getElementById('cmp-cat-value-b')?.value || '').trim();
        const tbody = document.getElementById('cmp-cat-table-body');
        const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };

        if (!catA || catA === 'All' || !catB || catB === 'All') {
            if (tbody) tbody.innerHTML = '<tr><td colspan="4" class="text-center text-muted py-4">Select both Category A and Category B above to compare.</td></tr>';
            return;
        }

        if (tbody) {
            tbody.innerHTML = '<tr><td colspan="4" class="text-center text-muted py-4"><span class="spinner-border spinner-border-sm text-primary me-2"></span>Comparing categories from MySQL...</td></tr>';
        }

        try {
            const qs = new URLSearchParams({
                source_a: srcA,
                category_a: catA,
                source_b: srcB,
                category_b: catB,
            });
            let data;
            if (compareState.compareApiAvailable) {
                try {
                    data = await apiJson(`/api/compare/categories?${qs.toString()}`, 45000);
                } catch (apiErr) {
                    if (apiErr && /HTTP 404/.test(apiErr.message || '')) {
                        compareState.compareApiAvailable = false;
                    } else {
                        throw apiErr;
                    }
                }
            }
            if (!data) {
                const [side_a, side_b] = await Promise.all([
                    fallbackCategoryProfile(srcA, catA),
                    fallbackCategoryProfile(srcB, catB),
                ]);
                data = { side_a, side_b };
            }
            const a = data.side_a || {};
            const b = data.side_b || {};

            setText('cmp-cat-a-badge', `Category A • ${sourceShortLabel(srcA)}`);
            setText('cmp-cat-a-title', a.category || catA);
            setText('cmp-cat-a-sector', a.economic_sector || 'MSME & Industry');
            setText('cmp-cat-a-ideas', fmtNum(a.total_ideas || 0));
            setText('cmp-cat-a-subs', fmtNum(a.subcategories_count || 0));
            setText('cmp-cat-a-inv', formatCurrencyShort(a.investment?.avg_inr));
            setText('cmp-cat-a-tech', `${Number(a.ai_pct || 0)}% / ${Number(a.robot_pct || 0)}%`);

            setText('cmp-cat-b-badge', `Category B • ${sourceShortLabel(srcB)}`);
            setText('cmp-cat-b-title', b.category || catB);
            setText('cmp-cat-b-sector', b.economic_sector || 'MSME & Industry');
            setText('cmp-cat-b-ideas', fmtNum(b.total_ideas || 0));
            setText('cmp-cat-b-subs', fmtNum(b.subcategories_count || 0));
            setText('cmp-cat-b-inv', formatCurrencyShort(b.investment?.avg_inr));
            setText('cmp-cat-b-tech', `${Number(b.ai_pct || 0)}% / ${Number(b.robot_pct || 0)}%`);

            setText('cmp-cat-th-a', `${a.category || catA} (${sourceShortLabel(srcA)})`);
            setText('cmp-cat-th-b', `${b.category || catB} (${sourceShortLabel(srcB)})`);
            setText('cmp-cat-subs-title-a', `Sample Subcategories — ${a.category || catA}`);
            setText('cmp-cat-subs-title-b', `Sample Subcategories — ${b.category || catB}`);

            const diffIdeas = Number(a.total_ideas || 0) - Number(b.total_ideas || 0);
            const diffSubs = Number(a.subcategories_count || 0) - Number(b.subcategories_count || 0);
            const diffAi = (Number(a.ai_pct || 0) - Number(b.ai_pct || 0)).toFixed(2);
            const diffRob = (Number(a.robot_pct || 0) - Number(b.robot_pct || 0)).toFixed(2);
            const avgA = Number(a.investment?.avg_inr || 0);
            const avgB = Number(b.investment?.avg_inr || 0);
            const diffAvg = avgA && avgB ? avgA - avgB : 0;

            const insightParts = [
                `Comparing "${a.category || catA}" (${fmtNum(a.total_ideas)} ideas, ${fmtNum(a.subcategories_count)} subcategories) vs "${b.category || catB}" (${fmtNum(b.total_ideas)} ideas, ${fmtNum(b.subcategories_count)} subcategories).`,
                avgA && avgB
                    ? `Average capital is ${formatCurrencyShort(avgA)} vs ${formatCurrencyShort(avgB)} (${diffAvg >= 0 ? 'Category A higher by ' : 'Category B higher by '}${formatCurrencyShort(Math.abs(diffAvg))}).`
                    : '',
                `AI adoption is ${a.ai_pct || 0}% vs ${b.ai_pct || 0}% and Robotics usage is ${a.robot_pct || 0}% vs ${b.robot_pct || 0}%.`,
            ].filter(Boolean);
            setText('cmp-cat-insight-text', insightParts.join(' '));
            setText('cmp-cat-subtitle', `Comparing "${a.category || catA}" (${sourceShortLabel(srcA)}) vs "${b.category || catB}" (${sourceShortLabel(srcB)}) from MySQL.`);

            const fmtScale = obj => {
                const sb = obj.scale_breakdown || {};
                const parts = ['Micro', 'Small', 'Medium', 'Startup']
                    .filter(k => Number(sb[k] || 0) > 0)
                    .map(k => `${k}: ${fmtNum(sb[k])}`);
                return parts.length ? parts.join(' | ') : 'N/A';
            };
            const fmtTopLocs = obj => {
                const locs = obj.top_locations || [];
                return locs.length ? locs.slice(0, 4).map(l => `${l.label} (${fmtNum(l.count)})`).join(', ') : 'N/A';
            };
            const fmtTypes = obj => {
                const bt = obj.business_types || [];
                return bt.length ? bt.slice(0, 3).map(t => `${t.label} (${fmtNum(t.count)})`).join(', ') : 'N/A';
            };

            const rows = [
                {
                    dim: 'Dataset & Table',
                    aVal: `<span class="badge bg-primary-subtle text-primary">${escHtml(sourceDisplayName(srcA))}</span>`,
                    bVal: `<span class="badge bg-info-subtle text-info">${escHtml(sourceDisplayName(srcB))}</span>`,
                    delta: srcA === srcB ? 'Same Dataset' : 'Cross-Dataset Comparison',
                },
                {
                    dim: 'Economic Sector(s)',
                    aVal: escHtml(a.economic_sector || 'N/A'),
                    bVal: escHtml(b.economic_sector || 'N/A'),
                    delta: a.economic_sector === b.economic_sector ? 'Same Economic Sector' : 'Different Sectors',
                },
                {
                    dim: 'Total Business Ideas',
                    aVal: `<strong class="text-primary">${fmtNum(a.total_ideas || 0)}</strong>`,
                    bVal: `<strong style="color: var(--secondary-teal);">${fmtNum(b.total_ideas || 0)}</strong>`,
                    delta: diffIdeas === 0 ? 'Equal volume' : `${diffIdeas > 0 ? 'A +' : 'B +'}${fmtNum(Math.abs(diffIdeas))} ideas`,
                },
                {
                    dim: 'Distinct Subcategories',
                    aVal: `<strong>${fmtNum(a.subcategories_count || 0)}</strong>`,
                    bVal: `<strong>${fmtNum(b.subcategories_count || 0)}</strong>`,
                    delta: diffSubs === 0 ? 'Equal breadth' : `${diffSubs > 0 ? 'A +' : 'B +'}${fmtNum(Math.abs(diffSubs))} niches`,
                },
                {
                    dim: 'Average Investment (INR)',
                    aVal: `<strong class="text-success">${escHtml(formatCurrencyShort(avgA))}</strong>`,
                    bVal: `<strong class="text-success">${escHtml(formatCurrencyShort(avgB))}</strong>`,
                    delta: avgA && avgB
                        ? (diffAvg === 0 ? 'Equal avg investment' : `${diffAvg > 0 ? 'A higher by ' : 'B higher by '}${escHtml(formatCurrencyShort(Math.abs(diffAvg)))}`)
                        : 'Insufficient parsed range',
                },
                {
                    dim: 'Investment Range (Min → Max)',
                    aVal: `${escHtml(formatCurrencyShort(a.investment?.min_inr))} → ${escHtml(formatCurrencyShort(a.investment?.max_inr))}`,
                    bVal: `${escHtml(formatCurrencyShort(b.investment?.min_inr))} → ${escHtml(formatCurrencyShort(b.investment?.max_inr))}`,
                    delta: `${fmtNum(a.investment?.parsed_count || 0)} vs ${fmtNum(b.investment?.parsed_count || 0)} parsed records`,
                },
                {
                    dim: 'AI Implementation Rate',
                    aVal: `<span class="badge-ai">${Number(a.ai_pct || 0)}%</span> (${fmtNum(a.ai_enabled || 0)} ideas)`,
                    bVal: `<span class="badge-ai">${Number(b.ai_pct || 0)}%</span> (${fmtNum(b.ai_enabled || 0)} ideas)`,
                    delta: `${Number(diffAi) >= 0 ? 'A +' : 'B +'}${Math.abs(Number(diffAi)).toFixed(2)} pp`,
                },
                {
                    dim: 'Robotics Usage Rate',
                    aVal: `<span class="badge-robot">${Number(a.robot_pct || 0)}%</span> (${fmtNum(a.robots_used || 0)} ideas)`,
                    bVal: `<span class="badge-robot">${Number(b.robot_pct || 0)}%</span> (${fmtNum(b.robots_used || 0)} ideas)`,
                    delta: `${Number(diffRob) >= 0 ? 'A +' : 'B +'}${Math.abs(Number(diffRob)).toFixed(2)} pp`,
                },
                {
                    dim: 'Scale Distribution',
                    aVal: `<span class="small">${escHtml(fmtScale(a))}</span>`,
                    bVal: `<span class="small">${escHtml(fmtScale(b))}</span>`,
                    delta: 'Micro / Small / Medium / Startup',
                },
                {
                    dim: 'Top Business Types',
                    aVal: `<span class="small">${escHtml(fmtTypes(a))}</span>`,
                    bVal: `<span class="small">${escHtml(fmtTypes(b))}</span>`,
                    delta: 'Dominant operating models',
                },
                {
                    dim: 'Top Locations / Hubs',
                    aVal: `<span class="small">${escHtml(fmtTopLocs(a))}</span>`,
                    bVal: `<span class="small">${escHtml(fmtTopLocs(b))}</span>`,
                    delta: 'Geographic concentration',
                },
                {
                    dim: 'Key Policy / Localization Highlight',
                    aVal: `<span class="small">${escHtml(a.sample_policies || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(b.sample_policies || 'N/A')}</span>`,
                    delta: 'Policy & regulatory profile',
                },
                {
                    dim: 'Key Finance / Market Potential',
                    aVal: `<span class="small">${escHtml(a.sample_finance || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(b.sample_finance || 'N/A')}</span>`,
                    delta: 'Funding & demand notes',
                },
            ];

            if (tbody) {
                tbody.innerHTML = rows.map(r => `<tr>
                    <td><strong>${escHtml(r.dim)}</strong></td>
                    <td>${r.aVal}</td>
                    <td>${r.bVal}</td>
                    <td class="small text-muted fw-semibold">${escHtml(r.delta)}</td>
                </tr>`).join('');
            }

            renderCategorySampleList('cmp-cat-subs-a', a.top_subcategories || [], srcA, 'a');
            renderCategorySampleList('cmp-cat-subs-b', b.top_subcategories || [], srcB, 'b');

            if (window.Chart) {
                const { text, grid } = chartColors();
                const labelA = (a.category || catA).slice(0, 22);
                const labelB = (b.category || catB).slice(0, 22);

                destroyChart('cmpCatTech');
                const c1 = document.getElementById('chart-cmp-cat-tech')?.getContext('2d');
                if (c1) {
                    setChart('cmpCatTech', new Chart(c1, {
                        type: 'bar',
                        data: {
                            labels: ['AI Implementation (%)', 'Robotics Used (%)'],
                            datasets: [
                                { label: `A: ${labelA}`, data: [a.ai_pct || 0, a.robot_pct || 0], backgroundColor: '#2563eb', borderRadius: 6 },
                                { label: `B: ${labelB}`, data: [b.ai_pct || 0, b.robot_pct || 0], backgroundColor: '#0d9488', borderRadius: 6 },
                            ],
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            scales: { x: { ticks: { color: text }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid }, max: 100 } },
                            plugins: { legend: { labels: { color: text } } },
                        },
                    }));
                }

                destroyChart('cmpCatScale');
                const c2 = document.getElementById('chart-cmp-cat-scale')?.getContext('2d');
                if (c2) {
                    const scaleKeys = ['Micro', 'Small', 'Medium', 'Startup'];
                    const totA = Math.max(1, Number(a.total_ideas || 0));
                    const totB = Math.max(1, Number(b.total_ideas || 0));
                    setChart('cmpCatScale', new Chart(c2, {
                        type: 'bar',
                        data: {
                            labels: scaleKeys,
                            datasets: [
                                {
                                    label: `A: ${labelA} (%)`,
                                    data: scaleKeys.map(k => Number(((Number(a.scale_breakdown?.[k] || 0) / totA) * 100).toFixed(1))),
                                    backgroundColor: '#2563eb',
                                    borderRadius: 6,
                                },
                                {
                                    label: `B: ${labelB} (%)`,
                                    data: scaleKeys.map(k => Number(((Number(b.scale_breakdown?.[k] || 0) / totB) * 100).toFixed(1))),
                                    backgroundColor: '#0d9488',
                                    borderRadius: 6,
                                },
                            ],
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            scales: { x: { ticks: { color: text }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid }, max: 100 } },
                            plugins: { legend: { labels: { color: text } } },
                        },
                    }));
                }

                destroyChart('cmpCatInv');
                const c3 = document.getElementById('chart-cmp-cat-inv')?.getContext('2d');
                if (c3) {
                    const bucketKeys = ['< ₹5L', '₹5L–₹10L', '₹10L–₹25L', '₹25L–₹50L', '₹50L–₹1Cr', '> ₹1Cr'];
                    const pA = Math.max(1, Number(a.investment?.parsed_count || 0));
                    const pB = Math.max(1, Number(b.investment?.parsed_count || 0));
                    setChart('cmpCatInv', new Chart(c3, {
                        type: 'bar',
                        data: {
                            labels: bucketKeys,
                            datasets: [
                                {
                                    label: `A: ${labelA} (%)`,
                                    data: bucketKeys.map(k => Number(((Number(a.investment?.buckets?.[k] || 0) / pA) * 100).toFixed(1))),
                                    backgroundColor: '#3b82f6',
                                    borderRadius: 6,
                                },
                                {
                                    label: `B: ${labelB} (%)`,
                                    data: bucketKeys.map(k => Number(((Number(b.investment?.buckets?.[k] || 0) / pB) * 100).toFixed(1))),
                                    backgroundColor: '#14b8a6',
                                    borderRadius: 6,
                                },
                            ],
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            scales: { x: { ticks: { color: text, font: { size: 9 } }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid }, max: 100 } },
                            plugins: { legend: { labels: { color: text } } },
                        },
                    }));
                }
            }
        } catch (err) {
            console.error('[LiveMatrix] Category compare error:', err);
            if (tbody) tbody.innerHTML = `<tr><td colspan="4" class="text-center text-danger py-4">Failed to compare categories: ${escHtml(err.message)}</td></tr>`;
        }
    }

    function renderSubcategoryIdeasList(containerId, ideas, source) {
        const box = document.getElementById(containerId);
        if (!box) return;
        if (!ideas || !ideas.length) {
            box.innerHTML = '<div class="text-muted py-2">No matching records found for this subcategory.</div>';
            return;
        }
        box.innerHTML = ideas.map(it => {
            const inv = String(it.investment_required || 'N/A').split('(')[0].trim();
            return `<div class="p-2 rounded-2 d-flex justify-content-between align-items-center gap-2" style="background-color: var(--bg-subtle-box); border: 1px solid var(--border-color);">
                <div style="min-width: 0; flex: 1 1 auto;">
                    <div class="fw-semibold text-truncate">#${escHtml(it.sr_no || it.id)} • ${escHtml(it.business_name || it.subcategory)}</div>
                    <div class="text-muted text-truncate" style="font-size: 0.72rem;">
                        ${escHtml(it.scale || 'N/A')} • ${escHtml(inv)} • AI: ${escHtml(it.ai_implementation || 'No')} • Robots: ${escHtml(it.robots_used || 'No')} • ${escHtml(it.location || '')}
                    </div>
                </div>
                <button type="button" class="btn btn-sm btn-outline-primary py-0 px-2 flex-shrink-0 cmp-sub-view-btn" data-src="${escHtml(source)}" data-id="${Number(it.id)}">
                    <i class="fa-solid fa-eye me-1"></i>View
                </button>
            </div>`;
        }).join('');

        box.querySelectorAll('.cmp-sub-view-btn').forEach(btn => {
            btn.addEventListener('click', () => openIdeaModalForSource(btn.dataset.src, Number(btn.dataset.id)));
        });
    }

    async function refreshSubcategoryComparison() {
        const srcA = document.getElementById('cmp-sub-source-a')?.value || 'india';
        const srcB = document.getElementById('cmp-sub-source-b')?.value || 'india';
        const catA = (document.getElementById('cmp-sub-cat-value-a')?.value || 'All').trim() || 'All';
        const catB = (document.getElementById('cmp-sub-cat-value-b')?.value || 'All').trim() || 'All';
        const subA = (document.getElementById('cmp-sub-value-a')?.value || '').trim();
        const subB = (document.getElementById('cmp-sub-value-b')?.value || '').trim();
        const tbody = document.getElementById('cmp-sub-table-body');
        const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };

        if (!subA || subA === 'All' || !subB || subB === 'All') {
            if (tbody) tbody.innerHTML = '<tr><td colspan="4" class="text-center text-muted py-4">Select both Subcategory A and Subcategory B above to compare blueprints.</td></tr>';
            return;
        }

        if (tbody) {
            tbody.innerHTML = '<tr><td colspan="4" class="text-center text-muted py-4"><span class="spinner-border spinner-border-sm text-primary me-2"></span>Comparing subcategories from MySQL...</td></tr>';
        }

        try {
            const qs = new URLSearchParams({
                source_a: srcA,
                category_a: catA,
                subcategory_a: subA,
                source_b: srcB,
                category_b: catB,
                subcategory_b: subB,
            });
            let data;
            if (compareState.compareApiAvailable) {
                try {
                    data = await apiJson(`/api/compare/subcategories?${qs.toString()}`, 20000);
                } catch (apiErr) {
                    if (apiErr && /HTTP 404/.test(apiErr.message || '')) {
                        compareState.compareApiAvailable = false;
                    } else {
                        throw apiErr;
                    }
                }
            }
            if (!data) {
                const [side_a, side_b] = await Promise.all([
                    fallbackSubcategoryProfile(srcA, catA, subA),
                    fallbackSubcategoryProfile(srcB, catB, subB),
                ]);
                data = { side_a, side_b };
            }
            const a = data.side_a || {};
            const b = data.side_b || {};
            const pA = a.primary_idea || {};
            const pB = b.primary_idea || {};

            compareState.lastSubPrimaryA = pA.id ? { source: srcA, id: pA.id } : null;
            compareState.lastSubPrimaryB = pB.id ? { source: srcB, id: pB.id } : null;

            const btnViewA = document.getElementById('btn-cmp-sub-a-view');
            const btnViewB = document.getElementById('btn-cmp-sub-b-view');
            if (btnViewA) btnViewA.classList.toggle('d-none', !pA.id);
            if (btnViewB) btnViewB.classList.toggle('d-none', !pB.id);

            const invDisplayA = String(pA.investment_required || formatCurrencyShort(a.investment?.avg_inr) || 'N/A').split('(')[0].trim();
            const invDisplayB = String(pB.investment_required || formatCurrencyShort(b.investment?.avg_inr) || 'N/A').split('(')[0].trim();

            setText('cmp-sub-a-badge', `Subcategory A • ${sourceShortLabel(srcA)}`);
            setText('cmp-sub-a-title', a.subcategory || subA);
            setText('cmp-sub-a-cat', `${a.category || '--'} (${a.economic_sector || '--'})`);
            setText('cmp-sub-a-ideas', fmtNum(a.total_ideas || 0));
            setText('cmp-sub-a-scale', pA.scale || 'N/A');
            setText('cmp-sub-a-inv', invDisplayA || 'N/A');
            setText('cmp-sub-a-tech', `${pA.ai_implementation || 'No'} / ${pA.robots_used || 'No'}`);

            setText('cmp-sub-b-badge', `Subcategory B • ${sourceShortLabel(srcB)}`);
            setText('cmp-sub-b-title', b.subcategory || subB);
            setText('cmp-sub-b-cat', `${b.category || '--'} (${b.economic_sector || '--'})`);
            setText('cmp-sub-b-ideas', fmtNum(b.total_ideas || 0));
            setText('cmp-sub-b-scale', pB.scale || 'N/A');
            setText('cmp-sub-b-inv', invDisplayB || 'N/A');
            setText('cmp-sub-b-tech', `${pB.ai_implementation || 'No'} / ${pB.robots_used || 'No'}`);

            setText('cmp-sub-th-a', `${a.subcategory || subA} (${sourceShortLabel(srcA)})`);
            setText('cmp-sub-th-b', `${b.subcategory || subB} (${sourceShortLabel(srcB)})`);
            setText('cmp-sub-ideas-title-a', `Matching Records — ${a.subcategory || subA}`);
            setText('cmp-sub-ideas-title-b', `Matching Records — ${b.subcategory || subB}`);

            const avgA = Number(a.investment?.avg_inr || 0);
            const avgB = Number(b.investment?.avg_inr || 0);
            const diffAvg = avgA && avgB ? avgA - avgB : 0;
            const invSummary = avgA && avgB
                ? `Parsed midpoint capital is ${formatCurrencyShort(avgA)} vs ${formatCurrencyShort(avgB)} (${diffAvg === 0 ? 'equal capital' : (diffAvg > 0 ? 'A requires ' : 'B requires ') + formatCurrencyShort(Math.abs(diffAvg)) + ' more'}).`
                : 'See side-by-side capital breakdown below.';
            setText(
                'cmp-sub-insight-text',
                `"${a.subcategory || subA}" (${a.category || '--'}) vs "${b.subcategory || subB}" (${b.category || '--'}): ${invSummary} Scale is ${pA.scale || 'N/A'} vs ${pB.scale || 'N/A'}, with AI (${pA.ai_implementation || 'No'} vs ${pB.ai_implementation || 'No'}) and Robotics (${pA.robots_used || 'No'} vs ${pB.robots_used || 'No'}).`
            );
            setText('cmp-sub-subtitle', `Comparing "${a.subcategory || subA}" (${sourceShortLabel(srcA)}) vs "${b.subcategory || subB}" (${sourceShortLabel(srcB)}) across full blueprint specs.`);

            const diffText = (va, vb, sameMsg = 'Same', diffMsg = 'Different') => {
                const sa = String(va || '').trim();
                const sb = String(vb || '').trim();
                if (!sa && !sb) return 'Not specified';
                return sa.toLowerCase() === sb.toLowerCase() ? sameMsg : diffMsg;
            };

            const rows = [
                {
                    dim: 'Dataset & Table',
                    aVal: `<span class="badge bg-primary-subtle text-primary">${escHtml(sourceDisplayName(srcA))}</span>`,
                    bVal: `<span class="badge bg-info-subtle text-info">${escHtml(sourceDisplayName(srcB))}</span>`,
                    delta: srcA === srcB ? 'Same Dataset' : 'Cross-Dataset',
                },
                {
                    dim: 'Economic Sector',
                    aVal: escHtml(a.economic_sector || pA.economic_sector || 'N/A'),
                    bVal: escHtml(b.economic_sector || pB.economic_sector || 'N/A'),
                    delta: diffText(a.economic_sector, b.economic_sector, 'Same Sector', 'Different Sectors'),
                },
                {
                    dim: 'Category',
                    aVal: `<strong>${escHtml(a.category || pA.category || 'N/A')}</strong>`,
                    bVal: `<strong>${escHtml(b.category || pB.category || 'N/A')}</strong>`,
                    delta: diffText(a.category, b.category, 'Same Category', 'Cross-Category'),
                },
                {
                    dim: 'Subcategory & Records',
                    aVal: `<strong>${escHtml(a.subcategory || subA)}</strong> (${fmtNum(a.total_ideas || 0)} records)`,
                    bVal: `<strong>${escHtml(b.subcategory || subB)}</strong> (${fmtNum(b.total_ideas || 0)} records)`,
                    delta: `${Number(a.total_ideas || 0) === Number(b.total_ideas || 0) ? 'Equal records' : (Number(a.total_ideas || 0) > Number(b.total_ideas || 0) ? 'A +' : 'B +') + fmtNum(Math.abs(Number(a.total_ideas || 0) - Number(b.total_ideas || 0)))}`,
                },
                {
                    dim: 'Primary Business Name',
                    aVal: escHtml(pA.business_name || subA),
                    bVal: escHtml(pB.business_name || subB),
                    delta: 'Representative idea title',
                },
                {
                    dim: 'Scale / Business Type',
                    aVal: `<span class="badge bg-primary-subtle text-primary">${escHtml(pA.scale || 'N/A')}</span>`,
                    bVal: `<span class="badge bg-info-subtle text-info">${escHtml(pB.scale || 'N/A')}</span>`,
                    delta: diffText(pA.scale, pB.scale, 'Same Scale', 'Different Scale'),
                },
                {
                    dim: 'Investment Required (INR)',
                    aVal: `<strong class="text-success">${escHtml(pA.investment_required || 'N/A')}</strong>`,
                    bVal: `<strong class="text-success">${escHtml(pB.investment_required || 'N/A')}</strong>`,
                    delta: avgA && avgB
                        ? (diffAvg === 0 ? 'Equal midpoint' : `${diffAvg > 0 ? 'A +' : 'B +'}${formatCurrencyShort(Math.abs(diffAvg))}`)
                        : 'Textual range',
                },
                {
                    dim: 'Capital Breakdown / Original Currency',
                    aVal: `<span class="small">${escHtml(pA.capital_investment || pA.original_investment || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.capital_investment || pB.original_investment || 'N/A')}</span>`,
                    delta: 'Fixed vs Working / FX',
                },
                {
                    dim: 'AI Implementation',
                    aVal: `${pA.ai_implementation === 'Yes' ? '<span class="badge-ai">Yes</span>' : '<span class="badge bg-secondary-subtle text-secondary">No</span>'} (${Number(a.ai_pct || 0)}%)`,
                    bVal: `${pB.ai_implementation === 'Yes' ? '<span class="badge-ai">Yes</span>' : '<span class="badge bg-secondary-subtle text-secondary">No</span>'} (${Number(b.ai_pct || 0)}%)`,
                    delta: diffText(pA.ai_implementation, pB.ai_implementation, 'Same AI status', 'AI difference'),
                },
                {
                    dim: 'Robots Used',
                    aVal: `${pA.robots_used === 'Yes' ? '<span class="badge-robot">Yes</span>' : '<span class="badge bg-secondary-subtle text-secondary">No</span>'} (${Number(a.robot_pct || 0)}%)`,
                    bVal: `${pB.robots_used === 'Yes' ? '<span class="badge-robot">Yes</span>' : '<span class="badge bg-secondary-subtle text-secondary">No</span>'} (${Number(b.robot_pct || 0)}%)`,
                    delta: diffText(pA.robots_used, pB.robots_used, 'Same Robotics status', 'Robotics difference'),
                },
                {
                    dim: 'Location / Hubs & Corridors',
                    aVal: `<span class="small">${escHtml(pA.location || pA.suitable_indian_locations || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.location || pB.suitable_indian_locations || 'N/A')}</span>`,
                    delta: 'Primary geography',
                },
                {
                    dim: 'Area / Facility Footprint',
                    aVal: `<span class="small">${escHtml(pA.area || 'Refer business requirements')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.area || 'Refer business requirements')}</span>`,
                    delta: 'Space requirement',
                },
                {
                    dim: 'Source of Finance / Market Potential',
                    aVal: `<span class="small">${escHtml(pA.source_of_finance || pA.indian_market_potential || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.source_of_finance || pB.indian_market_potential || 'N/A')}</span>`,
                    delta: 'Capital & market outlook',
                },
                {
                    dim: 'Bank Loans / Competitors',
                    aVal: `<span class="small">${escHtml(pA.bank_loan_facilities || pA.indian_competitors || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.bank_loan_facilities || pB.indian_competitors || 'N/A')}</span>`,
                    delta: 'Credit & competitive landscape',
                },
                {
                    dim: 'Government Policies / Localization',
                    aVal: `<span class="small">${escHtml(pA.government_policies || pA.required_changes_for_india || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.government_policies || pB.required_changes_for_india || 'N/A')}</span>`,
                    delta: 'Regulatory framework',
                },
                {
                    dim: 'Subsidies / Adaptation Fit',
                    aVal: `<span class="small">${escHtml(pA.government_subsidies || pA.india_adaptation_possibility || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.government_subsidies || pB.india_adaptation_possibility || 'N/A')}</span>`,
                    delta: 'Incentives & feasibility',
                },
                {
                    dim: 'Machinery & Equipment',
                    aVal: `<span class="small">${escHtml(pA.machinery_and_equipment || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.machinery_and_equipment || 'N/A')}</span>`,
                    delta: 'Core equipment',
                },
                {
                    dim: 'Raw Material Requirements',
                    aVal: `<span class="small">${escHtml(pA.raw_material || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.raw_material || 'N/A')}</span>`,
                    delta: 'Input materials',
                },
                {
                    dim: 'Employment & Skills Required',
                    aVal: `<div class="small"><strong>Staff:</strong> ${escHtml(pA.employment || 'N/A')}<br><strong>Skills:</strong> ${escHtml(pA.skills_required || 'N/A')}</div>`,
                    bVal: `<div class="small"><strong>Staff:</strong> ${escHtml(pB.employment || 'N/A')}<br><strong>Skills:</strong> ${escHtml(pB.skills_required || 'N/A')}</div>`,
                    delta: 'Talent & workforce',
                },
                {
                    dim: 'Technology & Documents',
                    aVal: `<div class="small"><strong>Tech:</strong> ${escHtml(pA.technology_required || 'Refer machinery')}<br><strong>Docs:</strong> ${escHtml(pA.documents_required || 'N/A')}</div>`,
                    bVal: `<div class="small"><strong>Tech:</strong> ${escHtml(pB.technology_required || 'Refer machinery')}<br><strong>Docs:</strong> ${escHtml(pB.documents_required || 'N/A')}</div>`,
                    delta: 'Compliance & stack',
                },
                {
                    dim: 'Requirements / Business Overview',
                    aVal: `<span class="small">${escHtml(pA.requirements || pA.description || 'N/A')}</span>`,
                    bVal: `<span class="small">${escHtml(pB.requirements || pB.description || 'N/A')}</span>`,
                    delta: 'Operational scope',
                },
            ];

            if (tbody) {
                tbody.innerHTML = rows.map(r => `<tr>
                    <td><strong>${escHtml(r.dim)}</strong></td>
                    <td>${r.aVal}</td>
                    <td>${r.bVal}</td>
                    <td class="small text-muted fw-semibold">${escHtml(r.delta)}</td>
                </tr>`).join('');
            }

            renderSubcategoryIdeasList('cmp-sub-ideas-a', a.ideas || [], srcA);
            renderSubcategoryIdeasList('cmp-sub-ideas-b', b.ideas || [], srcB);

            if (window.Chart) {
                const { text, grid } = chartColors();
                const labelA = (a.subcategory || subA).slice(0, 22);
                const labelB = (b.subcategory || subB).slice(0, 22);
                const toLakhs = v => Number(((Number(v || 0)) / 100000).toFixed(2));

                destroyChart('cmpSubInv');
                const c1 = document.getElementById('chart-cmp-sub-inv')?.getContext('2d');
                if (c1) {
                    setChart('cmpSubInv', new Chart(c1, {
                        type: 'bar',
                        data: {
                            labels: ['Min Investment (₹L)', 'Avg Investment (₹L)', 'Max Investment (₹L)'],
                            datasets: [
                                {
                                    label: `A: ${labelA}`,
                                    data: [toLakhs(a.investment?.min_inr), toLakhs(a.investment?.avg_inr), toLakhs(a.investment?.max_inr)],
                                    backgroundColor: '#2563eb',
                                    borderRadius: 6,
                                },
                                {
                                    label: `B: ${labelB}`,
                                    data: [toLakhs(b.investment?.min_inr), toLakhs(b.investment?.avg_inr), toLakhs(b.investment?.max_inr)],
                                    backgroundColor: '#0d9488',
                                    borderRadius: 6,
                                },
                            ],
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            scales: { x: { ticks: { color: text }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid } } },
                            plugins: { legend: { labels: { color: text } } },
                        },
                    }));
                }

                destroyChart('cmpSubTech');
                const c2 = document.getElementById('chart-cmp-sub-tech')?.getContext('2d');
                if (c2) {
                    setChart('cmpSubTech', new Chart(c2, {
                        type: 'bar',
                        data: {
                            labels: ['AI Implementation (%)', 'Robotics Used (%)'],
                            datasets: [
                                { label: `A: ${labelA}`, data: [a.ai_pct || 0, a.robot_pct || 0], backgroundColor: '#2563eb', borderRadius: 6 },
                                { label: `B: ${labelB}`, data: [b.ai_pct || 0, b.robot_pct || 0], backgroundColor: '#0d9488', borderRadius: 6 },
                            ],
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            scales: { x: { ticks: { color: text }, grid: { display: false } }, y: { ticks: { color: text }, grid: { color: grid }, max: 100 } },
                            plugins: { legend: { labels: { color: text } } },
                        },
                    }));
                }
            }
        } catch (err) {
            console.error('[LiveMatrix] Subcategory compare error:', err);
            if (tbody) tbody.innerHTML = `<tr><td colspan="4" class="text-center text-danger py-4">Failed to compare subcategories: ${escHtml(err.message)}</td></tr>`;
        }
    }

    // =========================================================================
    // SECTION 4: EXCEL AUTOMATION, DATABASE & WEBSITE MANAGEMENT CONTROL
    // =========================================================================
    function setConnectionUiState(mode, detail) {
        const connEl = document.getElementById('ctrl-db-conn');
        const webEl = document.getElementById('ctrl-web-status');
        const syncStatusEl = document.getElementById('ctrl-sync-status');
        const badge = document.getElementById('live-sse-badge');

        if (mode === 'connecting') {
            if (connEl) {
                connEl.textContent = 'Connecting...';
                connEl.className = 'fs-5 fw-bold text-warning';
            }
            if (webEl) {
                webEl.textContent = 'Connecting...';
                webEl.className = 'fw-semibold text-warning';
            }
            if (syncStatusEl) {
                syncStatusEl.textContent = 'Connecting...';
                syncStatusEl.className = 'fs-6 fw-bold text-warning';
            }
            if (badge) {
                badge.innerHTML = '<i class="fa-solid fa-circle-dot me-1"></i>Connecting...';
                badge.className = 'badge bg-warning-subtle text-warning border border-warning-subtle px-2 py-2 rounded-pill small';
            }
            return;
        }

        if (mode === 'connected') {
            if (connEl) {
                connEl.textContent = 'Connected';
                connEl.className = 'fs-5 fw-bold text-success';
            }
            if (webEl) {
                webEl.textContent = 'Connected';
                webEl.className = 'fw-semibold text-success';
            }
            if (badge) {
                const suffix = detail ? ` (${detail})` : '';
                badge.innerHTML = `<i class="fa-solid fa-circle-dot me-1"></i>${state.sseConnected ? 'Connected • Live Sync' : 'Connected' + suffix}`;
                badge.className = 'badge bg-success-subtle text-success border border-success-subtle px-2 py-2 rounded-pill small';
            }
            return;
        }

        if (connEl) {
            connEl.textContent = 'Disconnected';
            connEl.className = 'fs-5 fw-bold text-danger';
        }
        if (webEl) {
            webEl.textContent = detail || 'Disconnected';
            webEl.className = 'fw-semibold ' + (detail && detail.includes('Backend Online') ? 'text-warning' : 'text-danger');
        }
        if (syncStatusEl) {
            syncStatusEl.textContent = 'Disconnected';
            syncStatusEl.className = 'fs-6 fw-bold text-danger';
        }
        if (badge) {
            badge.innerHTML = '<i class="fa-solid fa-triangle-exclamation me-1"></i>Disconnected';
            badge.className = 'badge bg-danger-subtle text-danger border border-danger-subtle px-2 py-2 rounded-pill small';
        }
    }

    function scheduleAutoReconnect() {
        if (state.reconnectTimer) return;
        state.reconnectTimer = setTimeout(() => {
            state.reconnectTimer = null;
            if (!document.hidden && state.dbConnected !== true) {
                refreshAutomationControl(true, { initConnect: true });
            }
        }, 10000);
    }

    async function reloadAllDataAfterReconnect() {
        const active = document.querySelector('.page-view:not([style*="display: none"])');
        const tasks = [
            refreshIndiaDashboard(),
            refreshIndiaExplorer(state.indiaPage || 1),
            refreshOutDashboard(),
            refreshOutExplorer(state.outPage || 1),
        ];
        if (typeof window.reloadGDPFromMySQL === 'function') {
            tasks.push(window.reloadGDPFromMySQL());
        }
        if (typeof window.reloadImportExportModule === 'function') {
            tasks.push(window.reloadImportExportModule({ refresh: true }));
        }
        if (active && active.id && active.id !== 'page1' && active.id !== 'page2' && active.id !== 'page_out_overview' && active.id !== 'page_out_explorer' && active.id !== 'page_automation') {
            tasks.push(Promise.resolve().then(() => onPageShow(active.id)));
        }
        await Promise.allSettled(tasks);
    }

    function applyDbStatusToControl(dbStat, histRes, rttMs) {
        const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
        const isConnected = Boolean(dbStat && dbStat.connected);
        const latencyMs = Number(dbStat?.response_time_ms ?? rttMs ?? 0);

        if (isConnected) {
            setConnectionUiState('connected', Number.isFinite(latencyMs) ? `${latencyMs.toFixed(0)}ms` : '');
        } else {
            setConnectionUiState('disconnected', 'Backend Online (MySQL Disconnected)');
        }
        setText('ctrl-db-name', dbStat?.database_name || 'business_matrix');

        const latEl = document.getElementById('ctrl-db-latency');
        if (latEl) {
            latEl.textContent = Number.isFinite(latencyMs) && latencyMs >= 0 ? `${latencyMs.toFixed(1)} ms` : '--';
            latEl.className = 'fw-semibold ' + (isConnected ? 'text-success' : 'text-danger');
        }

        setText('ctrl-last-sync', dbStat?.last_successful_sync || dbStat?.last_sync_time || 'No syncs recorded');
        setText('ctrl-ind-count', fmtNum(dbStat?.indian_count || 0));
        setText('ctrl-intl-count', fmtNum(dbStat?.international_count || 0));

        const schemaInd = document.getElementById('schema-badge-ind');
        if (schemaInd && isConnected) {
            schemaInd.innerHTML = `<i class="fa-solid fa-table text-success me-2"></i>business_ideas: ${fmtNum(dbStat?.indian_count || 0)}`;
        }
        const schemaIntl = document.getElementById('schema-badge-intl');
        if (schemaIntl && isConnected) {
            schemaIntl.innerHTML = `<i class="fa-solid fa-globe text-info me-2"></i>international_business_ideas: ${fmtNum(dbStat?.international_count || 0)}`;
        }

        const indSyncEl = document.getElementById('ctrl-ind-sync');
        if (indSyncEl) {
            const indStatus = dbStat?.indian_dashboard_sync_status || (isConnected ? 'SYNCED' : 'DISCONNECTED');
            indSyncEl.textContent = indStatus;
            indSyncEl.className = 'badge ' + (isConnected ? 'bg-success-subtle text-success' : 'bg-danger-subtle text-danger');
        }
        setText('ctrl-ind-updated', dbStat?.last_indian_sync_time || dbStat?.indian_last_updated || 'N/A');

        const intlSyncEl = document.getElementById('ctrl-intl-sync');
        if (intlSyncEl) {
            const intlStatus = dbStat?.international_dashboard_sync_status || (isConnected ? 'SYNCED' : 'DISCONNECTED');
            intlSyncEl.textContent = intlStatus;
            intlSyncEl.className = 'badge ' + (isConnected ? 'bg-success-subtle text-success' : 'bg-danger-subtle text-danger');
        }
        setText('ctrl-intl-updated', dbStat?.last_international_sync_time || dbStat?.international_last_updated || 'N/A');

        const syncStatusEl = document.getElementById('ctrl-sync-status');
        if (syncStatusEl) {
            syncStatusEl.textContent = dbStat?.database_sync_status || (isConnected ? 'Synchronized' : 'Disconnected');
            syncStatusEl.className = 'fs-6 fw-bold ' + (isConnected ? 'text-success' : 'text-danger');
        }
        setText('ctrl-excel-status', dbStat?.excel_upload_status || 'Idle');

        const summaryEl = document.getElementById('ctrl-sync-summary');
        if (summaryEl) {
            if (isConnected) {
                summaryEl.textContent = `${fmtNum((dbStat.indian_count || 0) + (dbStat.international_count || 0))} Total Managed Records`;
                summaryEl.className = 'kpi-sub text-muted';
            } else {
                summaryEl.textContent = dbStat?.message || 'MySQL connection unavailable.';
                summaryEl.className = 'kpi-sub text-danger fw-semibold';
            }
        }

        const histBody = document.getElementById('ctrl-upload-history-body');
        if (histBody) {
            const uploads = (histRes && histRes.uploads) || [];
            histBody.innerHTML = uploads.length
                ? uploads.map(u => `<tr>
                    <td><span class="badge ${u.section === 'indian' ? 'bg-primary-subtle text-primary' : 'bg-success-subtle text-success'}">${escHtml(u.section)}</span></td>
                    <td class="fw-semibold">${escHtml(u.filename)}</td>
                    <td>${fmtNum(u.total_rows)}</td>
                    <td class="text-success fw-semibold">${fmtNum(u.inserted_count)}</td>
                    <td class="text-warning">${fmtNum(u.duplicate_count)}</td>
                    <td class="text-danger">${fmtNum(u.failed_count)}</td>
                    <td><span class="badge bg-secondary-subtle text-dark">${escHtml(u.status)}</span></td>
                    <td class="small">${escHtml(u.created_at || '')}</td>
                </tr>`).join('')
                : '<tr><td colspan="8" class="text-center text-muted py-3">No Excel/CSV uploads recorded yet.</td></tr>';
        }

        const errBody = document.getElementById('ctrl-error-logs-body');
        if (errBody) {
            const errs = (dbStat && dbStat.recent_error_logs) || [];
            errBody.innerHTML = errs.length
                ? errs.map(e => `<tr>
                    <td class="fw-semibold">${escHtml(e.category || e.batch_id || 'System')}</td>
                    <td class="small">${escHtml(e.error_message || e.subcategory || '')}</td>
                    <td><span class="badge bg-danger-subtle text-danger">${escHtml(e.status || 'ERROR')}</span></td>
                    <td class="small">${escHtml(e.created_at || '')}</td>
                </tr>`).join('')
                : '<tr><td colspan="4" class="text-center text-muted py-3">No database error logs recorded.</td></tr>';
        }

        if (!isConnected && dbStat?.message) {
            showConnectionBanner(dbStat.message);
        }
    }

    function syncAutomationCountryVisibility() {
        const selected = document.querySelector('input[name="auto-target-section"]:checked')?.value || 'india';
        const countryWrap = document.getElementById('auto-country-wrap');
        if (countryWrap) {
            countryWrap.style.display = selected === 'international' ? 'block' : 'none';
        }
    }

    function applyAutomationScopeLocks(scope) {
        const user = window.AuthPortal && typeof window.AuthPortal.getUser === 'function' ? window.AuthPortal.getUser() : null;
        const sc = String(scope || (user?.role === 'admin' ? user.assigned_scope : 'all') || 'all').toLowerCase();
        const optInd = document.getElementById('auto-opt-india');
        const optGlb = document.getElementById('auto-opt-global');
        if (optInd && optGlb) {
            if (sc === 'indian') {
                optInd.disabled = false;
                optGlb.disabled = true;
                optInd.checked = true;
            } else if (sc === 'international') {
                optInd.disabled = true;
                optGlb.disabled = false;
                optGlb.checked = true;
            } else {
                optInd.disabled = false;
                optGlb.disabled = false;
            }
        }
        syncAutomationCountryVisibility();
    }

    function applyExcelAutomationStatus(st) {
        if (!st || !st.ok) return;
        const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
        setText('ctrl-excel-status', st.mode === 'direct_db' ? 'Direct DB + AI' : (st.mode || 'Ready'));

        if (st.assigned_scope) {
            applyAutomationScopeLocks(st.assigned_scope);
        }

        const monBadge = document.getElementById('excel-watchdog-badge');
        if (monBadge) {
            monBadge.textContent = 'Mode: Direct DB Sync';
            monBadge.className = 'badge bg-success-subtle text-success';
        }

        const batch = st.batch || {};
        const batchState = batch.state || 'IDLE';
        const batchBadge = document.getElementById('excel-batch-badge');
        if (batchBadge) {
            batchBadge.textContent = `Engine: ${batchState}`;
            batchBadge.className = 'badge ' + (batchState === 'RUNNING' ? 'bg-primary-subtle text-primary' : (batchState === 'COMPLETED' ? 'bg-success-subtle text-success' : (batchState === 'FAILED' ? 'bg-danger-subtle text-danger' : 'bg-info-subtle text-info')));
        }

        const progWrap = document.getElementById('excel-batch-progress-wrap');
        const progBar = document.getElementById('excel-batch-progress-bar');
        const totalQ = Number(batch.total_queued || 0);
        const proc = Number(batch.processed_count || 0);
        if (progWrap && progBar) {
            if (batchState === 'RUNNING' || batchState === 'PAUSED') {
                progWrap.style.display = 'block';
                const pct = totalQ > 0 ? Math.min(100, Math.round((proc / totalQ) * 100)) : 20;
                progBar.style.width = `${pct}%`;
            } else {
                progWrap.style.display = 'none';
            }
        }

        const msgEl = document.getElementById('excel-batch-status-msg');
        if (msgEl) {
            const latestMsg = (batch.recent_messages && batch.recent_messages[0]) || '';
            if (batchState === 'RUNNING') {
                msgEl.className = 'small text-primary fw-semibold mb-3';
                msgEl.textContent = `Running: ${batch.current_item_label || 'Researching...'} (${proc}/${totalQ})${latestMsg ? ' — ' + latestMsg : ''}`;
            } else if (batch.last_error) {
                msgEl.className = 'small text-danger fw-semibold mb-3';
                msgEl.textContent = `Error: ${batch.last_error}`;
            } else if (latestMsg) {
                msgEl.className = 'small text-success mb-3';
                msgEl.textContent = latestMsg;
            }
        }

        if (st.summary) {
            setText('excel-auto-total-rows', fmtNum(st.summary.total_rows || 0));
            setText('excel-auto-pending-rows', fmtNum(st.summary.pending_count || 0));
            setText('excel-auto-completed-rows', fmtNum(st.summary.completed_count || 0));
        }

        if (batchState === 'RUNNING') {
            if (!state.excelPollTimer) {
                state.excelPollTimer = setInterval(() => {
                    const autoPage = document.getElementById('page_automation');
                    if (!autoPage || autoPage.style.display === 'none') {
                        clearInterval(state.excelPollTimer);
                        state.excelPollTimer = null;
                        return;
                    }
                    refreshAutomationControl(true);
                }, 2000);
            }
        } else if (state.excelPollTimer) {
            clearInterval(state.excelPollTimer);
            state.excelPollTimer = null;
        }
    }

    async function loadExcelAutomationRows(offset = state.excelOffset) {
        const tbody = document.getElementById('excel-automation-tbody');
        if (!tbody) return;
        state.excelOffset = Math.max(0, Number(offset || 0));
        const q = (document.getElementById('excel-rows-search')?.value || '').trim();
        const sectionFilter = document.getElementById('auto-rows-section-filter')?.value || 'All';
        const statusFilter = document.getElementById('excel-rows-status-filter')?.value || 'All';
        const params = new URLSearchParams({
            search: q,
            section: sectionFilter,
            status: statusFilter,
            limit: String(state.excelLimit),
            offset: String(state.excelOffset),
        });
        try {
            const res = await apiJson(`/api/automation/rows?${params.toString()}`, 20000);
            state.excelTotal = Number(res.total || 0);
            const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
            const summ = res.summary || {};
            setText('excel-auto-total-rows', fmtNum(summ.total_rows || 0));
            setText('excel-auto-pending-rows', fmtNum(summ.pending_count || 0));
            setText('excel-auto-completed-rows', fmtNum(summ.completed_count || 0));

            const rows = res.rows || [];
            const startIdx = state.excelTotal === 0 ? 0 : state.excelOffset + 1;
            const endIdx = Math.min(state.excelTotal, state.excelOffset + rows.length);
            setText('excel-rows-page-info', `Showing ${fmtNum(startIdx)}-${fmtNum(endIdx)} of ${fmtNum(state.excelTotal)} jobs`);
            const prevBtn = document.getElementById('btn-excel-rows-prev');
            const nextBtn = document.getElementById('btn-excel-rows-next');
            if (prevBtn) prevBtn.disabled = state.excelOffset <= 0;
            if (nextBtn) nextBtn.disabled = state.excelOffset + state.excelLimit >= state.excelTotal;

            if (!rows.length) {
                tbody.innerHTML = '<tr><td colspan="5" class="text-center text-muted py-4">Add a Category and Subcategory above and choose India Ideas or Global Ideas to start automatic research.</td></tr>';
                return;
            }
            tbody.innerHTML = rows.map(r => {
                const stLower = String(r.status || '').toLowerCase();
                const badgeCls = stLower === 'completed'
                    ? 'bg-success-subtle text-success'
                    : (stLower === 'running'
                        ? 'bg-primary-subtle text-primary'
                        : (stLower === 'failed'
                            ? 'bg-danger-subtle text-danger'
                            : 'bg-warning-subtle text-warning'));
                const secVal = r.section === 'international' ? 'international' : 'india';
                return `
                <tr data-row-number="${Number(r.job_id || r.row_number)}" data-orig-sec="${escHtml(secVal)}" data-orig-cat="${escHtml(r.category)}" data-orig-sub="${escHtml(r.subcategory)}">
                    <td>
                        <select class="form-select form-select-sm excel-cell-sec">
                            <option value="india" ${secVal === 'india' ? 'selected' : ''}>India Ideas</option>
                            <option value="international" ${secVal === 'international' ? 'selected' : ''}>Global Ideas</option>
                        </select>
                    </td>
                    <td><input type="text" class="form-control form-control-sm excel-cell-cat" value="${escHtml(r.category)}"></td>
                    <td><input type="text" class="form-control form-control-sm excel-cell-sub" value="${escHtml(r.subcategory)}"></td>
                    <td>
                        <span class="badge ${badgeCls}">${escHtml(r.status)}</span>
                        <div class="text-muted text-truncate" style="max-width: 210px;" title="${escHtml(r.message || '')}">${escHtml(r.business_name || r.message || '')}</div>
                    </td>
                    <td>
                        <button type="button" class="btn btn-sm btn-outline-primary py-0 px-2" onclick="window.LiveMatrix.syncSingleExcelRow(this)"><i class="fa-solid fa-magnifying-glass-arrow-right me-1"></i>Research</button>
                    </td>
                </tr>
            `;
            }).join('');
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="5" class="text-center text-danger py-3">${escHtml(err.message)}</td></tr>`;
        }
    }

    async function postExcelSyncRows(rows, msgEl) {
        if (!rows.length) return;
        try {
            const resp = await fetch(API_BASE + '/api/automation/research', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ rows, auto_search: true }),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
            if (msgEl) {
                msgEl.className = 'small text-success';
                msgEl.textContent = `Queued ${data.tasks_count || rows.length} direct AI & web research job(s). Database & web page will update automatically!`;
            }
            await Promise.all([refreshAutomationControl(true), loadExcelAutomationRows(0)]);
        } catch (err) {
            if (msgEl) {
                msgEl.className = 'small text-danger';
                msgEl.textContent = err.message;
            } else {
                alert(err.message);
            }
        }
    }

    async function syncSingleExcelRow(btnEl) {
        const tr = btnEl?.closest('tr');
        if (!tr) return;
        const section = tr.querySelector('.excel-cell-sec')?.value || 'india';
        const category = tr.querySelector('.excel-cell-cat')?.value?.trim() || '';
        const subcategory = tr.querySelector('.excel-cell-sub')?.value?.trim() || '';
        const job_id = Number(tr.dataset.rowNumber || 0) || null;
        const msgEl = document.getElementById('excel-table-sync-msg');
        await postExcelSyncRows([{ job_id, section, category, subcategory }], msgEl);
    }

    async function syncModifiedExcelTableRows() {
        const tbody = document.getElementById('excel-automation-tbody');
        const msgEl = document.getElementById('excel-table-sync-msg');
        if (!tbody) return;
        const rows = [];
        tbody.querySelectorAll('tr[data-row-number]').forEach(tr => {
            const section = tr.querySelector('.excel-cell-sec')?.value || 'india';
            const category = tr.querySelector('.excel-cell-cat')?.value?.trim() || '';
            const subcategory = tr.querySelector('.excel-cell-sub')?.value?.trim() || '';
            if (
                section !== (tr.dataset.origSec || 'india') ||
                category !== (tr.dataset.origCat || '') ||
                subcategory !== (tr.dataset.origSub || '')
            ) {
                rows.push({
                    job_id: Number(tr.dataset.rowNumber || 0) || null,
                    section,
                    category,
                    subcategory,
                });
            }
        });
        if (!rows.length) {
            if (msgEl) {
                msgEl.className = 'small text-warning';
                msgEl.textContent = 'No modified rows detected. Edit Section, Category, or Subcategory first or add a new item above.';
            }
            return;
        }
        await postExcelSyncRows(rows, msgEl);
    }

    async function runExcelAutomationBatch() {
        const msgEl = document.getElementById('excel-table-sync-msg');
        try {
            const resp = await fetch(API_BASE + '/api/automation/run', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ enable_web_search: true }),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || 'No pending jobs or batch already running.');
            if (msgEl) {
                msgEl.className = 'small text-success';
                msgEl.textContent = data.started ? 'Direct AI research automation started!' : 'No pending jobs to run.';
            }
            refreshAutomationControl(true);
        } catch (err) {
            if (msgEl) {
                msgEl.className = 'small text-danger';
                msgEl.textContent = err.message;
            }
        }
    }

    async function excelBatchAction(action) {
        try {
            await fetch(API_BASE + `/api/automation/batch/${encodeURIComponent(action)}`, { method: 'POST', credentials: 'include' });
            refreshAutomationControl(true);
        } catch (_e) {}
    }

    async function excelWatchdogAction() {
        await refreshAutomationControl(true);
    }

    async function refreshAutomationControl(force = false, opts = {}) {
        if (state.automationPromise) return state.automationPromise;
        const now = Date.now();
        if (!force && state.lastDbStatus && (now - state.lastDbStatusAt) < 5000) {
            applyDbStatusToControl(state.lastDbStatus, state.lastHistoryRes, state.lastDbStatus.response_time_ms);
            return state.lastDbStatus;
        }

        const showConnecting = Boolean(opts.initConnect) || state.dbConnected !== true;
        if (showConnecting) {
            setConnectionUiState('connecting');
        }

        state.automationPromise = (async () => {
            const t0 = typeof performance !== 'undefined' ? performance.now() : Date.now();
            const statusEndpoint = (opts.initConnect || state.wasDisconnected || state.dbConnected !== true)
                ? '/api/database/connect'
                : '/api/database/status';
            try {
                const canViewAuto = Boolean(
                    window.AuthPortal && typeof window.AuthPortal.hasPermission === 'function' && window.AuthPortal.hasPermission('analytics:view_authorized')
                );
                const [dbStat, excelStat] = await Promise.all([
                    apiJson(statusEndpoint, 15000),
                    canViewAuto
                        ? apiJson('/api/automation/status', 15000).catch(() => null)
                        : Promise.resolve(null),
                ]);
                const rttMs = (typeof performance !== 'undefined' ? performance.now() : Date.now()) - t0;
                state.lastDbStatus = dbStat;
                state.lastDbStatusAt = Date.now();
                applyDbStatusToControl(dbStat, null, rttMs);
                if (excelStat) applyExcelAutomationStatus(excelStat);
                const autoPage = document.getElementById('page_automation');
                if (canViewAuto && autoPage && autoPage.style.display !== 'none') {
                    loadExcelAutomationRows(state.excelOffset);
                }

                if (dbStat && dbStat.connected) {
                    const reconnected = state.wasDisconnected === true || state.dbConnected === false;
                    state.dbConnected = true;
                    state.wasDisconnected = false;
                    if (state.reconnectTimer) {
                        clearTimeout(state.reconnectTimer);
                        state.reconnectTimer = null;
                    }
                    showConnectionBanner(null);
                    if (reconnected) {
                        await reloadAllDataAfterReconnect();
                    }
                } else {
                    state.dbConnected = false;
                    state.wasDisconnected = true;
                    scheduleAutoReconnect();
                }
                return dbStat;
            } catch (err) {
                console.error('[LiveMatrix] Automation control error:', err);
                const errDetail = err && err.message ? err.message : 'Backend API unreachable at http://127.0.0.1:8000';
                const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };

                state.dbConnected = false;
                state.wasDisconnected = true;
                setConnectionUiState('disconnected', 'Disconnected');
                setText('ctrl-db-name', 'business_matrix');
                const latEl = document.getElementById('ctrl-db-latency');
                if (latEl) {
                    latEl.textContent = 'Timeout / Unreachable';
                    latEl.className = 'fw-semibold text-danger';
                }
                setText('ctrl-last-sync', 'Unavailable');
                const indSyncEl = document.getElementById('ctrl-ind-sync');
                if (indSyncEl) {
                    indSyncEl.textContent = 'DISCONNECTED';
                    indSyncEl.className = 'badge bg-danger-subtle text-danger';
                }
                const intlSyncEl = document.getElementById('ctrl-intl-sync');
                if (intlSyncEl) {
                    intlSyncEl.textContent = 'DISCONNECTED';
                    intlSyncEl.className = 'badge bg-danger-subtle text-danger';
                }
                setText('ctrl-excel-status', 'Unavailable');
                const summaryEl = document.getElementById('ctrl-sync-summary');
                if (summaryEl) {
                    summaryEl.textContent = `Connection Error: ${errDetail}`;
                    summaryEl.className = 'kpi-sub text-danger fw-semibold';
                }

                const histBody = document.getElementById('ctrl-upload-history-body');
                if (histBody) {
                    histBody.innerHTML = `<tr><td colspan="8" class="text-center text-danger py-3">Unable to load upload history: ${escHtml(errDetail)}</td></tr>`;
                }
                const errBody = document.getElementById('ctrl-error-logs-body');
                if (errBody) {
                    errBody.innerHTML = `<tr><td class="fw-semibold">Backend / MySQL</td><td class="small text-danger">${escHtml(errDetail)}</td><td><span class="badge bg-danger-subtle text-danger">DISCONNECTED</span></td><td class="small">${escHtml(new Date().toLocaleTimeString())}</td></tr>`;
                }
                showConnectionBanner(`Backend API or MySQL server could not be reached (${errDetail}). Retrying automatically...`);
                scheduleAutoReconnect();
                return null;
            } finally {
                state.automationPromise = null;
            }
        })();
        return state.automationPromise;
    }

    async function handleExcelAction(section, mode) {
        const isIndia = section === 'india';
        const inputId = isIndia ? 'upload-india-file' : 'upload-intl-file';
        const progWrap = document.getElementById(isIndia ? 'india-upload-progress-wrap' : 'intl-upload-progress-wrap');
        const progBar = document.getElementById(isIndia ? 'india-upload-progress-bar' : 'intl-upload-progress-bar');
        const resultEl = document.getElementById(isIndia ? 'india-upload-result' : 'intl-upload-result');
        const fileInput = document.getElementById(inputId);

        if (!fileInput || !fileInput.files || !fileInput.files.length) {
            if (resultEl) resultEl.innerHTML = '<div class="alert alert-warning py-2 mb-0">Please select an .xlsx or .csv file first.</div>';
            return;
        }

        const file = fileInput.files[0];
        const formData = new FormData();
        formData.append('file', file);

        const endpoint = isIndia
            ? (mode === 'validate' ? '/api/india/validate' : '/api/india/upload')
            : (mode === 'validate' ? '/api/international/validate' : '/api/international/upload');

        if (progWrap) progWrap.style.display = 'block';
        if (progBar) progBar.style.width = '45%';
        if (resultEl) resultEl.innerHTML = `<div class="text-muted py-2">Processing <strong>${escHtml(file.name)}</strong>...</div>`;

        try {
            const resp = await fetch(API_BASE + endpoint, { method: 'POST', body: formData, credentials: 'include' });
            const data = await resp.json();
            if (progBar) progBar.style.width = '100%';
            if (!resp.ok || !data.ok) {
                throw new Error(data.error || `HTTP ${resp.status}`);
            }

            if (isIndia && mode === 'upload' && data.batch_id) {
                const batchLink = document.getElementById('india-batch-export-link');
                if (batchLink) {
                    batchLink.href = API_BASE + `/api/india/export?batch_id=${encodeURIComponent(data.batch_id)}`;
                    batchLink.style.display = 'inline-block';
                }
            }

            const countVal = mode === 'validate' ? (data.valid_count || 0) : (data.inserted_count || 0);
            const countLabel = mode === 'validate' ? 'Valid Rows Ready' : 'Inserted into MySQL';
            const sampleRows = mode === 'validate' ? (data.valid_sample || []) : (data.succeeded_records || []);
            const failedRows = data.failed_records || [];

            let html = `<div class="alert ${mode === 'validate' ? 'alert-info' : 'alert-success'} py-2 mb-2">
                <strong>${mode === 'validate' ? 'Validation Complete' : 'Upload & MySQL Sync Complete'}:</strong>
                Total: <strong>${fmtNum(data.total_rows)}</strong> |
                ${countLabel}: <strong>${fmtNum(countVal)}</strong> |
                Duplicates Skipped: <strong>${fmtNum(data.duplicate_count || 0)}</strong> |
                Failed: <strong>${fmtNum(data.failed_count || 0)}</strong>
            </div>`;

            if (sampleRows.length) {
                html += `<div class="fw-semibold text-success mb-1">Successful / Valid Sample (${sampleRows.length} shown):</div>
                <div class="table-responsive mb-2" style="max-height: 160px;">
                    <table class="table table-sm table-bordered small mb-0">
                        <thead><tr><th>Row</th><th>Business Name</th><th>Category</th><th>Subcategory</th></tr></thead>
                        <tbody>${sampleRows.slice(0, 20).map(r => `<tr><td>${escHtml(r.row)}</td><td>${escHtml(r.business_name)}</td><td>${escHtml(r.category)}</td><td>${escHtml(r.subcategory)}</td></tr>`).join('')}</tbody>
                    </table>
                </div>`;
            }

            if (failedRows.length) {
                html += `<div class="fw-semibold text-danger mb-1">Failed Records (${failedRows.length}):</div>
                <div class="table-responsive" style="max-height: 160px;">
                    <table class="table table-sm table-bordered small mb-0">
                        <thead><tr><th>Row</th><th>Business / Category</th><th>Failure Reason</th></tr></thead>
                        <tbody>${failedRows.slice(0, 50).map(f => `<tr><td>${escHtml(f.row)}</td><td>${escHtml(f.business_name || f.category || 'N/A')}</td><td class="text-danger">${escHtml(f.reason)}</td></tr>`).join('')}</tbody>
                    </table>
                </div>`;
            }

            if (resultEl) resultEl.innerHTML = html;

            if (mode === 'upload') {
                await Promise.all([
                    refreshAutomationControl(),
                    isIndia ? refreshIndiaDashboard() : refreshOutDashboard(),
                ]);
            }
        } catch (err) {
            if (progBar) progBar.style.width = '100%';
            if (resultEl) resultEl.innerHTML = `<div class="alert alert-danger py-2 mb-0"><strong>Error:</strong> ${escHtml(err.message)}</div>`;
        } finally {
            setTimeout(() => { if (progWrap) progWrap.style.display = 'none'; }, 1200);
        }
    }

    async function createDbBackup() {
        try {
            const resp = await fetch(API_BASE + '/api/database/backup', { method: 'POST', credentials: 'include' });
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || 'Backup failed');
            alert(`MySQL backup created: ${data.filename}`);
            refreshAutomationControl();
        } catch (err) {
            alert(`Backup failed: ${err.message}`);
        }
    }

    // =========================================================================
    // SUBCATEGORY SECTION CONTROLLERS (INDIA & OUTSIDE INDIA)
    // =========================================================================
    function createSubcategorySectionController(cfg) {
        const s = {
            subPage: 1,
            subPageSize: 30,
            subTotal: 0,
            ideaPage: 1,
            ideaPageSize: 25,
            ideaTotal: 0,
            selectedCategory: '',
            selectedSubcategory: '',
            initialized: false,
        };

        const el = id => document.getElementById(id);

        async function loadSubcategories(page = 1) {
            s.subPage = Math.max(1, page);
            const cat = (el(cfg.catSelectId)?.value || 'All').trim();
            const q = (el(cfg.subSearchId)?.value || '').trim();
            const listEl = el(cfg.subListId);
            const cntEl = el(cfg.subCountId);
            const pageInfoEl = el(cfg.subPageInfoId);
            const prevBtn = el(cfg.subPrevBtnId);
            const nextBtn = el(cfg.subNextBtnId);

            if (listEl) {
                listEl.innerHTML = '<div class="text-center text-muted small py-3"><span class="spinner-border spinner-border-sm me-1"></span>Loading subcategories...</div>';
            }

            const params = new URLSearchParams();
            if (cat !== 'All') params.set('category', cat);
            if (q) params.set('search', q);
            params.set('limit', String(s.subPageSize));
            params.set('offset', String((s.subPage - 1) * s.subPageSize));
            const sep = cfg.subEndpoint.includes('?') ? '&' : '?';

            try {
                const res = await apiJson(`${cfg.subEndpoint}${sep}${params.toString()}`, 20000);
                const rows = res.subcategories || [];
                s.subTotal = Number(res.total || rows.length);
                s.initialized = true;

                const totalPages = Math.max(1, Math.ceil(s.subTotal / s.subPageSize));
                const limInfo = getUserSubscriptionLimits();
                const quotaNote = (limInfo.isStandardUser && limInfo.maxIdeas > 0)
                    ? ` (Plan Limit: ${fmtNum(limInfo.maxIdeas)} Ideas)`
                    : '';
                if (cntEl) cntEl.textContent = `${fmtNum(s.subTotal)} subcategories found${cat !== 'All' ? ` under ${cat}` : ''}${quotaNote}`;
                if (pageInfoEl) pageInfoEl.textContent = `Page ${s.subPage} / ${fmtNum(totalPages)}`;
                if (prevBtn) prevBtn.disabled = s.subPage <= 1;
                if (nextBtn) nextBtn.disabled = s.subPage >= totalPages;

                if (!listEl) return;
                if (!rows.length) {
                    listEl.innerHTML = '<div class="text-muted small text-center py-4">No subcategories matched your search.</div>';
                    return;
                }

                let lastCat = null;
                const htmlParts = [];
                rows.forEach(r => {
                    const cName = String(r.category || '').trim() || 'Uncategorized';
                    const subName = String(r.subcategory || '').trim();
                    const cnt = Number(r[cfg.subCountField] || 0);
                    if (cat === 'All' && cName !== lastCat) {
                        htmlParts.push(`<div class="px-2 py-1 small fw-bold text-primary bg-light border-bottom">${escHtml(cName)}</div>`);
                        lastCat = cName;
                    }
                    const isActive = s.selectedSubcategory === subName && (!s.selectedCategory || s.selectedCategory === cName);
                    htmlParts.push(
                        `<button type="button" class="list-group-item list-group-item-action d-flex justify-content-between align-items-center py-2 px-2 ${isActive ? 'active' : ''}" data-cat="${escHtml(cName)}" data-sub="${escHtml(subName)}">
                            <div class="text-truncate me-2" style="min-width:0;">
                                <div class="fw-semibold small text-truncate">${escHtml(subName)}</div>
                                <div class="text-truncate" style="font-size:0.7rem; opacity:0.8;">${escHtml(cName)}</div>
                            </div>
                            <span class="badge ${isActive ? 'bg-light text-primary' : 'bg-primary-subtle text-primary'} rounded-pill">${fmtNum(cnt)}</span>
                        </button>`
                    );
                });
                listEl.innerHTML = htmlParts.join('');
                listEl.querySelectorAll('button[data-sub]').forEach(btn => {
                    btn.addEventListener('click', () => {
                        selectSubcategory(btn.dataset.cat, btn.dataset.sub);
                    });
                });
            } catch (err) {
                if (listEl) listEl.innerHTML = `<div class="text-danger small py-3 text-center">Failed to load subcategories: ${escHtml(err.message)}</div>`;
            }
        }

        function updateHeading() {
            const bcEl = el(cfg.breadcrumbId);
            const hdEl = el(cfg.headingId);
            const badgeEl = el(cfg.totalBadgeId);
            if (bcEl) bcEl.textContent = s.selectedCategory ? `Category: ${s.selectedCategory}` : 'Category: All Categories';
            if (hdEl) hdEl.textContent = s.selectedSubcategory || 'Select a Subcategory';
            if (badgeEl) badgeEl.textContent = `${fmtNum(s.ideaTotal)} Business Ideas`;
        }

        async function loadIdeas(page = 1) {
            if (!s.selectedSubcategory) {
                updateHeading();
                return;
            }
            s.ideaPage = Math.max(1, page);
            const tbody = el(cfg.tableBodyId);
            const cntEl = el(cfg.tableCountId);
            const pageEl = el(cfg.pageStatusId);
            const prevBtn = el(cfg.prevBtnId);
            const nextBtn = el(cfg.nextBtnId);

            if (tbody) {
                tbody.innerHTML = '<tr><td colspan="8" class="text-center text-muted py-4"><span class="spinner-border spinner-border-sm text-primary me-2"></span>Loading matching records from MySQL...</td></tr>';
            }

            const params = new URLSearchParams();
            if (s.selectedCategory && s.selectedCategory !== 'All') params.set('category', s.selectedCategory);
            params.set('subcategory', s.selectedSubcategory);

            const q = (el(cfg.ideaSearchId)?.value || '').trim();
            const scale = (el(cfg.scaleId)?.value || 'All').trim();
            const loc = (el(cfg.locationId)?.value || '').trim();
            const ai = (el(cfg.aiId)?.value || 'All').trim();
            const robots = (el(cfg.robotsId)?.value || 'All').trim();

            if (q) params.set('search', q);
            if (scale !== 'All') params.set('scale', scale);
            if (loc) params.set('location', loc);
            if (ai !== 'All') params.set('ai', ai);
            if (robots !== 'All') params.set('robots', robots);
            params.set('limit', String(s.ideaPageSize));
            params.set('offset', String((s.ideaPage - 1) * s.ideaPageSize));

            try {
                const res = await apiJson(`${cfg.ideasEndpoint}?${params.toString()}`);
                const items = res.items || [];
                s.ideaTotal = Number(res.total || 0);
                updateHeading();

                const startIdx = s.ideaTotal === 0 ? 0 : (s.ideaPage - 1) * s.ideaPageSize + 1;
                const endIdx = Math.min(s.ideaTotal, s.ideaPage * s.ideaPageSize);
                const totalPages = Math.max(1, Math.ceil(s.ideaTotal / s.ideaPageSize));

                if (cntEl) cntEl.textContent = `Showing ${fmtNum(startIdx)}-${fmtNum(endIdx)} of ${fmtNum(s.ideaTotal)} MySQL records in "${s.selectedSubcategory}"`;
                if (pageEl) pageEl.textContent = `Page ${s.ideaPage} of ${fmtNum(totalPages)} (${fmtNum(s.ideaTotal)} rows)`;
                if (prevBtn) prevBtn.disabled = s.ideaPage <= 1;
                if (nextBtn) nextBtn.disabled = s.ideaPage >= totalPages;

                if (!tbody) return;
                if (!items.length) {
                    tbody.innerHTML = '<tr><td colspan="8" class="text-center text-muted py-4">No business ideas matched your filters inside this subcategory.</td></tr>';
                    return;
                }
                tbody.innerHTML = items.map(it => cfg.renderRow(it)).join('');
            } catch (err) {
                if (tbody) tbody.innerHTML = `<tr><td colspan="8" class="text-center text-danger py-4">Error querying MySQL: ${escHtml(err.message)}</td></tr>`;
            }
        }

        function selectSubcategory(category, subcategory) {
            s.selectedCategory = category || '';
            s.selectedSubcategory = subcategory || '';
            s.ideaTotal = 0;
            updateHeading();
            el(cfg.subListId)?.querySelectorAll('button[data-sub]').forEach(btn => {
                const active = btn.dataset.sub === s.selectedSubcategory && (!s.selectedCategory || btn.dataset.cat === s.selectedCategory);
                btn.classList.toggle('active', active);
                const b = btn.querySelector('.badge');
                if (b) b.className = `badge ${active ? 'bg-light text-primary' : 'bg-primary-subtle text-primary'} rounded-pill`;
            });
            loadIdeas(1);
        }

        function bind() {
            const catEl = el(cfg.catSelectId);
            if (catEl) {
                catEl.addEventListener('change', () => {
                    s.selectedCategory = catEl.value === 'All' ? '' : catEl.value;
                    s.selectedSubcategory = '';
                    s.ideaTotal = 0;
                    updateHeading();
                    loadSubcategories(1);
                });
            }
            const subSearch = el(cfg.subSearchId);
            if (subSearch) {
                let t = null;
                subSearch.addEventListener('input', () => {
                    clearTimeout(t);
                    t = setTimeout(() => loadSubcategories(1), 220);
                });
            }
            el(cfg.subClearBtnId)?.addEventListener('click', () => {
                if (el(cfg.subSearchId)) el(cfg.subSearchId).value = '';
                loadSubcategories(1);
            });
            el(cfg.subPrevBtnId)?.addEventListener('click', () => { if (s.subPage > 1) loadSubcategories(s.subPage - 1); });
            el(cfg.subNextBtnId)?.addEventListener('click', () => loadSubcategories(s.subPage + 1));

            el(cfg.applyBtnId)?.addEventListener('click', () => loadIdeas(1));
            el(cfg.resetBtnId)?.addEventListener('click', () => {
                if (el(cfg.ideaSearchId)) el(cfg.ideaSearchId).value = '';
                if (el(cfg.scaleId)) el(cfg.scaleId).value = 'All';
                if (el(cfg.locationId)) el(cfg.locationId).value = '';
                if (el(cfg.aiId)) el(cfg.aiId).value = 'All';
                if (el(cfg.robotsId)) el(cfg.robotsId).value = 'All';
                loadIdeas(1);
            });
            [cfg.ideaSearchId, cfg.locationId].forEach(id => {
                el(id)?.addEventListener('keydown', e => { if (e.key === 'Enter') loadIdeas(1); });
            });
            el(cfg.prevBtnId)?.addEventListener('click', () => { if (s.ideaPage > 1) loadIdeas(s.ideaPage - 1); });
            el(cfg.nextBtnId)?.addEventListener('click', () => loadIdeas(s.ideaPage + 1));
        }

        return {
            bind,
            ensureLoaded: () => (s.initialized ? (s.selectedSubcategory ? loadIdeas(s.ideaPage) : Promise.resolve()) : loadSubcategories(1)),
            reloadSubcategories: () => loadSubcategories(1),
            openSubcategory: async (category, subcategory) => {
                const catEl = el(cfg.catSelectId);
                if (cfg.catPicker && category) {
                    cfg.catPicker.setValue(category, true);
                } else if (catEl && category) {
                    catEl.value = category;
                }
                s.selectedCategory = category || '';
                s.selectedSubcategory = subcategory || '';
                await loadSubcategories(1);
                await loadIdeas(1);
            },
        };
    }

    const indiaSubSection = createSubcategorySectionController({
        catSelectId: 'subsec-ind-category',
        catPicker: indiaSubsecCatPicker,
        subSearchId: 'subsec-ind-sub-search',
        subClearBtnId: 'btn-subsec-ind-clear-sub',
        subCountId: 'subsec-ind-sub-count',
        subListId: 'subsec-ind-list',
        subPrevBtnId: 'btn-subsec-ind-sub-prev',
        subNextBtnId: 'btn-subsec-ind-sub-next',
        subPageInfoId: 'subsec-ind-sub-page-info',
        breadcrumbId: 'subsec-ind-breadcrumb',
        headingId: 'subsec-ind-heading',
        totalBadgeId: 'subsec-ind-total-badge',
        ideaSearchId: 'subsec-ind-idea-search',
        scaleId: 'subsec-ind-scale',
        locationId: 'subsec-ind-location',
        aiId: 'subsec-ind-ai',
        robotsId: 'subsec-ind-robots',
        applyBtnId: 'btn-subsec-ind-apply',
        resetBtnId: 'btn-subsec-ind-reset',
        tableCountId: 'subsec-ind-table-count',
        tableBodyId: 'subsec-ind-table-body',
        pageStatusId: 'subsec-ind-pagination-status',
        prevBtnId: 'btn-subsec-ind-prev',
        nextBtnId: 'btn-subsec-ind-next',
        subEndpoint: '/api/india/subcategories',
        subCountField: 'total_ideas',
        ideasEndpoint: '/api/india/ideas',
        renderRow: item => {
            const loc = [item.source_city, item.source_state].filter(Boolean).join(', ') || item.location || 'India';
            const invStr = item.investment_required ? String(item.investment_required).split('(')[0].trim() : 'N/A';
            return `<tr>
                <td class="text-muted fw-semibold">#${escHtml(item.sr_no || item.id)}</td>
                <td><div class="fw-semibold">${escHtml(item.business_name || item.subcategory)}</div><div class="small text-muted">${escHtml(item.category || '')}</div></td>
                <td><span class="badge bg-primary-subtle text-primary">${escHtml(item.scale_of_business || 'Micro')}</span></td>
                <td><span class="inv-pill">${escHtml(invStr)}</span></td>
                <td>${item.ai_implementation === 'Yes' ? '<span class="badge-ai">Yes</span>' : '<span class="badge bg-secondary-subtle text-secondary">No</span>'}</td>
                <td>${item.robots_used === 'Yes' ? '<span class="badge-robot">Yes</span>' : '<span class="badge bg-secondary-subtle text-secondary">No</span>'}</td>
                <td class="small">${escHtml(loc)}</td>
                <td><div class="d-flex gap-1"><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIndiaIdeaModal(${Number(item.id)})">View</button>${favBtnHtml('india', item)}</div></td>
            </tr>`;
        },
    });

    const outSubSection = createSubcategorySectionController({
        catSelectId: 'subsec-out-category',
        catPicker: outSubsecCatPicker,
        subSearchId: 'subsec-out-sub-search',
        subClearBtnId: 'btn-subsec-out-clear-sub',
        subCountId: 'subsec-out-sub-count',
        subListId: 'subsec-out-list',
        subPrevBtnId: 'btn-subsec-out-sub-prev',
        subNextBtnId: 'btn-subsec-out-sub-next',
        subPageInfoId: 'subsec-out-sub-page-info',
        breadcrumbId: 'subsec-out-breadcrumb',
        headingId: 'subsec-out-heading',
        totalBadgeId: 'subsec-out-total-badge',
        ideaSearchId: 'subsec-out-idea-search',
        scaleId: 'subsec-out-scale',
        locationId: 'subsec-out-location',
        aiId: 'subsec-out-ai',
        robotsId: 'subsec-out-robots',
        applyBtnId: 'btn-subsec-out-apply',
        resetBtnId: 'btn-subsec-out-reset',
        tableCountId: 'subsec-out-table-count',
        tableBodyId: 'subsec-out-table-body',
        pageStatusId: 'subsec-out-pagination-status',
        prevBtnId: 'btn-subsec-out-prev',
        nextBtnId: 'btn-subsec-out-next',
        subEndpoint: '/api/international/subcategories?only_active=true',
        subCountField: 'international_ideas_count',
        ideasEndpoint: '/api/international/ideas',
        renderRow: item => {
            const origin = [item.source_city, item.source_country].filter(Boolean).join(', ') || 'Global';
            const invStr = item.investment_required_in_india || `${item.original_investment || 'N/A'} (${item.original_currency || 'USD'})`;
            return `<tr>
                <td class="text-muted fw-semibold">#${escHtml(item.sr_no || item.id)}</td>
                <td><div class="fw-semibold">${escHtml(item.business_name || item.subcategory)}</div><div class="small text-muted">${escHtml(item.category || '')}</div></td>
                <td><span class="badge bg-primary-subtle text-primary me-1">${escHtml(item.business_type || 'Micro')}</span><span class="badge bg-info-subtle text-info">${escHtml(item.india_adaptation_possibility || 'Medium')}</span></td>
                <td><span class="inv-pill">${escHtml(invStr)}</span></td>
                <td>${item.ai_implementation === 'Yes' ? '<span class="badge-ai">Yes</span>' : '<span class="badge bg-secondary-subtle text-secondary">No</span>'}</td>
                <td>${item.robots_used === 'Yes' ? '<span class="badge-robot">Yes</span>' : '<span class="badge bg-secondary-subtle text-secondary">No</span>'}</td>
                <td class="small">${escHtml(origin)}</td>
                <td><div class="d-flex gap-1"><button class="btn btn-sm btn-outline-primary" onclick="window.LiveMatrix.openIntlIdeaModal(${Number(item.id)})">View</button>${favBtnHtml('international', item)}</div></td>
            </tr>`;
        },
    });

    function openSubcategorySection(section, category, subcategory) {
        if (section === 'international' || section === 'out_of_india') {
            if (typeof window.switchSection === 'function' && window.currentSection !== 'out_of_india') {
                window.switchSection('out_of_india');
            }
            if (typeof window.showPage === 'function') window.showPage('page_out_subcategories');
            outSubSection.openSubcategory(category, subcategory);
        } else {
            if (typeof window.switchSection === 'function' && window.currentSection !== 'india') {
                window.switchSection('india');
            }
            if (typeof window.showPage === 'function') window.showPage('page2');
            if (indiaExplorerCatPicker && category) indiaExplorerCatPicker.setValue(category);
            const searchEl = document.getElementById('explorer-filter-search');
            if (searchEl) searchEl.value = subcategory || '';
            applyIndiaExplorerFilters();
        }
    }

    async function reloadIndiaCategoriesForSector(sector) {
        try {
            const qs = sector && sector !== 'All' ? `?sector=${encodeURIComponent(sector)}` : '';
            const res = await apiJson(`/api/india/categories${qs}`);
            const cats = (res.categories || []).map(c => ({
                value: c.category,
                label: `${c.category} (${fmtNum(c.total_ideas)})`,
                sector: c.economic_sector || '',
                count: Number(c.total_ideas || 0),
            }));
            indiaExplorerCatPicker.setCategories(cats);
        } catch (_e) {}
    }

    async function reloadOutCategoriesForSector(sector) {
        try {
            const qs = sector && sector !== 'All'
                ? `?only_active=true&sector=${encodeURIComponent(sector)}`
                : '?only_active=true';
            const res = await apiJson(`/api/international/categories${qs}`);
            const cats = (res.categories || [])
                .filter(c => Number(c.international_ideas_count || 0) > 0)
                .map(c => ({
                    value: c.category,
                    label: `${c.category} (${fmtNum(c.international_ideas_count || 0)})`,
                    sector: c.economic_sector || '',
                    count: Number(c.international_ideas_count || 0),
                }));
            outExplorerCatPicker.setCategories(cats);
        } catch (_e) {}
    }

    async function clearIndiaFilters() {
        [
            'explorer-filter-sector', 'explorer-filter-category', 'explorer-filter-scale',
            'explorer-filter-inv', 'explorer-filter-state', 'explorer-filter-city', 'explorer-filter-type',
            'explorer-filter-area', 'explorer-filter-finance', 'explorer-filter-tech',
            'explorer-filter-ai', 'explorer-filter-robots',
        ].forEach(id => {
            const node = document.getElementById(id);
            if (node) node.value = 'All';
        });
        ['explorer-search', 'explorer-filter-location'].forEach(id => {
            const node = document.getElementById(id);
            if (node) node.value = '';
        });
        state.indiaSortBy = 'id';
        state.indiaSortDir = 'desc';
        const sortBy = document.getElementById('explorer-sort-by');
        const sortDir = document.getElementById('explorer-sort-dir');
        if (sortBy) sortBy.value = 'id';
        if (sortDir) sortDir.value = 'desc';

        await reloadIndiaCategoriesForSector('All');
        indiaExplorerCatPicker.setValue('All', true);
        await indiaSubPicker.resetOnTaxonomyChange();
        await refreshIndiaExplorer(1);
    }

    async function clearOutFilters() {
        [
            'out-explorer-filter-country', 'out-explorer-filter-sector', 'out-explorer-filter-category',
            'out-explorer-filter-scale', 'out-explorer-filter-inv', 'out-explorer-filter-adapt', 'out-explorer-filter-currency',
            'out-explorer-filter-tech', 'out-explorer-filter-ai', 'out-explorer-filter-robots',
        ].forEach(id => {
            const node = document.getElementById(id);
            if (node) node.value = 'All';
        });
        ['out-explorer-search', 'out-explorer-filter-location'].forEach(id => {
            const node = document.getElementById(id);
            if (node) node.value = '';
        });
        state.outSortBy = 'id';
        state.outSortDir = 'desc';
        const sortBy = document.getElementById('out-explorer-sort-by');
        const sortDir = document.getElementById('out-explorer-sort-dir');
        if (sortBy) sortBy.value = 'id';
        if (sortDir) sortDir.value = 'desc';

        await reloadOutCategoriesForSector('All');
        outExplorerCatPicker.setValue('All', true);
        await outSubPicker.resetOnTaxonomyChange();
        await refreshOutExplorer(1);
    }

    function bindSortableHeaders(tableId, sortById, sortDirId, refreshFn, sectionKey = 'india') {
        const tbl = document.getElementById(tableId);
        if (!tbl) return;
        tbl.querySelectorAll('thead th[data-sort]').forEach(th => {
            th.addEventListener('click', () => {
                const col = th.getAttribute('data-sort');
                if (!col) return;
                const byEl = document.getElementById(sortById);
                const dirEl = document.getElementById(sortDirId);
                if (byEl && dirEl) {
                    if (byEl.value === col) {
                        dirEl.value = dirEl.value === 'asc' ? 'desc' : 'asc';
                    } else {
                        byEl.value = col;
                        dirEl.value = 'asc';
                    }
                } else if (sectionKey === 'india') {
                    if (state.indiaSortBy === col) {
                        state.indiaSortDir = state.indiaSortDir === 'asc' ? 'desc' : 'asc';
                    } else {
                        state.indiaSortBy = col;
                        state.indiaSortDir = 'asc';
                    }
                } else {
                    if (state.outSortBy === col) {
                        state.outSortDir = state.outSortDir === 'asc' ? 'desc' : 'asc';
                    } else {
                        state.outSortBy = col;
                        state.outSortDir = 'asc';
                    }
                }
                refreshFn(1);
            });
        });
    }

    // =========================================================================
    // PAGE LIFECYCLE, FILTER BINDING & AUTO-SYNC (SSE + 45s POLLING)
    // =========================================================================
    function onPageShow(pageId) {
        if (!state.booted) return;
        if (pageId === 'page1' || pageId === 'page5') {
            refreshIndiaDashboard();
        } else if (pageId === 'page2') {
            refreshIndiaExplorer(state.indiaPage);
        } else if (pageId === 'page3') {
            refreshIndiaFinancials();
        } else if (pageId === 'page4') {
            refreshIndiaSchemes();
        } else if (pageId === 'page_out_overview' || pageId === 'page_out_tech') {
            refreshOutDashboard();
        } else if (pageId === 'page_out_explorer') {
            refreshOutExplorer(state.outPage);
        } else if (pageId === 'page_out_investment') {
            refreshOutFinancials();
        } else if (pageId === 'page_out_schemes') {
            refreshOutSchemes();
        } else if (pageId === 'page_out_operations') {
            refreshOutLocationOps();
        } else if (pageId === 'page_out_subcategories') {
            outSubSection.ensureLoaded();
        } else if (pageId === 'page_compare_categories') {
            ensureCompareCategoriesInit();
        } else if (pageId === 'page_compare_subcategories') {
            ensureCompareSubcategoriesInit();
        } else if (pageId === 'page_automation') {
            refreshAutomationControl();
        }
    }

    function bindFilterListeners() {
        indiaExplorerCatPicker.bindEvents();
        outExplorerCatPicker.bindEvents();
        indiaSubsecCatPicker.bindEvents();
        outSubsecCatPicker.bindEvents();
        indiaSubPicker.bindEvents();
        outSubPicker.bindEvents();
        cmpCatPickerA.bindEvents();
        cmpCatPickerB.bindEvents();
        cmpSubCatFilterPickerA.bindEvents();
        cmpSubCatFilterPickerB.bindEvents();
        cmpSubPickerA.bindEvents();
        cmpSubPickerB.bindEvents();
        indiaSubSection.bind();
        outSubSection.bind();

        // Comparison Section Event Bindings (Two Categories & Two Subcategories)
        ['a', 'b'].forEach(side => {
            const isA = side === 'a';
            const catSrcEl = document.getElementById(`cmp-cat-source-${side}`);
            const catValEl = document.getElementById(`cmp-cat-value-${side}`);
            const catPicker = isA ? cmpCatPickerA : cmpCatPickerB;
            if (catSrcEl) {
                catSrcEl.addEventListener('change', async () => {
                    const cats = await fetchCompareCategories(catSrcEl.value);
                    catPicker.setCategories(cats);
                    const otherSrc = document.getElementById(isA ? 'cmp-cat-source-b' : 'cmp-cat-source-a')?.value;
                    const idx = (!isA && otherSrc === catSrcEl.value && cats.length > 1) ? 1 : 0;
                    catPicker.setValue(cats[idx]?.value || 'All', true);
                    refreshCategoryComparison();
                });
            }
            if (catValEl) {
                catValEl.addEventListener('change', () => refreshCategoryComparison());
            }

            const subSrcEl = document.getElementById(`cmp-sub-source-${side}`);
            const subCatValEl = document.getElementById(`cmp-sub-cat-value-${side}`);
            const subCatPicker = isA ? cmpSubCatFilterPickerA : cmpSubCatFilterPickerB;
            const subPicker = isA ? cmpSubPickerA : cmpSubPickerB;
            if (subSrcEl) {
                subSrcEl.addEventListener('change', async () => {
                    const cats = await fetchCompareCategories(subSrcEl.value);
                    subCatPicker.setCategories(cats);
                    subCatPicker.setValue('All', true);
                    subPicker.setSourceConfig(subPickerSourceCfg(subSrcEl.value));
                    await subPicker.resetOnTaxonomyChange();
                    const items = subPicker.getItems();
                    const otherSrc = document.getElementById(isA ? 'cmp-sub-source-b' : 'cmp-sub-source-a')?.value;
                    const idx = (!isA && otherSrc === subSrcEl.value && items.length > 1) ? 1 : 0;
                    subPicker.setValue(items[idx]?.subcategory || 'All', true);
                    refreshSubcategoryComparison();
                });
            }
            if (subCatValEl) {
                subCatValEl.addEventListener('change', async () => {
                    await subPicker.resetOnTaxonomyChange();
                    const items = subPicker.getItems();
                    subPicker.setValue(items[0]?.subcategory || 'All', true);
                    refreshSubcategoryComparison();
                });
            }
        });

        document.getElementById('btn-cmp-cat-run')?.addEventListener('click', () => refreshCategoryComparison());
        document.getElementById('btn-cmp-cat-swap')?.addEventListener('click', async () => {
            const srcAEl = document.getElementById('cmp-cat-source-a');
            const srcBEl = document.getElementById('cmp-cat-source-b');
            const valA = document.getElementById('cmp-cat-value-a')?.value || 'All';
            const valB = document.getElementById('cmp-cat-value-b')?.value || 'All';
            const srcA = srcAEl?.value || 'india';
            const srcB = srcBEl?.value || 'india';
            if (srcAEl) srcAEl.value = srcB;
            if (srcBEl) srcBEl.value = srcA;
            const [catsA, catsB] = await Promise.all([
                fetchCompareCategories(srcB),
                fetchCompareCategories(srcA),
            ]);
            cmpCatPickerA.setCategories(catsA);
            cmpCatPickerB.setCategories(catsB);
            cmpCatPickerA.setValue(valB, true);
            cmpCatPickerB.setValue(valA, true);
            refreshCategoryComparison();
        });

        document.getElementById('btn-cmp-sub-run')?.addEventListener('click', () => refreshSubcategoryComparison());
        document.getElementById('btn-cmp-sub-swap')?.addEventListener('click', async () => {
            const srcAEl = document.getElementById('cmp-sub-source-a');
            const srcBEl = document.getElementById('cmp-sub-source-b');
            const srcA = srcAEl?.value || 'india';
            const srcB = srcBEl?.value || 'india';
            const catA = document.getElementById('cmp-sub-cat-value-a')?.value || 'All';
            const catB = document.getElementById('cmp-sub-cat-value-b')?.value || 'All';
            const subA = document.getElementById('cmp-sub-value-a')?.value || 'All';
            const subB = document.getElementById('cmp-sub-value-b')?.value || 'All';

            if (srcAEl) srcAEl.value = srcB;
            if (srcBEl) srcBEl.value = srcA;
            const [catsA, catsB] = await Promise.all([
                fetchCompareCategories(srcB),
                fetchCompareCategories(srcA),
            ]);
            cmpSubCatFilterPickerA.setCategories(catsA);
            cmpSubCatFilterPickerB.setCategories(catsB);
            cmpSubCatFilterPickerA.setValue(catB, true);
            cmpSubCatFilterPickerB.setValue(catA, true);
            cmpSubPickerA.setSourceConfig(subPickerSourceCfg(srcB));
            cmpSubPickerB.setSourceConfig(subPickerSourceCfg(srcA));
            await Promise.all([
                cmpSubPickerA.resetOnTaxonomyChange(),
                cmpSubPickerB.resetOnTaxonomyChange(),
            ]);
            cmpSubPickerA.setValue(subB, true);
            cmpSubPickerB.setValue(subA, true);
            refreshSubcategoryComparison();
        });

        document.getElementById('btn-cmp-sub-a-view')?.addEventListener('click', () => {
            if (compareState.lastSubPrimaryA) {
                openIdeaModalForSource(compareState.lastSubPrimaryA.source, compareState.lastSubPrimaryA.id);
            }
        });
        document.getElementById('btn-cmp-sub-b-view')?.addEventListener('click', () => {
            if (compareState.lastSubPrimaryB) {
                openIdeaModalForSource(compareState.lastSubPrimaryB.source, compareState.lastSubPrimaryB.id);
            }
        });

        // India cascading Sector -> Category -> Subcategory
        document.getElementById('explorer-filter-sector')?.addEventListener('change', async (e) => {
            await reloadIndiaCategoriesForSector(e.target.value);
            indiaExplorerCatPicker.setValue('All', true);
            await indiaSubPicker.resetOnTaxonomyChange();
            previewIndiaPendingFilters();
        });
        document.getElementById('explorer-filter-category')?.addEventListener('change', async () => {
            await indiaSubPicker.resetOnTaxonomyChange();
            previewIndiaPendingFilters();
        });
        [
            'explorer-filter-type', 'explorer-filter-scale', 'explorer-filter-inv', 'explorer-filter-state', 'explorer-filter-city',
            'explorer-filter-area', 'explorer-filter-finance', 'explorer-filter-tech',
            'explorer-filter-ai', 'explorer-filter-robots',
        ].forEach(id => {
            document.getElementById(id)?.addEventListener('change', previewIndiaPendingFilters);
        });
        ['explorer-search', 'explorer-filter-location'].forEach(id => {
            document.getElementById(id)?.addEventListener('input', previewIndiaPendingFilters);
        });

        // India Apply / Clear / Download Excel / Sort / Enter
        document.getElementById('btn-apply-india-filter')?.addEventListener('click', () => refreshIndiaExplorer(1, { fromApply: true }));
        document.getElementById('btn-clear-india-filter')?.addEventListener('click', clearIndiaFilters);
        document.getElementById('btn-download-india-excel')?.addEventListener('click', () => downloadFilteredExcel({
            btnId: 'btn-download-india-excel',
            endpoint: '/api/india/ideas/export',
            getState: getIndiaExplorerState,
            renderPrompt: renderIndiaFilterPrompt,
            buildParams: buildIndiaExplorerParams,
            filename: 'indian_filtered_business_ideas.xlsx',
        }));
        ['explorer-sort-by', 'explorer-sort-dir'].forEach(id => {
            document.getElementById(id)?.addEventListener('change', () => refreshIndiaExplorer(1));
        });
        ['explorer-search', 'explorer-filter-location'].forEach(id => {
            document.getElementById(id)?.addEventListener('keydown', e => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    refreshIndiaExplorer(1, { fromApply: true });
                }
            });
        });
        bindSortableHeaders('table-explorer', 'explorer-sort-by', 'explorer-sort-dir', refreshIndiaExplorer, 'india');

        // Out of India cascading Sector -> Category -> Subcategory
        document.getElementById('out-explorer-filter-sector')?.addEventListener('change', async (e) => {
            await reloadOutCategoriesForSector(e.target.value);
            outExplorerCatPicker.setValue('All', true);
            await outSubPicker.resetOnTaxonomyChange();
            previewOutPendingFilters();
        });
        document.getElementById('out-explorer-filter-category')?.addEventListener('change', async () => {
            await outSubPicker.resetOnTaxonomyChange();
            previewOutPendingFilters();
        });
        [
            'out-explorer-filter-country', 'out-explorer-filter-scale', 'out-explorer-filter-inv', 'out-explorer-filter-adapt',
            'out-explorer-filter-currency', 'out-explorer-filter-tech', 'out-explorer-filter-ai', 'out-explorer-filter-robots',
        ].forEach(id => {
            document.getElementById(id)?.addEventListener('change', previewOutPendingFilters);
        });
        ['out-explorer-search', 'out-explorer-filter-location'].forEach(id => {
            document.getElementById(id)?.addEventListener('input', previewOutPendingFilters);
        });

        // Out of India Apply / Clear / Download Excel / Sort / Enter
        document.getElementById('btn-apply-out-filter')?.addEventListener('click', () => refreshOutExplorer(1, { fromApply: true }));
        document.getElementById('btn-clear-out-filter')?.addEventListener('click', clearOutFilters);
        document.getElementById('btn-download-out-excel')?.addEventListener('click', () => downloadFilteredExcel({
            btnId: 'btn-download-out-excel',
            endpoint: '/api/international/ideas/export',
            getState: getOutExplorerState,
            renderPrompt: renderOutFilterPrompt,
            buildParams: buildOutExplorerParams,
            filename: 'outside_india_filtered_business_ideas.xlsx',
        }));
        ['out-explorer-sort-by', 'out-explorer-sort-dir'].forEach(id => {
            document.getElementById(id)?.addEventListener('change', () => refreshOutExplorer(1));
        });
        ['out-explorer-search', 'out-explorer-filter-location'].forEach(id => {
            document.getElementById(id)?.addEventListener('keydown', e => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    refreshOutExplorer(1, { fromApply: true });
                }
            });
        });
        bindSortableHeaders('table-out-explorer', 'out-explorer-sort-by', 'out-explorer-sort-dir', refreshOutExplorer, 'out');

        // Direct AI & Web Research Automation Event Bindings
        document.querySelectorAll('input[name="auto-target-section"]').forEach(radio => {
            radio.addEventListener('change', syncAutomationCountryVisibility);
        });
        syncAutomationCountryVisibility();

        document.getElementById('excel-table-add-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            const section = document.querySelector('input[name="auto-target-section"]:checked')?.value || 'india';
            const category = document.getElementById('excel-input-category')?.value?.trim() || '';
            const subcategory = document.getElementById('excel-input-subcategory')?.value?.trim() || '';
            const country = document.getElementById('auto-input-country')?.value?.trim() || 'United States';
            const msgEl = document.getElementById('excel-table-sync-msg');
            await postExcelSyncRows([{ section, category, subcategory, country }], msgEl);
            const catEl = document.getElementById('excel-input-category');
            const subEl = document.getElementById('excel-input-subcategory');
            if (catEl) catEl.value = '';
            if (subEl) subEl.value = '';
        });
        document.getElementById('auto-rows-section-filter')?.addEventListener('change', () => loadExcelAutomationRows(0));
        document.getElementById('excel-rows-status-filter')?.addEventListener('change', () => loadExcelAutomationRows(0));
        let excelSearchTimer = null;
        document.getElementById('excel-rows-search')?.addEventListener('input', () => {
            clearTimeout(excelSearchTimer);
            excelSearchTimer = setTimeout(() => loadExcelAutomationRows(0), 220);
        });
    }

    function stopLiveSync() {
        state.booted = false;
        state.sseConnected = false;
        if (state.excelPollTimer) {
            clearInterval(state.excelPollTimer);
            state.excelPollTimer = null;
        }
        if (state.eventSource) {
            try { state.eventSource.close(); } catch (_e) {}
            state.eventSource = null;
        }
        if (state.pollTimer) {
            clearInterval(state.pollTimer);
            state.pollTimer = null;
        }
        if (state.reconnectTimer) {
            clearTimeout(state.reconnectTimer);
            state.reconnectTimer = null;
        }
    }

    function startLiveSync() {
        stopLiveSync();
        state.booted = true;
        const badge = document.getElementById('live-sse-badge');
        if (window.EventSource) {
            try {
                const es = new EventSource(API_BASE + '/api/events', { withCredentials: true });
                state.eventSource = es;
                es.onopen = () => {
                    const wasSseDown = state.sseConnected === false && state.wasDisconnected;
                    state.sseConnected = true;
                    if (state.dbConnected === true && badge) {
                        badge.innerHTML = '<i class="fa-solid fa-circle-dot me-1"></i>Connected • Live Sync';
                        badge.className = 'badge bg-success-subtle text-success border border-success-subtle px-2 py-2 rounded-pill small';
                    }
                    if (wasSseDown) {
                        refreshAutomationControl(true, { initConnect: true });
                    }
                };
                es.onmessage = ev => {
                    try {
                        const msg = JSON.parse(ev.data || '{}');
                        if (msg.event === 'connected' || msg.event === 'heartbeat') return;
                        if (['user_registered', 'user_updated', 'subscription_updated'].includes(msg.event)) {
                            if (window.AuthPortal && typeof window.AuthPortal.handleLiveUserUpdate === 'function') {
                                window.AuthPortal.handleLiveUserUpdate(msg);
                            }
                            return;
                        }
                        if (msg.event === 'import_export_updated') {
                            if (typeof window.reloadImportExportModule === 'function') {
                                window.reloadImportExportModule();
                            }
                            return;
                        }
                        if (msg.event === 'excel_automation_updated' || msg.event === 'automation_updated') {
                            refreshAutomationControl(true);
                            if (window.AuthPortal && typeof window.AuthPortal.loadAdminExcelSummary === 'function') {
                                window.AuthPortal.loadAdminExcelSummary();
                            }
                        }
                        if (['indian_excel_uploaded', 'idea_saved', 'idea_updated', 'approval_updated', 'category_created', 'subcategory_created'].includes(msg.event)) {
                            compareState.catCache.india = null;
                            refreshIndiaDashboard();
                            indiaSubPicker.reload();
                            indiaSubSection.reloadSubcategories();
                            const admPage = document.getElementById('page_admin_console');
                            if (admPage && admPage.style.display !== 'none' && window.AuthPortal) {
                                window.AuthPortal.loadAdminIdeas?.();
                            }
                        }
                        if (['international_excel_uploaded', 'category_created', 'subcategory_created'].includes(msg.event)) {
                            compareState.catCache.international = null;
                            refreshOutDashboard();
                            outSubPicker.reload();
                            outSubSection.reloadSubcategories();
                            const admPage = document.getElementById('page_admin_console');
                            if (admPage && admPage.style.display !== 'none' && window.AuthPortal) {
                                window.AuthPortal.loadAdminIdeas?.();
                            }
                        }
                    } catch (_e) {}
                    const active = document.querySelector('.page-view:not([style*="display: none"])');
                    if (active) onPageShow(active.id);
                };
                es.onerror = () => {
                    state.sseConnected = false;
                    if (!state.booted) return;
                    if (state.dbConnected === true && badge) {
                        badge.innerHTML = '<i class="fa-solid fa-circle-dot me-1"></i>Connected • Polling (45s)';
                        badge.className = 'badge bg-success-subtle text-success border border-success-subtle px-2 py-2 rounded-pill small';
                    } else if (state.dbConnected === false) {
                        setConnectionUiState('disconnected', 'Disconnected');
                    }
                };
            } catch (_e) {}
        }

        // Background polling every 45 seconds (automatically checks MySQL, user/subscription updates & reloads on reconnect)
        state.pollTimer = setInterval(() => {
            if (!state.booted || document.hidden) return;
            const active = document.querySelector('.page-view:not([style*="display: none"])');
            refreshAutomationControl(true);
            if (window.AuthPortal && typeof window.AuthPortal.syncCurrentUserSession === 'function') {
                window.AuthPortal.syncCurrentUserSession(true);
            }
            if (active && active.id !== 'page_automation') {
                onPageShow(active.id);
            }
        }, 45000);
    }

    function onSubscriptionOrUserUpdated() {
        applySubscriptionScaleLocks();
        applyAutomationScopeLocks();
        compareState.catCache.india = null;
        compareState.catCache.international = null;
        const lim = getUserSubscriptionLimits();
        if (lim.isSubscriptionActive) {
            if (lim.allowedSection !== 'international') {
                refreshIndiaDashboard();
                refreshIndiaExplorer(1);
            }
            if (lim.allowedSection !== 'indian') {
                refreshOutDashboard();
                refreshOutExplorer(1);
            }
        }
        const active = document.querySelector('.page-view:not([style*="display: none"])');
        if (active) onPageShow(active.id);
    }

    function bootAuthenticated() {
        if (state.booted) return;
        setConnectionUiState('connecting');
        applySubscriptionScaleLocks();
        applyAutomationScopeLocks();
        refreshAutomationControl(true, { initConnect: true });
        const lim = getUserSubscriptionLimits();
        if (lim.isSubscriptionActive) {
            if (lim.allowedSection !== 'international') {
                refreshIndiaDashboard();
                refreshIndiaExplorer(1);
            }
            if (lim.allowedSection !== 'indian') {
                refreshOutDashboard();
                refreshOutExplorer(1);
            }
        }
        startLiveSync();
    }

    window.addEventListener('online', () => {
        if (state.booted) refreshAutomationControl(true, { initConnect: true });
    });
    document.addEventListener('visibilitychange', () => {
        if (state.booted && !document.hidden && state.dbConnected !== true) {
            refreshAutomationControl(true, { initConnect: true });
        }
    });

    document.addEventListener('DOMContentLoaded', () => {
        if (API_BASE) {
            document.querySelectorAll('a[href^="/api/"]').forEach(a => {
                a.href = API_BASE + a.getAttribute('href');
            });
        }
        bindFilterListeners();
        // Wait for AuthPortal to verify session before loading protected dashboard data
    });

    window.LiveMatrix = {
        bootAuthenticated,
        stopLiveSync,
        onPageShow,
        refreshIndiaDashboard,
        refreshIndiaExplorer,
        clearIndiaFilters,
        refreshIndiaFinancials,
        refreshIndiaSchemes,
        refreshIndiaLocationOps,
        openIndiaIdeaModal,
        prevIndiaPage: () => { if (state.indiaPage > 1) refreshIndiaExplorer(state.indiaPage - 1); },
        nextIndiaPage: () => refreshIndiaExplorer(state.indiaPage + 1),
        refreshOutDashboard,
        refreshOutExplorer,
        clearOutFilters,
        refreshOutFinancials,
        refreshOutSchemes,
        refreshOutLocationOps,
        refreshOutOperations: refreshOutLocationOps,
        refreshCategoryComparison,
        refreshSubcategoryComparison,
        refreshAutomationControl,
        loadExcelAutomationRows,
        syncSingleExcelRow,
        syncModifiedExcelTableRows,
        runExcelAutomationBatch,
        excelBatchAction,
        excelWatchdogAction,
        prevExcelRowsPage: () => { if (state.excelOffset > 0) loadExcelAutomationRows(Math.max(0, state.excelOffset - state.excelLimit)); },
        nextExcelRowsPage: () => { if (state.excelOffset + state.excelLimit < state.excelTotal) loadExcelAutomationRows(state.excelOffset + state.excelLimit); },
        onSubscriptionOrUserUpdated,
        handleExcelAction,
        createDbBackup,
        openIntlIdeaModal,
        openSubcategorySection,
        renderDprPrintPages,
        toggleDprPrintPreview,
        prevDprPrintPage,
        nextDprPrintPage,
        toggleDprShowAllPages,
        printSingleDprPage,
        printCurrentDprPage,
        printAllDprPages,
        printActiveWorkspace,
        prevOutPage: () => { if (state.outPage > 1) refreshOutExplorer(state.outPage - 1); },
        nextOutPage: () => refreshOutExplorer(state.outPage + 1),
    };
})();
