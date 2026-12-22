/**
 * Business Matrix — Authentication, Email OTP, CAPTCHA, RBAC, Profile, Favourites & Admin Client
 */
(function () {
    'use strict';

    const _STATIC_DEV_PORTS = new Set(['3000', '5173', '5500', '5501']);
    const API_BASE = (window.location.protocol === 'file:' || _STATIC_DEV_PORTS.has(window.location.port))
        ? 'http://127.0.0.1:8000'
        : '';

    const state = {
        config: {
            auth_required: true,
            captcha_enabled: true,
            captcha_provider: 'builtin',
            captcha_site_key: '',
            otp_expiry_minutes: 5,
            otp_resend_cooldown_seconds: 60,
            google_oauth_enabled: false,
            google_client_id: '',
        },
        user: null,
        subscription: null,
        saUsersCache: [],
        saTaxonomyCache: null,
        saTaxonomyKey: '',
        saSelectedCategories: [],
        saSelectedSubcategories: [],
        saManualSubcatMode: false,
        favourites: [],
        favMap: new Set(),
        currentEmail: '',
        otpPurpose: 'register',
        otpExpiryTimer: null,
        otpCooldownTimer: null,
        otpTotalSeconds: 300,
        otpExpired: false,
        otpResending: false,
        forgotExpiryTimer: null,
        forgotCooldownTimer: null,
        forgotOtpResending: false,
        activeStep: 'email',
        canvasAnimId: null,
        canvasResizeHandler: null,
        captchaLibLoaded: false,
        captchaLibLoading: false,
        captchaWidgets: {},
        captchaTokens: {},
    };

    function esc(v) {
        return String(v == null ? '' : v)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    async function apiFetch(path, options = {}) {
        const headers = Object.assign({}, options.headers || {});
        if (options.body && !(options.body instanceof FormData) && !headers['Content-Type']) {
            headers['Content-Type'] = 'application/json';
        }
        const res = await fetch(API_BASE + path, {
            credentials: 'include',
            ...options,
            headers,
        });
        let data = {};
        try {
            data = await res.json();
        } catch (_e) {
            data = {};
        }
        if (res.status === 401 && !path.startsWith('/api/auth/')) {
            onUnauthorized();
        }
        if (!res.ok) {
            const err = new Error(data.message || data.error || `HTTP ${res.status}`);
            err.status = res.status;
            err.data = data;
            throw err;
        }
        return data;
    }

    function hasPermission(perm) {
        if (!state.user) return false;
        const perms = state.user.permissions || [];
        return perms.includes(perm);
    }

    function hasRole(...roles) {
        return Boolean(state.user && roles.includes(state.user.role));
    }

    // =========================================================================
    // CAPTCHA INTEGRATION (Google reCAPTCHA v2 & Cloudflare Turnstile)
    // =========================================================================
    window.bmOnCaptchaLibLoad = function () {
        state.captchaLibLoaded = true;
        state.captchaLibLoading = false;
        renderVisibleCaptchas();
    };

    function ensureCaptchaScriptLoaded() {
        if (!state.config.captcha_enabled) return;
        if (state.config.captcha_provider === 'builtin') {
            state.captchaLibLoaded = true;
            return;
        }
        if (!state.config.captcha_site_key) return;
        if (state.captchaLibLoaded || state.captchaLibLoading) return;
        state.captchaLibLoading = true;
        const script = document.createElement('script');
        script.async = true;
        script.defer = true;
        if (state.config.captcha_provider === 'turnstile') {
            script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?onload=bmOnCaptchaLibLoad&render=explicit';
        } else {
            script.src = 'https://www.google.com/recaptcha/api.js?onload=bmOnCaptchaLibLoad&render=explicit';
        }
        script.onerror = () => {
            state.captchaLibLoading = false;
            ['auth-register-captcha-box', 'auth-forgot-captcha-box', 'auth-login-captcha-box'].forEach(id => {
                const el = document.getElementById(id);
                if (el && !el.innerHTML.trim()) {
                    el.innerHTML = '<div class="small text-danger text-center px-2">Unable to load CAPTCHA widget. Check internet connection or site key.</div>';
                }
            });
        };
        document.head.appendChild(script);
    }

    function renderBuiltinCaptcha(containerId, el) {
        state.captchaTokens[containerId] = '';
        el.innerHTML = `
            <div class="bm-builtin-captcha" data-builtin-box="${esc(containerId)}">
                <div class="d-flex align-items-center justify-content-between gap-2">
                    <div class="d-flex align-items-center gap-2">
                        <button type="button" class="bm-builtin-check-btn" aria-label="I am not a robot"></button>
                        <span class="small fw-semibold">I'm not a robot</span>
                    </div>
                    <span class="small text-muted" style="font-size:0.68rem;"><i class="fa-solid fa-shield-halved text-primary me-1"></i>Verified Check</span>
                </div>
                <div class="bm-builtin-challenge-row d-none mt-2 pt-2 border-top d-flex align-items-center justify-content-between gap-2">
                    <span class="small fw-semibold text-primary bm-builtin-question">Loading...</span>
                    <div class="d-flex align-items-center gap-1">
                        <input type="text" inputmode="numeric" maxlength="4" class="form-control form-control-sm text-center bm-builtin-ans" style="width:62px;" placeholder="?">
                        <button type="button" class="btn btn-sm btn-primary py-1 px-2 bm-builtin-verify-btn">Verify</button>
                    </div>
                </div>
            </div>`;

        const box = el.querySelector('.bm-builtin-captcha');
        const checkBtn = el.querySelector('.bm-builtin-check-btn');
        const challengeRow = el.querySelector('.bm-builtin-challenge-row');
        const questionEl = el.querySelector('.bm-builtin-question');
        const ansInput = el.querySelector('.bm-builtin-ans');
        const verifyBtn = el.querySelector('.bm-builtin-verify-btn');
        let activeChallengeToken = '';

        async function loadChallenge() {
            questionEl.textContent = 'Loading check...';
            try {
                const ch = await apiFetch('/api/auth/captcha/challenge');
                activeChallengeToken = ch.challenge_token || '';
                questionEl.textContent = `Solve: ${ch.question} =`;
                ansInput.value = '';
                challengeRow.classList.remove('d-none');
                setTimeout(() => ansInput.focus(), 30);
            } catch (_e) {
                questionEl.textContent = 'Click box to retry';
            }
        }

        function confirmAnswer() {
            const ans = (ansInput.value || '').trim();
            if (!/^-?\d+$/.test(ans) || !activeChallengeToken) {
                ansInput.focus();
                return;
            }
            state.captchaTokens[containerId] = `${activeChallengeToken}::${ans}`;
            box.classList.add('is-verified');
            checkBtn.classList.add('is-checked');
            checkBtn.innerHTML = '<i class="fa-solid fa-check small"></i>';
            challengeRow.classList.add('d-none');
        }

        checkBtn?.addEventListener('click', () => {
            if (box.classList.contains('is-verified')) return;
            loadChallenge();
        });
        verifyBtn?.addEventListener('click', confirmAnswer);
        ansInput?.addEventListener('keydown', e => {
            if (e.key === 'Enter') {
                e.preventDefault();
                confirmAnswer();
            }
        });
    }

    function renderCaptchaSlot(containerId) {
        const el = document.getElementById(containerId);
        if (!el) return;
        if (!state.config.captcha_enabled) {
            el.innerHTML = '<div class="small text-muted">Robot verification disabled by administrator.</div>';
            return;
        }
        if (state.config.captcha_provider === 'builtin') {
            renderBuiltinCaptcha(containerId, el);
            return;
        }
        if (!state.config.captcha_site_key) {
            el.innerHTML = '<div class="small text-warning text-center px-2">CAPTCHA site key is not configured in <code>.env</code>.</div>';
            return;
        }
        ensureCaptchaScriptLoaded();
        if (!state.captchaLibLoaded) {
            el.innerHTML = '<div class="small text-muted py-2"><span class="spinner-border spinner-border-sm me-2"></span>Loading robot verification...</div>';
            return;
        }
        if (state.captchaWidgets[containerId] !== undefined) {
            resetCaptcha(containerId);
            return;
        }

        el.innerHTML = '';
        const provider = state.config.captcha_provider;
        if (provider === 'turnstile' && window.turnstile) {
            state.captchaWidgets[containerId] = window.turnstile.render(el, {
                sitekey: state.config.captcha_site_key,
                callback: token => { state.captchaTokens[containerId] = token; },
                'expired-callback': () => { state.captchaTokens[containerId] = ''; },
            });
        } else if (window.grecaptcha && typeof window.grecaptcha.render === 'function') {
            state.captchaWidgets[containerId] = window.grecaptcha.render(el, {
                sitekey: state.config.captcha_site_key,
                callback: token => { state.captchaTokens[containerId] = token; },
                'expired-callback': () => { state.captchaTokens[containerId] = ''; },
            });
        }
    }

    function getCaptchaToken(containerId) {
        if (!state.config.captcha_enabled) return 'disabled';
        if (state.config.captcha_provider === 'builtin') {
            return state.captchaTokens[containerId] || '';
        }
        const wid = state.captchaWidgets[containerId];
        if (state.config.captcha_provider === 'turnstile' && window.turnstile && wid !== undefined) {
            return window.turnstile.getResponse(wid) || state.captchaTokens[containerId] || '';
        }
        if (window.grecaptcha && wid !== undefined && typeof window.grecaptcha.getResponse === 'function') {
            return window.grecaptcha.getResponse(wid) || state.captchaTokens[containerId] || '';
        }
        return state.captchaTokens[containerId] || '';
    }

    function resetCaptcha(containerId) {
        state.captchaTokens[containerId] = '';
        if (state.config.captcha_provider === 'builtin') {
            const el = document.getElementById(containerId);
            if (el) renderBuiltinCaptcha(containerId, el);
            return;
        }
        const wid = state.captchaWidgets[containerId];
        if (wid === undefined) return;
        try {
            if (state.config.captcha_provider === 'turnstile' && window.turnstile) {
                window.turnstile.reset(wid);
            } else if (window.grecaptcha && typeof window.grecaptcha.reset === 'function') {
                window.grecaptcha.reset(wid);
            }
        } catch (_e) {}
    }

    function renderVisibleCaptchas() {
        const regStep = document.getElementById('auth-step-register');
        if (regStep && !regStep.classList.contains('d-none')) {
            renderCaptchaSlot('auth-register-captcha-box');
        }
        const forgotStep = document.getElementById('auth-step-forgot');
        if (forgotStep && !forgotStep.classList.contains('d-none')) {
            renderCaptchaSlot('auth-forgot-captcha-box');
        }
        const loginWrap = document.getElementById('auth-login-captcha-wrap');
        if (loginWrap && !loginWrap.classList.contains('d-none')) {
            renderCaptchaSlot('auth-login-captcha-box');
        }
    }

    // =========================================================================
    // INTERACTIVE BACKGROUND, MICRO-ANIMATIONS & VISUAL FX
    // =========================================================================
    const STEP_RANK = { email: 1, login: 2, register: 2, forgot: 2, otp: 3 };

    function updateStepper(stepNumber) {
        const nodes = document.querySelectorAll('#bm-auth-stepper .bm-stepper-node');
        nodes.forEach(node => {
            const idx = Number(node.dataset.step || 1);
            node.classList.toggle('is-active', idx === stepNumber);
            node.classList.toggle('is-done', idx < stepNumber);
        });
    }

    function setButtonLoading(btn, loading, busyLabel) {
        if (!btn) return;
        if (loading) {
            if (!btn.dataset.origHtml) {
                btn.dataset.origHtml = btn.innerHTML;
            }
            btn.disabled = true;
            btn.innerHTML = `<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span><span>${esc(busyLabel || 'Please wait...')}</span>`;
        } else {
            btn.disabled = false;
            if (btn.dataset.origHtml) {
                btn.innerHTML = btn.dataset.origHtml;
            }
        }
    }

    function triggerCardShake() {
        const card = document.getElementById('bm-auth-card');
        if (!card) return;
        card.classList.remove('bm-card-shake');
        void card.offsetWidth;
        card.classList.add('bm-card-shake');
    }

    function syncOtpCells(hiddenInputEl, widgetId) {
        const widget = document.getElementById(widgetId);
        if (!widget || !hiddenInputEl) return;
        const cells = Array.from(widget.querySelectorAll('input.bm-otp-cell'));
        if (!cells.length) return;
        const digits = cells.map(cell => {
            const d = String(cell.value || '').replace(/\D/g, '').slice(0, 1);
            if (cell.value !== d) cell.value = d;
            return d;
        });
        const clean = digits.join('');
        hiddenInputEl.value = clean;
        const activeEl = document.activeElement;
        cells.forEach((cell, idx) => {
            const ch = digits[idx] || '';
            const wasFilled = cell.classList.contains('is-filled');
            cell.classList.toggle('is-filled', Boolean(ch));
            if (ch && !wasFilled) {
                cell.style.animation = 'none';
                void cell.offsetWidth;
                cell.style.animation = '';
            }
            cell.classList.toggle('is-active', activeEl === cell || (!activeEl && idx === Math.min(clean.length, 5) && !ch));
            cell.classList.toggle('is-complete', clean.length === 6);
        });
    }

    function setOtpWidgetValue(hiddenInputId, widgetId, value) {
        const hiddenEl = document.getElementById(hiddenInputId);
        const widget = document.getElementById(widgetId);
        if (!hiddenEl || !widget) return;
        const clean = String(value || '').replace(/\D/g, '').slice(0, 6);
        const cells = Array.from(widget.querySelectorAll('input.bm-otp-cell'));
        cells.forEach((cell, idx) => {
            cell.value = clean[idx] || '';
        });
        syncOtpCells(hiddenEl, widgetId);
    }

    function focusFirstEmptyOtpBox(widgetId) {
        const widget = document.getElementById(widgetId);
        if (!widget) return;
        const cells = Array.from(widget.querySelectorAll('input.bm-otp-cell'));
        if (!cells.length) return;
        const target = cells.find(c => !c.value) || cells[cells.length - 1];
        target.focus();
    }

    function bindOtpWidget(hiddenInputId, widgetId) {
        const hiddenEl = document.getElementById(hiddenInputId);
        const widget = document.getElementById(widgetId);
        if (!hiddenEl || !widget) return;
        const cells = Array.from(widget.querySelectorAll('input.bm-otp-cell'));
        if (!cells.length) return;

        const refresh = () => syncOtpCells(hiddenEl, widgetId);

        cells.forEach((cell, idx) => {
            cell.addEventListener('input', () => {
                const digits = String(cell.value || '').replace(/\D/g, '');
                if (digits.length > 1) {
                    const start = (digits.length >= 6 || idx === 0) ? 0 : idx;
                    for (let i = 0; i < digits.length && start + i < cells.length; i++) {
                        cells[start + i].value = digits[i];
                    }
                    refresh();
                    const nextIdx = Math.min(start + digits.length, cells.length - 1);
                    cells[nextIdx].focus();
                    return;
                }
                cell.value = digits;
                refresh();
                if (digits && idx < cells.length - 1) {
                    cells[idx + 1].focus();
                }
            });

            cell.addEventListener('keydown', e => {
                if (e.key === 'Backspace') {
                    if (cell.value) {
                        e.preventDefault();
                        cell.value = '';
                        refresh();
                    } else if (idx > 0) {
                        e.preventDefault();
                        cells[idx - 1].value = '';
                        refresh();
                        cells[idx - 1].focus();
                    }
                } else if (e.key === 'Delete') {
                    e.preventDefault();
                    cell.value = '';
                    refresh();
                } else if (e.key === 'ArrowLeft' && idx > 0) {
                    e.preventDefault();
                    cells[idx - 1].focus();
                } else if (e.key === 'ArrowRight' && idx < cells.length - 1) {
                    e.preventDefault();
                    cells[idx + 1].focus();
                } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey && !/^\d$/.test(e.key)) {
                    e.preventDefault();
                }
            });

            cell.addEventListener('paste', e => {
                e.preventDefault();
                const pasted = (e.clipboardData || window.clipboardData)?.getData('text') || '';
                const digits = pasted.replace(/\D/g, '').slice(0, 6);
                if (!digits) return;
                const start = (digits.length === 6 || idx === 0) ? 0 : idx;
                if (start === 0) {
                    cells.forEach((c, i) => { c.value = digits[i] || ''; });
                } else {
                    for (let i = 0; i < digits.length && start + i < cells.length; i++) {
                        cells[start + i].value = digits[i];
                    }
                }
                refresh();
                const nextFocusIdx = Math.min(start + digits.length, cells.length - 1);
                cells[nextFocusIdx].focus();
            });

            cell.addEventListener('focus', () => {
                setTimeout(() => { try { cell.select(); } catch (_e) {} }, 0);
                refresh();
            });
            cell.addEventListener('blur', refresh);
        });

        refresh();
    }

    function updateOtpRing(remainingSec, totalSec) {
        const ring = document.getElementById('bm-otp-ring-circle');
        if (!ring) return;
        const circumference = 50.265;
        const total = Math.max(1, Number(totalSec) || 300);
        const ratio = Math.max(0, Math.min(1, Number(remainingSec) / total));
        ring.style.strokeDashoffset = String(circumference * (1 - ratio));
        if (remainingSec <= 0) {
            ring.style.stroke = '#dc2626';
        } else if (remainingSec <= 60) {
            ring.style.stroke = '#f59e0b';
        } else {
            ring.style.stroke = '#2563eb';
        }
    }

    function bindPasswordStrength(pwId, confirmId, prefix) {
        const pwInput = document.getElementById(pwId);
        const confirmInput = document.getElementById(confirmId);
        const bars = document.querySelectorAll(`#bm-${prefix}-pw-bars .bm-pw-bar`);
        const label = document.getElementById(`bm-${prefix}-pw-label`);
        const rulesBox = document.getElementById(`bm-${prefix}-pw-rules`);
        const matchPill = document.getElementById(`bm-${prefix}-match-pill`);

        function evaluate() {
            const val = pwInput ? pwInput.value : '';
            const checks = {
                len: val.length >= 8,
                upper: /[A-Z]/.test(val),
                lower: /[a-z]/.test(val),
                digit: /\d/.test(val),
                sym: /[^A-Za-z0-9]/.test(val),
            };
            let score = 0;
            if (checks.len) score += 1;
            if (checks.upper && checks.lower) score += 1;
            if (checks.digit) score += 1;
            if (checks.sym) score += 1;

            if (rulesBox) {
                Object.entries(checks).forEach(([k, met]) => {
                    rulesBox.querySelector(`[data-rule="${k}"]`)?.classList.toggle('is-met', met);
                });
            }
            const levelClass = score > 0 ? `level-${score}` : '';
            bars.forEach((b, idx) => {
                b.className = 'bm-pw-bar' + (val && idx < score ? ` ${levelClass}` : '');
            });
            if (label) {
                const titles = ['Enter password', 'Too weak', 'Fair', 'Good', 'Strong'];
                const colors = ['text-dark', 'text-danger', 'text-warning', 'text-info', 'text-success'];
                const idx = val ? Math.max(1, score) : 0;
                label.textContent = titles[idx];
                label.className = colors[idx];
            }
            if (matchPill && confirmInput) {
                const cval = confirmInput.value;
                if (!cval) {
                    matchPill.className = 'bm-email-valid-pill';
                } else if (val && cval === val) {
                    matchPill.className = 'bm-email-valid-pill is-valid';
                    matchPill.innerHTML = '<i class="fa-solid fa-check"></i>';
                } else {
                    matchPill.className = 'bm-email-valid-pill is-invalid';
                    matchPill.innerHTML = '<i class="fa-solid fa-xmark"></i>';
                }
            }
        }

        pwInput?.addEventListener('input', evaluate);
        confirmInput?.addEventListener('input', evaluate);
    }

    function startAuthCanvas() {
        const screen = document.getElementById('bm-auth-screen');
        const canvas = document.getElementById('bm-auth-canvas');
        if (!screen || !canvas || state.canvasAnimId) return;
        if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;

        const ctx = canvas.getContext('2d');
        if (!ctx) return;

        let width = 0;
        let height = 0;
        let frameT = 0;
        const pointer = { x: -9999, y: -9999, nx: 0, ny: 0, active: false };
        const nodes = [];
        const risingIdeas = [];
        const nodeCount = Math.min(46, Math.max(22, Math.floor(window.innerWidth / 34)));
        const ideaBadgeCount = 12;

        function resize() {
            const dpr = Math.min(window.devicePixelRatio || 1, 2);
            width = screen.clientWidth || window.innerWidth;
            height = screen.clientHeight || window.innerHeight;
            canvas.width = Math.floor(width * dpr);
            canvas.height = Math.floor(height * dpr);
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        }

        resize();
        for (let i = 0; i < nodeCount; i++) {
            nodes.push({
                x: Math.random() * width,
                y: Math.random() * height,
                vx: (Math.random() - 0.5) * 0.42,
                vy: (Math.random() - 0.5) * 0.42,
                r: 1.8 + Math.random() * 2.2,
                kind: i % 3,
                pulseOffset: Math.random() * Math.PI * 2,
            });
        }
        const ideaKinds = ['bulb', 'bars', 'trend', 'coin'];
        for (let i = 0; i < ideaBadgeCount; i++) {
            risingIdeas.push({
                x: Math.random() * width,
                y: Math.random() * height,
                vy: 0.22 + Math.random() * 0.35,
                swayPhase: Math.random() * Math.PI * 2,
                swayAmp: 0.25 + Math.random() * 0.35,
                size: 10 + Math.random() * 6,
                kind: ideaKinds[i % ideaKinds.length],
                alpha: 0.14 + Math.random() * 0.14,
            });
        }

        const stickerEls = Array.from(document.querySelectorAll('#bm-bg-biz-stage .bm-bg-sticker'));
        const stickers = [];
        let activeDrag = null;
        let lastStickerViewport = { w: width, h: height };

        function getCardRect() {
            const card = document.getElementById('bm-auth-card');
            if (!card) return null;
            const r = card.getBoundingClientRect();
            return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
        }

        function clampSticker(s) {
            const pad = 16;
            const maxX = Math.max(pad, width - s.w - pad);
            const maxY = Math.max(pad, height - s.h - pad);
            if (s.x < pad) { s.x = pad; s.vx = Math.abs(s.vx); }
            else if (s.x > maxX) { s.x = maxX; s.vx = -Math.abs(s.vx); }
            if (s.y < pad) { s.y = pad; s.vy = Math.abs(s.vy); }
            else if (s.y > maxY) { s.y = maxY; s.vy = -Math.abs(s.vy); }
        }

        function initStickers() {
            stickers.length = 0;
            lastStickerViewport = { w: width, h: height };
            const cr = getCardRect();
            const angles = [0.45, -0.55, 0.72, -0.42, 2.55, -2.65, 2.35, -2.48];
            stickerEls.forEach((el, idx) => {
                el.classList.add('is-roaming');
                const w = el.offsetWidth || 185;
                const h = el.offsetHeight || 52;
                const ix = Number(el.dataset.ix || ((idx < 4) ? 0.06 : 0.76));
                const iy = Number(el.dataset.iy || (0.10 + (idx % 4) * 0.24));
                const angle = angles[idx % angles.length];
                const speed = 0.62 + (idx % 3) * 0.14;
                const item = {
                    el,
                    x: ix * width,
                    y: iy * height,
                    w,
                    h,
                    vx: Math.cos(angle) * speed,
                    vy: Math.sin(angle) * speed,
                    phase: idx * 1.1,
                    dragging: false,
                };
                clampSticker(item);
                if (cr && item.x < cr.right + 16 && item.x + item.w > cr.left - 16 && item.y < cr.bottom + 16 && item.y + item.h > cr.top - 16) {
                    item.x = idx < 4 ? Math.max(16, cr.left - item.w - 28) : Math.min(width - item.w - 16, cr.right + 28);
                }
                el.style.transform = `translate3d(${item.x.toFixed(1)}px, ${item.y.toFixed(1)}px, 0)`;

                if (!el._bmStickerDown) {
                    const onStickerDown = e => {
                        if (e.button && e.button !== 0) return;
                        e.preventDefault();
                        item.dragging = true;
                        item.el.classList.add('is-dragging');
                        activeDrag = {
                            item,
                            offsetX: e.clientX - item.x,
                            offsetY: e.clientY - item.y,
                            lastX: e.clientX,
                            lastY: e.clientY,
                        };
                    };
                    el._bmStickerDown = onStickerDown;
                    el.addEventListener('pointerdown', onStickerDown);
                }
                stickers.push(item);
            });
        }

        initStickers();

        function onPointerMove(e) {
            const rect = screen.getBoundingClientRect();
            const px = e.clientX - rect.left;
            const py = e.clientY - rect.top;
            pointer.x = px;
            pointer.y = py;
            pointer.nx = width ? (px / width - 0.5) * 2 : 0;
            pointer.ny = height ? (py / height - 0.5) * 2 : 0;
            pointer.active = true;
            screen.style.setProperty('--mx', `${px}px`);
            screen.style.setProperty('--my', `${py}px`);

            const card = document.getElementById('bm-auth-card');
            if (card) {
                const cr = card.getBoundingClientRect();
                card.style.setProperty('--card-mx', `${e.clientX - cr.left}px`);
                card.style.setProperty('--card-my', `${e.clientY - cr.top}px`);
            }

            if (activeDrag) {
                const it = activeDrag.item;
                const nextX = e.clientX - activeDrag.offsetX;
                const nextY = e.clientY - activeDrag.offsetY;
                const dx = e.clientX - activeDrag.lastX;
                const dy = e.clientY - activeDrag.lastY;
                activeDrag.lastX = e.clientX;
                activeDrag.lastY = e.clientY;
                it.x = Math.max(8, Math.min(width - it.w - 8, nextX));
                it.y = Math.max(8, Math.min(height - it.h - 8, nextY));
                it.vx = Math.max(-2.2, Math.min(2.2, dx * 0.25)) || it.vx;
                it.vy = Math.max(-2.2, Math.min(2.2, dy * 0.25)) || it.vy;
                it.el.style.transform = `translate3d(${it.x.toFixed(1)}px, ${it.y.toFixed(1)}px, 0)`;
            }
        }

        function onPointerUp() {
            if (!activeDrag) return;
            const it = activeDrag.item;
            it.dragging = false;
            it.el.classList.remove('is-dragging');
            const speed = Math.hypot(it.vx, it.vy);
            if (speed < 0.35) {
                const ang = Math.random() * Math.PI * 2;
                it.vx = Math.cos(ang) * 0.65;
                it.vy = Math.sin(ang) * 0.65;
            }
            activeDrag = null;
        }

        function onPointerLeave() {
            pointer.active = false;
            onPointerUp();
        }

        function onViewportResize() {
            resize();
            const switchedToDesktop = lastStickerViewport.w < 768 && width >= 768;
            const bigChange = Math.abs(width - lastStickerViewport.w) > 100 || Math.abs(height - lastStickerViewport.h) > 100;
            if (width >= 768 && (switchedToDesktop || bigChange)) {
                initStickers();
                return;
            }
            stickers.forEach(s => {
                s.w = s.el.offsetWidth || s.w;
                s.h = s.el.offsetHeight || s.h;
                clampSticker(s);
            });
            lastStickerViewport = { w: width, h: height };
        }

        screen._bmPointerMove = onPointerMove;
        screen._bmPointerLeave = onPointerLeave;
        screen._bmPointerUp = onPointerUp;
        screen._bmStickerEls = stickerEls;
        screen.addEventListener('pointermove', onPointerMove);
        screen.addEventListener('pointerleave', onPointerLeave);
        window.addEventListener('pointerup', onPointerUp);
        state.canvasResizeHandler = onViewportResize;
        window.addEventListener('resize', onViewportResize);

        function drawBusinessGrowthStreams() {
            const baseY = height * 0.84;
            const amp = Math.min(48, height * 0.06);

            // Subtle ascending market bar silhouettes along bottom
            const barCount = Math.max(16, Math.floor(width / 54));
            const barSpacing = width / barCount;
            for (let b = 0; b < barCount; b++) {
                const x = b * barSpacing + barSpacing * 0.3;
                const h = 16 + (Math.sin(b * 0.65 + frameT * 0.025) * 0.5 + 0.5) * 44 + (b / barCount) * 28;
                ctx.fillStyle = b % 2 === 0 ? 'rgba(37, 99, 235, 0.045)' : 'rgba(13, 148, 136, 0.045)';
                ctx.fillRect(x, height - h, barSpacing * 0.42, h);
            }

            // Sweeping upward growth curves with travelling data pulses
            const curves = [
                { offset: 0, slope: height * 0.14, speed: 0.016, color: 'rgba(37, 99, 235, 0.14)', fill: 'rgba(37, 99, 235, 0.035)' },
                { offset: 28, slope: height * 0.10, speed: 0.012, color: 'rgba(13, 148, 136, 0.14)', fill: 'rgba(13, 148, 136, 0.03)' },
            ];
            curves.forEach((curve, cIdx) => {
                ctx.beginPath();
                const steps = 28;
                for (let s = 0; s <= steps; s++) {
                    const ratio = s / steps;
                    const x = ratio * width;
                    const y = (baseY + curve.offset) - ratio * curve.slope + Math.sin(ratio * 6.5 - frameT * curve.speed + cIdx) * amp;
                    if (s === 0) ctx.moveTo(x, y);
                    else ctx.lineTo(x, y);
                }
                ctx.strokeStyle = curve.color;
                ctx.lineWidth = 2;
                ctx.stroke();

                ctx.lineTo(width, height);
                ctx.lineTo(0, height);
                ctx.closePath();
                ctx.fillStyle = curve.fill;
                ctx.fill();

                // Moving glowing opportunity packet riding the growth wave
                const pulseRatio = ((frameT * (0.0022 + cIdx * 0.0007)) % 1);
                const px = pulseRatio * width;
                const py = (baseY + curve.offset) - pulseRatio * curve.slope + Math.sin(pulseRatio * 6.5 - frameT * curve.speed + cIdx) * amp;
                ctx.beginPath();
                ctx.arc(px, py, 3.8, 0, Math.PI * 2);
                ctx.fillStyle = cIdx === 0 ? 'rgba(37, 99, 235, 0.55)' : 'rgba(13, 148, 136, 0.55)';
                ctx.fill();
            });
        }

        function drawRisingIdeaIcon(item) {
            ctx.save();
            ctx.translate(item.x, item.y);
            ctx.strokeStyle = `rgba(37, 99, 235, ${item.alpha + 0.08})`;
            ctx.fillStyle = `rgba(255, 255, 255, ${item.alpha * 2.2})`;
            ctx.lineWidth = 1.4;

            const r = item.size;
            ctx.beginPath();
            ctx.arc(0, 0, r, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();

            ctx.beginPath();
            if (item.kind === 'bulb') {
                ctx.arc(0, -1, r * 0.38, 0, Math.PI * 2);
                ctx.moveTo(-r * 0.2, r * 0.45);
                ctx.lineTo(r * 0.2, r * 0.45);
            } else if (item.kind === 'trend') {
                ctx.strokeStyle = `rgba(13, 148, 136, ${item.alpha + 0.14})`;
                ctx.moveTo(-r * 0.45, r * 0.3);
                ctx.lineTo(-r * 0.1, -r * 0.05);
                ctx.lineTo(r * 0.1, r * 0.1);
                ctx.lineTo(r * 0.42, -r * 0.35);
                ctx.moveTo(r * 0.18, -r * 0.35);
                ctx.lineTo(r * 0.42, -r * 0.35);
                ctx.lineTo(r * 0.42, -r * 0.1);
            } else if (item.kind === 'bars') {
                ctx.fillStyle = `rgba(37, 99, 235, ${item.alpha + 0.12})`;
                ctx.fillRect(-r * 0.42, r * 0.05, r * 0.2, r * 0.35);
                ctx.fillRect(-r * 0.1, -r * 0.18, r * 0.2, r * 0.58);
                ctx.fillRect(r * 0.22, -r * 0.38, r * 0.2, r * 0.78);
            } else {
                ctx.moveTo(0, -r * 0.45);
                ctx.lineTo(r * 0.4, 0);
                ctx.lineTo(0, r * 0.45);
                ctx.lineTo(-r * 0.4, 0);
                ctx.closePath();
            }
            ctx.stroke();
            ctx.restore();
        }

        function tick() {
            if (screen.style.display === 'none') {
                stopAuthCanvas();
                return;
            }
            frameT += 1;
            ctx.clearRect(0, 0, width, height);

            drawBusinessGrowthStreams();

            // Rising Business Idea spark bubbles
            for (let i = 0; i < risingIdeas.length; i++) {
                const it = risingIdeas[i];
                it.y -= it.vy;
                it.x += Math.sin(frameT * 0.02 + it.swayPhase) * it.swayAmp;
                if (it.y < -30) {
                    it.y = height + 30;
                    it.x = Math.random() * width;
                }
                drawRisingIdeaIcon(it);
            }

            // Interconnected Opportunity Matrix Constellation
            for (let i = 0; i < nodes.length; i++) {
                const n = nodes[i];
                n.x += n.vx;
                n.y += n.vy;
                if (n.x < 0 || n.x > width) n.vx *= -1;
                if (n.y < 0 || n.y > height) n.vy *= -1;

                if (pointer.active) {
                    const dx = pointer.x - n.x;
                    const dy = pointer.y - n.y;
                    const dist = Math.hypot(dx, dy);
                    if (dist < 185 && dist > 1) {
                        const pull = (1 - dist / 185) * 0.022;
                        n.x += dx * pull;
                        n.y += dy * pull;
                    }
                }

                for (let j = i + 1; j < nodes.length; j++) {
                    const m = nodes[j];
                    const d = Math.hypot(n.x - m.x, n.y - m.y);
                    if (d < 145) {
                        const alpha = (1 - d / 145) * 0.17;
                        ctx.beginPath();
                        ctx.moveTo(n.x, n.y);
                        ctx.lineTo(m.x, m.y);
                        ctx.strokeStyle = n.kind === 1
                            ? `rgba(13, 148, 136, ${alpha})`
                            : (n.kind === 2 ? `rgba(22, 163, 74, ${alpha})` : `rgba(37, 99, 235, ${alpha})`);
                        ctx.lineWidth = 1;
                        ctx.stroke();
                    }
                }

                if (pointer.active) {
                    const dp = Math.hypot(pointer.x - n.x, pointer.y - n.y);
                    if (dp < 175) {
                        ctx.beginPath();
                        ctx.moveTo(n.x, n.y);
                        ctx.lineTo(pointer.x, pointer.y);
                        ctx.strokeStyle = `rgba(37, 99, 235, ${(1 - dp / 175) * 0.25})`;
                        ctx.lineWidth = 1.15;
                        ctx.stroke();
                    }
                }

                const pulse = 1 + 0.22 * Math.sin(frameT * 0.05 + n.pulseOffset);
                ctx.beginPath();
                ctx.arc(n.x, n.y, n.r * pulse, 0, Math.PI * 2);
                ctx.fillStyle = n.kind === 1
                    ? 'rgba(13, 148, 136, 0.36)'
                    : (n.kind === 2 ? 'rgba(22, 163, 74, 0.32)' : 'rgba(37, 99, 235, 0.34)');
                ctx.fill();
            }

            // Full-page roaming physics for interactive Business Matrix stickers
            if (stickers.length && width >= 768) {
                const cardBox = getCardRect();
                const cardPad = 14;
                for (let i = 0; i < stickers.length; i++) {
                    const s = stickers[i];
                    if (s.dragging) continue;

                    // Gentle damping back toward cruising speed after fast drag throws
                    const spd = Math.hypot(s.vx, s.vy);
                    if (spd > 1.05) {
                        s.vx *= 0.96;
                        s.vy *= 0.96;
                    } else if (spd < 0.42) {
                        s.vx *= 1.03;
                        s.vy *= 1.03;
                    }

                    // Organic curve drift around the full page
                    s.x += s.vx + Math.sin(frameT * 0.014 + s.phase) * 0.14;
                    s.y += s.vy + Math.cos(frameT * 0.012 + s.phase) * 0.14;

                    // Cursor breeze nudge when hovering near a sticker
                    if (pointer.active && !activeDrag) {
                        const scx = s.x + s.w * 0.5;
                        const scy = s.y + s.h * 0.5;
                        const pdx = scx - pointer.x;
                        const pdy = scy - pointer.y;
                        const pdist = Math.hypot(pdx, pdy);
                        if (pdist < 115 && pdist > 1) {
                            const push = (1 - pdist / 115) * 0.25;
                            s.vx += (pdx / pdist) * push;
                            s.vy += (pdy / pdist) * push;
                        }
                    }

                    // Soft separation between stickers so labels stay readable
                    for (let j = i + 1; j < stickers.length; j++) {
                        const o = stickers[j];
                        if (o.dragging) continue;
                        const overlapX = Math.min(s.x + s.w, o.x + o.w) - Math.max(s.x, o.x) + 10;
                        const overlapY = Math.min(s.y + s.h, o.y + o.h) - Math.max(s.y, o.y) + 10;
                        if (overlapX > 0 && overlapY > 0) {
                            if (overlapX < overlapY) {
                                const dir = (s.x + s.w * 0.5) < (o.x + o.w * 0.5) ? -1 : 1;
                                s.x += dir * 0.6;
                                o.x -= dir * 0.6;
                                s.vx += dir * 0.04;
                                o.vx -= dir * 0.04;
                            } else {
                                const dir = (s.y + s.h * 0.5) < (o.y + o.h * 0.5) ? -1 : 1;
                                s.y += dir * 0.6;
                                o.y -= dir * 0.6;
                                s.vy += dir * 0.04;
                                o.vy -= dir * 0.04;
                            }
                        }
                    }

                    // Gentle aerodynamic curve around #bm-auth-card without trapping stickers on one half of the page
                    if (cardBox) {
                        const cl = cardBox.left - cardPad;
                        const cr = cardBox.right + cardPad;
                        const ct = cardBox.top - cardPad;
                        const cb = cardBox.bottom + cardPad;
                        if (s.x < cr && s.x + s.w > cl && s.y < cb && s.y + s.h > ct) {
                            const cardMidY = (ct + cb) * 0.5;
                            const stkMidY = s.y + s.h * 0.5;
                            const steerY = stkMidY < cardMidY ? -0.35 : 0.35;
                            s.vy = Math.max(-1.3, Math.min(1.3, s.vy + steerY * 0.08));
                            s.y += steerY;
                        }
                    }

                    clampSticker(s);
                    s.el.style.transform = `translate3d(${s.x.toFixed(1)}px, ${s.y.toFixed(1)}px, 0)`;
                }
            }

            state.canvasAnimId = requestAnimationFrame(tick);
        }

        state.canvasAnimId = requestAnimationFrame(tick);
    }

    function stopAuthCanvas() {
        if (state.canvasAnimId) {
            cancelAnimationFrame(state.canvasAnimId);
            state.canvasAnimId = null;
        }
        const screen = document.getElementById('bm-auth-screen');
        if (screen && screen._bmPointerMove) {
            screen.removeEventListener('pointermove', screen._bmPointerMove);
            screen.removeEventListener('pointerleave', screen._bmPointerLeave);
        }
        if (screen && screen._bmPointerUp) {
            window.removeEventListener('pointerup', screen._bmPointerUp);
        }
        if (screen && screen._bmStickerEls) {
            screen._bmStickerEls.forEach(el => {
                if (el._bmStickerDown) el.removeEventListener('pointerdown', el._bmStickerDown);
                el.classList.remove('is-roaming', 'is-dragging');
                el.style.transform = '';
            });
        }
        if (state.canvasResizeHandler) {
            window.removeEventListener('resize', state.canvasResizeHandler);
            state.canvasResizeHandler = null;
        }
    }

    function bindInteractiveAuthEffects() {
        document.querySelectorAll('#bm-auth-screen .bm-pill-btn-dark, #bm-auth-screen .bm-pill-btn-outline').forEach(btn => {
            btn.addEventListener('pointerdown', e => {
                if (btn.disabled) return;
                const rect = btn.getBoundingClientRect();
                const size = Math.max(rect.width, rect.height);
                const ripple = document.createElement('span');
                ripple.className = 'bm-ripple';
                ripple.style.width = `${size}px`;
                ripple.style.height = `${size}px`;
                ripple.style.left = `${e.clientX - rect.left - size / 2}px`;
                ripple.style.top = `${e.clientY - rect.top - size / 2}px`;
                btn.appendChild(ripple);
                setTimeout(() => ripple.remove(), 600);
            });
        });

        const emailInput = document.getElementById('auth-email-input');
        const emailPill = document.getElementById('bm-email-valid-pill');
        if (emailInput && emailPill) {
            const emailRx = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
            const updateEmailState = (showInvalid) => {
                const v = emailInput.value.trim();
                if (!v) {
                    emailPill.className = 'bm-email-valid-pill';
                } else if (emailRx.test(v)) {
                    emailPill.className = 'bm-email-valid-pill is-valid';
                    emailPill.innerHTML = '<i class="fa-solid fa-check"></i>';
                } else if (showInvalid) {
                    emailPill.className = 'bm-email-valid-pill is-invalid';
                    emailPill.innerHTML = '<i class="fa-solid fa-exclamation"></i>';
                } else {
                    emailPill.className = 'bm-email-valid-pill';
                }
            };
            emailInput.addEventListener('input', () => updateEmailState(false));
            emailInput.addEventListener('blur', () => updateEmailState(true));
        }

        bindOtpWidget('auth-otp-code', 'bm-otp-widget');
        bindOtpWidget('auth-forgot-otp', 'bm-forgot-otp-widget');
        bindPasswordStrength('auth-reg-password', 'auth-reg-confirm', 'reg');
        bindPasswordStrength('auth-forgot-newpw', 'auth-forgot-confirmpw', 'forgot');
    }

    // =========================================================================
    // AUTH SCREEN FLOWS & TIMERS
    // =========================================================================
    function showAuthAlert(msg, type = 'danger') {
        const box = document.getElementById('auth-alert-box');
        if (!box) return;
        if (!msg) {
            box.className = 'alert d-none py-2 px-3 small rounded-3 mb-3';
            box.textContent = '';
            return;
        }
        box.className = `alert alert-${type} bm-auth-alert-anim py-2 px-3 small rounded-3 mb-3`;
        box.textContent = msg;
        if (type === 'danger') {
            triggerCardShake();
        }
    }

    function setAuthStep(stepName) {
        showAuthAlert('');
        const prevRank = STEP_RANK[state.activeStep] || 1;
        const nextRank = STEP_RANK[stepName] || 1;
        const dirClass = nextRank >= prevRank ? 'bm-step-enter-fwd' : 'bm-step-enter-back';
        state.activeStep = stepName;
        updateStepper(nextRank);

        document.querySelectorAll('.auth-step').forEach(el => {
            el.classList.add('d-none');
            el.classList.remove('bm-step-enter-fwd', 'bm-step-enter-back');
        });
        const heading = document.getElementById('auth-heading');
        const sub = document.getElementById('auth-subheading');

        const revealStep = (id) => {
            const el = document.getElementById(id);
            if (!el) return;
            el.classList.remove('d-none');
            void el.offsetWidth;
            el.classList.add(dirClass);
        };

        if (stepName === 'email') {
            revealStep('auth-step-email');
            if (heading) heading.textContent = 'Log in or sign up';
            if (sub) sub.textContent = 'Access verified Indian & Global business ideas, DPR blueprints, and live analytics.';
        } else if (stepName === 'login') {
            revealStep('auth-step-login');
            document.getElementById('auth-login-email-badge').textContent = state.currentEmail;
            if (heading) heading.textContent = 'Enter your password';
            if (sub) sub.textContent = 'Sign in with your password or verify via a one-time email code.';
            setTimeout(() => document.getElementById('auth-login-password')?.focus(), 80);
        } else if (stepName === 'register') {
            revealStep('auth-step-register');
            if (state.currentEmail) {
                document.getElementById('auth-reg-email').value = state.currentEmail;
            }
            if (heading) heading.textContent = 'Create your account';
            if (sub) sub.textContent = 'Sign up with your email and verify ownership using a 6-digit OTP.';
            renderCaptchaSlot('auth-register-captcha-box');
        } else if (stepName === 'otp') {
            revealStep('auth-step-otp');
            document.getElementById('auth-otp-email-badge').textContent = state.currentEmail;
            setOtpWidgetValue('auth-otp-code', 'bm-otp-widget', '');
            if (heading) heading.textContent = 'Check your email';
            if (sub) sub.textContent = 'Enter the 6-digit verification code sent to your email address.';
            setTimeout(() => focusFirstEmptyOtpBox('bm-otp-widget'), 80);
        } else if (stepName === 'forgot') {
            revealStep('auth-step-forgot');
            document.getElementById('forgot-phase-request')?.classList.remove('d-none');
            document.getElementById('forgot-phase-reset')?.classList.add('d-none');
            if (state.currentEmail) {
                document.getElementById('auth-forgot-email').value = state.currentEmail;
            }
            if (heading) heading.textContent = 'Reset your password';
            if (sub) sub.textContent = 'Complete robot verification to receive a password reset OTP.';
            renderCaptchaSlot('auth-forgot-captcha-box');
        }
    }

    function startCountdown(timerKey, seconds, onTick, onDone) {
        if (state[timerKey]) {
            clearInterval(state[timerKey]);
            state[timerKey] = null;
        }
        let rem = Math.max(0, Number(seconds) || 0);
        onTick(rem);
        if (rem <= 0) {
            if (onDone) onDone();
            return;
        }
        state[timerKey] = setInterval(() => {
            rem -= 1;
            onTick(Math.max(0, rem));
            if (rem <= 0) {
                clearInterval(state[timerKey]);
                state[timerKey] = null;
                if (onDone) onDone();
            }
        }, 1000);
    }

    function fmtMmSs(sec) {
        const m = String(Math.floor(sec / 60)).padStart(2, '0');
        const s = String(sec % 60).padStart(2, '0');
        return `${m}:${s}`;
    }

    function beginOtpCooldown(cooldownSec = 60) {
        const resendBtn = document.getElementById('btn-resend-otp');
        startCountdown('otpCooldownTimer', cooldownSec, s => {
            if (!resendBtn) return;
            if (s > 0) {
                resendBtn.disabled = true;
                resendBtn.textContent = `Resend OTP (${s}s)`;
            } else {
                resendBtn.disabled = false;
                resendBtn.textContent = 'Resend OTP';
            }
        });
    }

    function beginOtpTimers(expirySec = 300, cooldownSec = 60) {
        state.otpTotalSeconds = Math.max(1, Number(expirySec) || 300);
        state.otpExpired = false;
        const expEl = document.getElementById('auth-otp-expiry-timer');
        startCountdown('otpExpiryTimer', expirySec, s => {
            if (expEl) {
                expEl.textContent = s > 0 ? fmtMmSs(s) : 'Expired';
                expEl.className = s <= 0 ? 'fw-bold text-danger' : (s <= 60 ? 'fw-bold text-warning' : 'fw-bold text-primary');
            }
            updateOtpRing(s, state.otpTotalSeconds);
        }, () => {
            state.otpExpired = true;
        });
        beginOtpCooldown(cooldownSec);
    }

    function showOtpDeliveryFailedState(message) {
        if (state.otpExpiryTimer) {
            clearInterval(state.otpExpiryTimer);
            state.otpExpiryTimer = null;
        }
        if (state.otpCooldownTimer) {
            clearInterval(state.otpCooldownTimer);
            state.otpCooldownTimer = null;
        }
        state.otpExpired = true;
        const expEl = document.getElementById('auth-otp-expiry-timer');
        if (expEl) {
            expEl.textContent = 'Not sent';
            expEl.className = 'fw-bold text-danger';
        }
        updateOtpRing(0, state.otpTotalSeconds || 300);
        const resendBtn = document.getElementById('btn-resend-otp');
        if (resendBtn) {
            resendBtn.disabled = false;
            resendBtn.textContent = 'Resend OTP';
        }
        showAuthAlert(message || 'Unable to send verification email. Please try again.', 'danger');
    }

    function beginForgotTimers(expirySec = 300, cooldownSec = 60) {
        const expEl = document.getElementById('forgot-otp-timer');
        startCountdown('forgotExpiryTimer', expirySec, s => {
            if (expEl) expEl.textContent = s > 0 ? fmtMmSs(s) : 'Expired';
        });
        const resendBtn = document.getElementById('btn-forgot-resend');
        startCountdown('forgotCooldownTimer', cooldownSec, s => {
            if (!resendBtn) return;
            if (s > 0) {
                resendBtn.disabled = true;
                resendBtn.textContent = `Resend OTP (${s}s)`;
            } else {
                resendBtn.disabled = false;
                resendBtn.textContent = 'Resend OTP';
            }
        });
    }

    function toggleLoginCaptcha(show) {
        const wrap = document.getElementById('auth-login-captcha-wrap');
        if (!wrap) return;
        if (show) {
            wrap.classList.remove('d-none');
            renderCaptchaSlot('auth-login-captcha-box');
        } else {
            wrap.classList.add('d-none');
        }
    }

    // =========================================================================
    // AUTHENTICATED SHELL & RBAC UI ENFORCEMENT
    // =========================================================================
    function getEffectiveSectionScope() {
        const u = state.user;
        if (!u) return 'all';
        if (u.role === 'user') {
            const subSt = String(state.subscription?.status || 'active').toLowerCase();
            if (['suspended', 'inactive', 'expired', 'cancelled'].includes(subSt)) {
                return 'suspended';
            }
            return String(state.subscription?.allowed_section || 'all').toLowerCase() || 'all';
        }
        if (u.role === 'admin') {
            return String(u.assigned_scope || 'all').toLowerCase() || 'all';
        }
        return 'all';
    }

    function isSectionAllowed(sec) {
        const u = state.user;
        if (!u) return true;
        if (sec === 'account') return true;
        const eff = getEffectiveSectionScope();
        if (eff === 'suspended') return false;
        if (sec === 'admin') return hasRole('admin', 'super_admin');
        if (sec === 'superadmin') return hasRole('super_admin');
        if (sec === 'automation') return hasPermission('excel:import') || hasPermission('excel:export');
        if (eff === 'indian') {
            if (sec === 'out_of_india') return false;
        } else if (eff === 'international') {
            if (sec === 'india' || sec === 'gdp') return false;
        }
        return true;
    }

    function applyRoleUiVisibility() {
        const u = state.user;
        if (!u) return;

        const roleDisplay = (u.role === 'super_admin') ? 'SUPER ADMIN' : (u.role === 'admin' ? 'ADMIN' : 'USER');
        const shortRole = (u.role === 'super_admin') ? 'SA' : roleDisplay;
        const setTxt = (id, t) => { const e = document.getElementById(id); if (e) e.textContent = t; };
        const displayName = u.full_name || u.email.split('@')[0];
        setTxt('bm-user-name-label', displayName);
        setTxt('bm-user-role-badge', shortRole);
        setTxt('bm-menu-full-name', u.full_name || 'Business Matrix Member');
        setTxt('bm-menu-email', u.email);
        setTxt('bm-mob-sheet-name', u.full_name || displayName);
        setTxt('bm-mob-sheet-email', u.email);
        setTxt('bm-mob-sheet-role', roleDisplay);
        setTxt('bm-welcome-user-name', `${displayName}!`);
        if (typeof window.bmSyncUserAvatar === 'function') {
            window.bmSyncUserAvatar(u);
        }

        const roleBadge = document.getElementById('bm-user-role-badge');
        if (roleBadge) {
            roleBadge.className = 'badge ' + (
                u.role === 'super_admin' ? 'bg-warning text-dark' : (u.role === 'admin' ? 'bg-info text-dark' : 'bg-light text-dark')
            );
        }

        const isAdmin = hasRole('admin', 'super_admin');
        const isAdminOnly = u.role === 'admin';
        const isSuper = hasRole('super_admin');
        const canExcel = hasPermission('excel:import') || hasPermission('excel:export');

        document.getElementById('sec-btn-automation')?.classList.toggle('d-none', !canExcel);
        document.getElementById('sec-btn-admin')?.classList.toggle('d-none', !isAdminOnly);
        document.getElementById('sec-btn-superadmin')?.classList.toggle('d-none', !isSuper);
        document.getElementById('bm-menu-admin-item')?.classList.toggle('d-none', !isAdmin);
        document.getElementById('bm-menu-superadmin-item')?.classList.toggle('d-none', !isSuper);

        // Enforce Admin assigned_scope in Admin Workspace controls
        const admScope = (u.role === 'admin' ? (u.assigned_scope || 'all') : 'all').toLowerCase();
        ['adm-cat-scope', 'adm-sub-scope'].forEach(selId => {
            const sel = document.getElementById(selId);
            if (!sel) return;
            Array.from(sel.options).forEach(opt => {
                if (admScope === 'indian') {
                    opt.hidden = opt.value !== 'indian';
                    opt.disabled = opt.value !== 'indian';
                } else if (admScope === 'international') {
                    opt.hidden = opt.value !== 'international';
                    opt.disabled = opt.value !== 'international';
                } else {
                    opt.hidden = false;
                    opt.disabled = false;
                }
            });
            if (admScope === 'indian' || admScope === 'international') {
                sel.value = admScope;
            }
        });
        const ideaSrcSel = document.getElementById('adm-ideas-source');
        if (ideaSrcSel) {
            Array.from(ideaSrcSel.options).forEach(opt => {
                if (admScope === 'indian') {
                    opt.hidden = opt.value !== 'indian';
                    opt.disabled = opt.value !== 'indian';
                } else if (admScope === 'international') {
                    opt.hidden = opt.value !== 'international';
                    opt.disabled = opt.value !== 'international';
                } else {
                    opt.hidden = false;
                    opt.disabled = false;
                }
            });
            if (admScope === 'indian' || admScope === 'international') {
                ideaSrcSel.value = admScope;
            }
        }
        const createIdeaCard = document.getElementById('adm-create-idea-card');
        if (createIdeaCard) {
            createIdeaCard.style.display = '';
        }
        const createTargetSel = document.getElementById('adm-idea-target');
        if (createTargetSel) {
            Array.from(createTargetSel.options).forEach(opt => {
                if (admScope === 'indian') {
                    opt.hidden = opt.value !== 'indian';
                    opt.disabled = opt.value !== 'indian';
                } else if (admScope === 'international') {
                    opt.hidden = opt.value !== 'international';
                    opt.disabled = opt.value !== 'international';
                } else {
                    opt.hidden = false;
                    opt.disabled = false;
                }
            });
            if (admScope === 'indian' || admScope === 'international') {
                createTargetSel.value = admScope;
            }
            syncAdminCreateIdeaTarget();
        }
        const scopeBadge = document.getElementById('admin-scope-badge');
        if (scopeBadge) {
            const labelMap = { all: 'All Sections', indian: 'Indian Only', international: 'International Only' };
            scopeBadge.textContent = `Scope: ${labelMap[admScope] || admScope}`;
        }

        const effScopeForExport = getEffectiveSectionScope();
        const canDownloadFilteredExcel = hasPermission('ideas:browse') && effScopeForExport !== 'suspended';
        document.querySelectorAll('a[href*="/export"]').forEach(el => {
            el.style.display = hasPermission('excel:export') ? '' : 'none';
        });
        document.querySelectorAll('#btn-download-india-excel, #btn-download-out-excel').forEach(el => {
            el.style.display = canDownloadFilteredExcel ? '' : 'none';
        });

        // Enforce section access and suspended status across Standard Users & Admins
        const effScope = getEffectiveSectionScope();
        const isSuspended = effScope === 'suspended';
        const lockBanner = document.getElementById('bm-subscription-lock-banner');
        if (lockBanner) {
            lockBanner.classList.toggle('d-none', !isSuspended);
            if (isSuspended) {
                const subSt = String(state.subscription?.status || 'suspended').toUpperCase();
                const msgSpan = document.getElementById('bm-sub-lock-msg');
                if (msgSpan) {
                    msgSpan.textContent = `Your subscription status is ${subSt}. Access to India & Global business ideas is restricted until restored by Super Admin.`;
                }
            }
        }

        const homeBtn = document.getElementById('sec-btn-home');
        const indiaBtn = document.getElementById('sec-btn-india');
        const outBtn = document.getElementById('sec-btn-out');
        const gdpBtn = document.getElementById('sec-btn-gdp');
        const ieBtn = document.getElementById('sec-btn-import-export');
        if (homeBtn) homeBtn.classList.toggle('d-none', isSuspended);
        if (indiaBtn) indiaBtn.classList.toggle('d-none', isSuspended || effScope === 'international');
        if (gdpBtn) gdpBtn.classList.toggle('d-none', isSuspended || effScope === 'international');
        if (ieBtn) ieBtn.classList.toggle('d-none', isSuspended);
        if (outBtn) outBtn.classList.toggle('d-none', isSuspended || effScope === 'indian');

        const activeView = document.querySelector('.page-view:not([style*="display: none"])');
        if (activeView && typeof window.switchSection === 'function') {
            const aid = activeView.id || '';
            if (isSuspended && !aid.startsWith('page_user_')) {
                window.switchSection('account');
                if (typeof window.showPage === 'function') window.showPage('page_user_subscription');
            } else if (effScope === 'indian' && aid.startsWith('page_out')) {
                window.switchSection('india');
            } else if (effScope === 'international' && (/^page[1-6]$/.test(aid) || aid === 'page_india_subcategories' || aid === 'page_gdp')) {
                window.switchSection('out_of_india');
            }
        }
    }

    async function enterAuthenticatedApp(user, animated = false) {
        state.user = user;
        const authScreen = document.getElementById('bm-auth-screen');
        const card = document.getElementById('bm-auth-card');
        const overlay = document.getElementById('bm-auth-success-overlay');

        if (animated && authScreen && authScreen.style.display !== 'none') {
            card?.classList.add('bm-auth-unlocking');
            overlay?.classList.add('is-visible');
            await new Promise(resolve => setTimeout(resolve, 360));
            overlay?.classList.remove('is-visible');
            card?.classList.remove('bm-auth-unlocking');
        }

        stopAuthCanvas();
        if (authScreen) authScreen.style.display = 'none';
        document.getElementById('bm-app-shell').style.display = 'block';
        applyRoleUiVisibility();
        try {
            const me = await apiFetch('/api/auth/me');
            if (me && me.user) state.user = me.user;
            if (me && me.subscription) state.subscription = me.subscription;
            applyRoleUiVisibility();
        } catch (_e) {}
        await loadFavourites(false);
        const effScope = getEffectiveSectionScope();
        if (effScope === 'suspended') {
            openAccountPage('page_user_subscription');
        } else if (typeof window.switchSection === 'function') {
            if (effScope === 'indian') {
                window.switchSection('india');
            } else if (effScope === 'international') {
                window.switchSection('out_of_india');
            } else {
                window.switchSection(document.getElementById('page_home') ? 'home' : 'india');
            }
        }
        if (window.LiveMatrix && typeof window.LiveMatrix.bootAuthenticated === 'function') {
            window.LiveMatrix.bootAuthenticated();
        }
        if (typeof window.reloadGDPFromMySQL === 'function') {
            window.reloadGDPFromMySQL();
        }
        if (typeof window.reloadImportExportModule === 'function') {
            window.reloadImportExportModule();
        }
    }

    function openLoginGate(stepName = 'email', alertMsg = '', alertTone = 'info') {
        const shell = document.getElementById('bm-app-shell');
        const authScreen = document.getElementById('bm-auth-screen');
        if (shell) shell.style.display = 'none';
        if (authScreen) authScreen.style.display = 'flex';
        setAuthStep(stepName);
        if (alertMsg) showAuthAlert(alertMsg, alertTone);
        startAuthCanvas();
        if (stepName === 'email') {
            setTimeout(() => document.getElementById('auth-email-input')?.focus(), 80);
        }
    }

    function enterGuestHomeLanding() {
        if (window.LiveMatrix && typeof window.LiveMatrix.stopLiveSync === 'function') {
            window.LiveMatrix.stopLiveSync();
        }
        state.user = null;
        state.favourites = [];
        state.favMap = new Set();

        const setTxt = (id, t) => { const e = document.getElementById(id); if (e) e.textContent = t; };
        setTxt('bm-user-name-label', 'Sign In');
        setTxt('bm-user-role-badge', 'LOGIN');
        setTxt('bm-welcome-user-name', 'Business Matrix Member!');
        if (typeof window.bmSyncUserAvatar === 'function') {
            window.bmSyncUserAvatar(null);
        }
        const roleBadge = document.getElementById('bm-user-role-badge');
        if (roleBadge) roleBadge.className = 'badge bg-light text-dark';

        document.getElementById('sec-btn-automation')?.classList.add('d-none');
        document.getElementById('sec-btn-admin')?.classList.add('d-none');
        document.getElementById('sec-btn-superadmin')?.classList.add('d-none');
        document.getElementById('bm-menu-admin-item')?.classList.add('d-none');
        document.getElementById('bm-menu-superadmin-item')?.classList.add('d-none');

        stopAuthCanvas();
        const authScreen = document.getElementById('bm-auth-screen');
        if (authScreen) authScreen.style.display = 'none';
        const shell = document.getElementById('bm-app-shell');
        if (shell) shell.style.display = 'block';
        if (typeof window.switchSection === 'function') {
            window.switchSection('home');
        }
    }

    function onUnauthorized() {
        if (window.LiveMatrix && typeof window.LiveMatrix.stopLiveSync === 'function') {
            window.LiveMatrix.stopLiveSync();
        }
        state.user = null;
        state.favourites = [];
        state.favMap = new Set();
        openLoginGate('email');
    }

    async function logout() {
        try {
            await apiFetch('/api/auth/logout', { method: 'POST' });
        } catch (_e) {}
        onUnauthorized();
        showAuthAlert('You have been logged out securely.', 'info');
    }

    // =========================================================================
    // USER FAVOURITES, PROFILE, SUBSCRIPTION
    // =========================================================================
    function isFavourite(section, ideaId) {
        const sec = (section === 'out_of_india' || section === 'international') ? 'international' : 'india';
        return state.favMap.has(`${sec}:${Number(ideaId)}`);
    }

    function syncFavButtonsInDom(section, ideaId, saved) {
        const sec = (section === 'out_of_india' || section === 'international') ? 'international' : 'india';
        document.querySelectorAll(`[data-fav-section="${sec}"][data-fav-id="${Number(ideaId)}"]`).forEach(btn => {
            const isModal = btn.id === 'modal-fav-btn';
            btn.className = isModal
                ? `btn btn-sm ${saved ? 'btn-danger' : 'btn-outline-danger'} align-items-center gap-1`
                : `btn btn-sm ${saved ? 'btn-danger' : 'btn-outline-danger'} bm-fav-toggle`;
            btn.innerHTML = isModal
                ? `<i class="${saved ? 'fa-solid' : 'fa-regular'} fa-heart"></i> <span>${saved ? 'Saved' : 'Save Favourite'}</span>`
                : `<i class="${saved ? 'fa-solid' : 'fa-regular'} fa-heart"></i>`;
            btn.title = saved ? 'Remove Favourite' : 'Save Favourite';
        });
    }

    async function loadFavourites(renderTable = true) {
        if (!state.user) return;
        try {
            const res = await apiFetch('/api/user/favourites');
            state.favourites = res.favourites || [];
            state.favMap = new Set(state.favourites.map(f => `${f.section}:${Number(f.idea_id)}`));
            if (renderTable) renderFavouritesTable();
        } catch (_e) {}
    }

    function renderFavouritesTable() {
        const tbody = document.getElementById('user-favourites-tbody');
        if (!tbody) return;
        if (!state.favourites.length) {
            tbody.innerHTML = '<tr><td colspan="6" class="text-center text-muted py-4">No favourites saved yet. Click the heart icon on any Indian or Global business idea to save it here.</td></tr>';
            return;
        }
        tbody.innerHTML = state.favourites.map(f => {
            const isIntl = f.section === 'international';
            const viewFn = isIntl
                ? `window.LiveMatrix.openIntlIdeaModal(${Number(f.idea_id)})`
                : `window.LiveMatrix.openIndiaIdeaModal(${Number(f.idea_id)})`;
            return `<tr>
                <td><span class="badge ${isIntl ? 'bg-info-subtle text-info' : 'bg-success-subtle text-success'}">${isIntl ? 'Outside India' : 'India'}</span></td>
                <td class="fw-semibold">${esc(f.business_name || `Idea #${f.idea_id}`)}</td>
                <td><div>${esc(f.category)}</div><div class="small text-muted">${esc(f.subcategory)}</div></td>
                <td><span class="inv-pill">${esc(f.investment_required || 'N/A')}</span></td>
                <td class="small text-muted">${esc(f.created_at || '')}</td>
                <td>
                    <div class="d-flex gap-1">
                        <button class="btn btn-sm btn-outline-primary" onclick="${viewFn}">View</button>
                        <button class="btn btn-sm btn-outline-danger" onclick="window.AuthPortal.toggleFavourite('${esc(f.section)}', ${Number(f.idea_id)})"><i class="fa-solid fa-trash"></i></button>
                    </div>
                </td>
            </tr>`;
        }).join('');
    }

    async function toggleFavourite(section, ideaId, btnEl) {
        const sec = (section === 'out_of_india' || section === 'international') ? 'international' : 'india';
        const key = `${sec}:${Number(ideaId)}`;
        try {
            if (state.favMap.has(key)) {
                await apiFetch(`/api/user/favourites/${sec}/${Number(ideaId)}`, { method: 'DELETE' });
                state.favMap.delete(key);
                state.favourites = state.favourites.filter(f => !(f.section === sec && Number(f.idea_id) === Number(ideaId)));
                syncFavButtonsInDom(sec, ideaId, false);
            } else {
                const payload = {
                    section: sec,
                    idea_id: Number(ideaId),
                    business_name: btnEl?.dataset?.bname || '',
                    category: btnEl?.dataset?.cat || '',
                    subcategory: btnEl?.dataset?.sub || '',
                    investment_required: btnEl?.dataset?.inv || '',
                };
                await apiFetch('/api/user/favourites', { method: 'POST', body: JSON.stringify(payload) });
                state.favMap.add(key);
                await loadFavourites(false);
                syncFavButtonsInDom(sec, ideaId, true);
            }
            const favPage = document.getElementById('page_user_favourites');
            if (favPage && favPage.style.display !== 'none') renderFavouritesTable();
        } catch (err) {
            alert(err.message);
        }
    }

    async function loadProfileAndActivity() {
        try {
            const [profRes, actRes] = await Promise.all([
                apiFetch('/api/user/profile'),
                apiFetch('/api/user/activity?limit=40'),
            ]);
            const p = profRes.profile || state.user;
            if (p) {
                document.getElementById('prof-email').value = p.email || '';
                document.getElementById('prof-role').value = p.role_display_name || p.role || '';
                document.getElementById('prof-fullname').value = p.full_name || '';
                document.getElementById('prof-company').value = p.company_name || '';
                document.getElementById('prof-title').value = p.job_title || '';
                document.getElementById('prof-bio').value = p.bio || '';
            }
            const tbody = document.getElementById('user-activity-tbody');
            const logs = actRes.logs || [];
            if (tbody) {
                tbody.innerHTML = logs.length
                    ? logs.map(l => `<tr>
                        <td class="fw-semibold">${esc(l.action)}</td>
                        <td><span class="badge ${l.status === 'SUCCESS' ? 'bg-success-subtle text-success' : 'bg-danger-subtle text-danger'}">${esc(l.status)}</span></td>
                        <td class="small">${esc(l.details || '')}</td>
                        <td class="small text-muted">${esc(l.ip_address || '')}</td>
                        <td class="small text-muted">${esc(l.created_at || '')}</td>
                    </tr>`).join('')
                    : '<tr><td colspan="5" class="text-center text-muted py-3">No activity recorded yet.</td></tr>';
            }
        } catch (_e) {}
    }

    function showLiveUpdateToast(message, tone = 'info') {
        const shell = document.getElementById('bm-app-shell');
        if (!shell || shell.style.display === 'none') return;
        let toast = document.getElementById('bm-live-user-toast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'bm-live-user-toast';
            toast.style.cssText = 'position:fixed; bottom:24px; right:24px; z-index:1090; max-width:360px;';
            document.body.appendChild(toast);
        }
        toast.innerHTML = `<div class="alert alert-${esc(tone)} shadow-lg border d-flex align-items-center gap-2 py-2 px-3 mb-0 small fw-semibold"><i class="fa-solid fa-bolt"></i><span>${esc(message)}</span></div>`;
        clearTimeout(toast._hideTimer);
        toast._hideTimer = setTimeout(() => {
            if (toast) toast.innerHTML = '';
        }, 5000);
    }

    async function withRefreshSpinner(btnEl, fn) {
        if (!btnEl || !(btnEl instanceof HTMLElement)) {
            return await fn();
        }
        const origHtml = btnEl.innerHTML;
        btnEl.disabled = true;
        btnEl.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status"></span>Refreshing...';
        try {
            return await fn();
        } finally {
            btnEl.disabled = false;
            btnEl.innerHTML = origHtml;
        }
    }

    function formatUtcToLocal(dtStr) {
        if (!dtStr) return 'Never';
        const raw = String(dtStr).trim();
        const iso = raw.includes('T') ? raw : raw.replace(' ', 'T');
        const withTz = /([zZ]|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`;
        const d = new Date(withTz);
        if (Number.isNaN(d.getTime())) return raw;
        return d.toLocaleString(undefined, {
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
            hour12: true,
        });
    }

    function formatUserStatusBadge(u) {
        if (!u.is_active) {
            return '<span class="badge bg-danger-subtle text-danger">Disabled</span>';
        }
        if (!u.is_email_verified) {
            return '<span class="badge bg-warning-subtle text-warning">Pending Verification</span>';
        }
        return '<span class="badge bg-primary-subtle text-primary">Active</span>';
    }

    async function loadSubscription() {
        const container = document.getElementById('user-subscription-cards');
        if (!container) return;
        try {
            const res = await apiFetch('/api/user/subscription');
            const sub = res.subscription || {};
            state.subscription = sub;
            const allowedScale = sub.allowed_scale || 'All';
            const allowedSecRaw = String(sub.allowed_section || 'all').toLowerCase();
            const allowedSecLabel = allowedSecRaw === 'indian' ? 'India Only' : (allowedSecRaw === 'international' ? 'Global Only' : 'All (India & Global)');
            const maxIdeas = Number(sub.max_ideas || 0);
            const ideasLabel = maxIdeas > 0 ? `${maxIdeas.toLocaleString()} Ideas` : 'Unlimited Ideas';
            container.innerHTML = `
                <div class="col-md-3"><div class="dash-card h-100"><div class="kpi-title">Current Plan &amp; Section</div><div class="fs-5 fw-bold text-primary">${esc(sub.plan_name || 'Free Explorer')}</div><div class="kpi-sub text-uppercase">${esc(sub.plan_tier || 'free')} tier &bull; ${esc(allowedSecLabel)}</div></div></div>
                <div class="col-md-3"><div class="dash-card h-100"><div class="kpi-title">Status &amp; Billing</div><div class="fs-4 fw-bold text-success text-capitalize">${esc(sub.status || 'active')}</div><div class="kpi-sub">₹${Number(sub.price_inr || 0)} / ${esc(sub.billing_cycle || 'monthly')}</div></div></div>
                <div class="col-md-3"><div class="dash-card h-100"><div class="kpi-title">Allowed Scale</div><div class="fs-4 fw-bold text-info">${esc(allowedScale === 'All' ? 'All Scales' : allowedScale)}</div><div class="kpi-sub">Managed by Super Admin</div></div></div>
                <div class="col-md-3"><div class="dash-card h-100"><div class="kpi-title">Manage Ideas Quota</div><div class="fs-4 fw-bold text-warning">${esc(ideasLabel)}</div><div class="kpi-sub">Expires: ${esc(sub.expires_at || 'No expiration')}</div></div></div>
            `;
        } catch (err) {
            container.innerHTML = `<div class="col-12"><div class="alert alert-danger">${esc(err.message)}</div></div>`;
        }
    }

    function openAccountPage(pageId) {
        if (typeof window.switchSection === 'function') {
            window.switchSection('account');
        }
        if (typeof window.showPage === 'function') {
            window.showPage(pageId);
        }
    }

    // =========================================================================
    // ADMIN CONSOLE
    // =========================================================================
    async function loadAdminTaxonomy(btnEl) {
        return withRefreshSpinner(btnEl, async () => {
            const tbody = document.getElementById('adm-cats-tbody');
            if (!tbody) return;
            try {
                const res = await apiFetch('/api/categories');
                const admScope = (state.user?.role === 'admin' ? (state.user.assigned_scope || 'all') : 'all').toLowerCase();
                let cats = res.categories || [];
                if (admScope === 'indian' || admScope === 'international') {
                    cats = cats.filter(c => {
                        const sc = String(c.source_scope || 'indian').toLowerCase();
                        return sc === admScope || sc === 'shared';
                    });
                }
                tbody.innerHTML = cats.slice(0, 120).map(c => `<tr>
                    <td>#${Number(c.id)}</td>
                    <td class="fw-semibold">${esc(c.category || c.name)}</td>
                    <td>${esc(c.economic_sector || '')}</td>
                    <td><span class="badge bg-secondary-subtle text-dark">${esc(c.source_scope || 'indian')}</span></td>
                    <td><button class="btn btn-sm btn-outline-danger py-0 px-2" onclick="window.AuthPortal.deleteCategory(${Number(c.id)})">Delete</button></td>
                </tr>`).join('') || '<tr><td colspan="5" class="text-center text-muted py-3">No categories found for your scope.</td></tr>';
            } catch (err) {
                tbody.innerHTML = `<tr><td colspan="5" class="text-danger">${esc(err.message)}</td></tr>`;
            }
        });
    }

    function syncAdminCreateIdeaTarget() {
        const target = document.getElementById('adm-idea-target')?.value || 'indian';
        const countryWrap = document.getElementById('adm-idea-country-wrap');
        const heading = document.getElementById('adm-create-idea-heading');
        if (countryWrap) {
            countryWrap.style.display = target === 'international' ? 'block' : 'none';
        }
        if (heading) {
            heading.textContent = target === 'international' ? 'Add Global Business Idea' : 'Add Indian Business Idea';
        }
    }

    async function loadAdminIdeas(btnEl) {
        return withRefreshSpinner(btnEl, async () => {
            const tbody = document.getElementById('adm-ideas-tbody');
            if (!tbody) return;
            const admScope = (state.user?.role === 'admin' ? (state.user.assigned_scope || 'all') : 'all').toLowerCase();
            const srcEl = document.getElementById('adm-ideas-source');
            const src = (admScope === 'international' || (admScope === 'all' && srcEl?.value === 'international')) ? 'international' : 'indian';
            if (srcEl && srcEl.value !== src) srcEl.value = src;
            try {
                if (src === 'international') {
                    const res = await apiFetch('/api/international/ideas?approval_status=All&limit=50');
                    tbody.innerHTML = (res.items || []).map(it => `<tr>
                        <td>#${Number(it.id)}</td>
                        <td class="fw-semibold">${esc(it.business_name || it.subcategory)}</td>
                        <td>${esc(it.category)} <span class="badge bg-info-subtle text-info">Global</span></td>
                        <td><span class="badge ${it.approval_status === 'Approved' ? 'bg-success-subtle text-success' : 'bg-warning-subtle text-warning'}">${esc(it.approval_status || 'Approved')}</span></td>
                        <td class="d-flex gap-1">
                            <button class="btn btn-sm btn-outline-primary py-0 px-2 bm-no-print" onclick="window.LiveMatrix && window.LiveMatrix.openIntlIdeaModal(${Number(it.id)})">View / Print</button>
                            <button class="btn btn-sm btn-outline-success py-0 px-2 bm-no-print" onclick="window.AuthPortal.setIntlIdeaApproval(${Number(it.id)}, 'Approved')">Approve</button>
                            <button class="btn btn-sm btn-outline-danger py-0 px-2 bm-no-print" onclick="window.AuthPortal.deleteIntlIdea(${Number(it.id)})">Delete</button>
                        </td>
                    </tr>`).join('') || '<tr><td colspan="5" class="text-center text-muted py-3">No international ideas found.</td></tr>';
                } else {
                    const res = await apiFetch('/api/business-ideas?approval_status=All&limit=50');
                    tbody.innerHTML = (res.items || []).map(it => `<tr>
                        <td>#${Number(it.id)}</td>
                        <td class="fw-semibold">${esc(it.business_name || it.subcategory)}</td>
                        <td>${esc(it.category)}</td>
                        <td><span class="badge ${it.approval_status === 'Approved' ? 'bg-success-subtle text-success' : 'bg-warning-subtle text-warning'}">${esc(it.approval_status)}</span></td>
                        <td class="d-flex gap-1">
                            <button class="btn btn-sm btn-outline-primary py-0 px-2 bm-no-print" onclick="window.LiveMatrix && window.LiveMatrix.openIndiaIdeaModal(${Number(it.id)})">View / Print</button>
                            <button class="btn btn-sm btn-outline-success py-0 px-2 bm-no-print" onclick="window.AuthPortal.setIdeaApproval(${Number(it.id)}, 'Approved')">Approve</button>
                            <button class="btn btn-sm btn-outline-danger py-0 px-2 bm-no-print" onclick="window.AuthPortal.deleteIndiaIdea(${Number(it.id)})">Delete</button>
                        </td>
                    </tr>`).join('') || '<tr><td colspan="5" class="text-center text-muted py-3">No Indian ideas found.</td></tr>';
                }
            } catch (err) {
                tbody.innerHTML = `<tr><td colspan="5" class="text-danger">${esc(err.message)}</td></tr>`;
            }
        });
    }

    async function loadAdminUsers(btnEl) {
        return withRefreshSpinner(btnEl, async () => {
            const tbody = document.getElementById('adm-users-tbody');
            if (!tbody) return;
            const q = document.getElementById('adm-users-search')?.value || '';
            try {
                const res = await apiFetch(`/api/admin/users?search=${encodeURIComponent(q)}`);
                tbody.innerHTML = (res.users || []).map(u => `<tr>
                    <td>#${Number(u.id)}</td>
                    <td>${esc(u.email)}</td>
                    <td>${esc(u.full_name)}</td>
                    <td>${u.is_email_verified ? '<span class="badge bg-success-subtle text-success">Verified</span>' : '<span class="badge bg-warning-subtle text-warning">Pending</span>'}</td>
                    <td>${formatUserStatusBadge(u)}</td>
                    <td>
                        <div class="d-flex gap-1 flex-wrap">
                            ${!u.is_email_verified ? `<button class="btn btn-sm btn-outline-success py-0 px-2" onclick="window.AuthPortal.verifyAdminUser(${Number(u.id)}, true)">Verify</button>` : ''}
                            <button class="btn btn-sm btn-outline-secondary py-0 px-2" onclick="window.AuthPortal.toggleAdminUserActive(${Number(u.id)}, ${!u.is_active})">${u.is_active ? 'Deactivate' : 'Activate'}</button>
                        </div>
                    </td>
                </tr>`).join('') || '<tr><td colspan="6" class="text-center text-muted py-3">No permitted users found.</td></tr>';
            } catch (err) {
                tbody.innerHTML = `<tr><td colspan="6" class="text-danger">${esc(err.message)}</td></tr>`;
            }
        });
    }

    function syncAdminAutoCountryVisibility() {
        const selected = document.querySelector('input[name="adm-auto-section"]:checked')?.value || 'india';
        const wrap = document.getElementById('adm-auto-country-wrap');
        if (wrap) {
            wrap.style.display = selected === 'international' ? 'block' : 'none';
        }
    }

    function applyAdminAutoScopeLocks(scope) {
        const sc = String(scope || (state.user?.role === 'admin' ? state.user.assigned_scope : 'all') || 'all').toLowerCase();
        const optInd = document.getElementById('adm-auto-opt-india');
        const optGlb = document.getElementById('adm-auto-opt-global');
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
        syncAdminAutoCountryVisibility();
    }

    async function loadAdminExcelSummary(btnEl) {
        return withRefreshSpinner(btnEl, async () => {
            const box = document.getElementById('adm-excel-auto-summary');
            const tbody = document.getElementById('adm-auto-jobs-tbody');
            if (!box && !tbody) return;
            try {
                const [st, rowsRes] = await Promise.all([
                    apiFetch('/api/automation/status'),
                    apiFetch('/api/automation/rows?limit=15').catch(() => ({ rows: [] })),
                ]);
                const batch = st.batch || {};
                const summ = st.summary || {};
                applyAdminAutoScopeLocks(st.assigned_scope || state.user?.assigned_scope || 'all');
                if (box) {
                    box.innerHTML = `Mode: <span class="badge bg-success-subtle text-success">Direct DB + AI Research</span> &bull; Engine: <span class="badge bg-info-subtle text-info">${esc(batch.state || 'IDLE')}</span> &bull; Jobs: <strong>${Number(summ.total_rows || 0)}</strong> (India: <strong>${Number(summ.india_jobs || 0)}</strong>, Global: <strong>${Number(summ.global_jobs || 0)}</strong>)`;
                }
                if (tbody) {
                    const jobs = rowsRes.rows || [];
                    if (!jobs.length) {
                        tbody.innerHTML = '<tr><td colspan="4" class="text-center text-muted py-3">No automation jobs queued yet in this session.</td></tr>';
                    } else {
                        tbody.innerHTML = jobs.map(j => {
                            const stLow = String(j.status || '').toLowerCase();
                            const badgeCls = stLow === 'completed'
                                ? 'bg-success-subtle text-success'
                                : (stLow === 'running'
                                    ? 'bg-primary-subtle text-primary'
                                    : (stLow === 'failed' ? 'bg-danger-subtle text-danger' : 'bg-warning-subtle text-warning'));
                            const secCls = j.section === 'international' ? 'bg-success-subtle text-success' : 'bg-primary-subtle text-primary';
                            return `<tr>
                                <td><span class="badge ${secCls}">${esc(j.section_label || (j.section === 'international' ? 'Global Ideas' : 'India Ideas'))}</span></td>
                                <td class="fw-semibold">${esc(j.category)}</td>
                                <td>${esc(j.subcategory)}</td>
                                <td><span class="badge ${badgeCls}">${esc(j.status)}</span> <span class="text-muted">${esc(j.business_name || j.message || '')}</span></td>
                            </tr>`;
                        }).join('');
                    }
                }
                if (String(batch.state || '').toUpperCase() === 'RUNNING') {
                    if (!state.admAutoPollTimer) {
                        state.admAutoPollTimer = setInterval(() => {
                            const admPage = document.getElementById('page_admin_console');
                            if (!admPage || admPage.style.display === 'none') {
                                clearInterval(state.admAutoPollTimer);
                                state.admAutoPollTimer = null;
                                return;
                            }
                            loadAdminExcelSummary();
                        }, 2000);
                    }
                } else if (state.admAutoPollTimer) {
                    clearInterval(state.admAutoPollTimer);
                    state.admAutoPollTimer = null;
                }
            } catch (err) {
                if (box) box.innerHTML = `<span class="text-danger">${esc(err.message)}</span>`;
            }
        });
    }

    async function loadAdminAnalytics(btnEl) {
        return withRefreshSpinner(btnEl, async () => {
            const box = document.getElementById('adm-analytics-cards');
            if (!box) return;
            try {
                const res = await apiFetch('/api/admin/analytics');
                const ind = res.india_dashboard || {};
                const intl = res.international_dashboard || {};
                const scope = String(res.assigned_scope || 'all').toLowerCase();
                const cards = [];
                if (scope === 'all' || scope === 'indian') {
                    cards.push(`<div class="col-md-3"><div class="dash-card"><div class="kpi-title">Indian Ideas</div><div class="fs-4 fw-bold text-primary">${Number(ind.total_business_ideas || 0).toLocaleString()}</div><div class="kpi-sub">Approved: ${Number(ind.approved_ideas || 0).toLocaleString()}</div></div></div>`);
                }
                if (scope === 'all' || scope === 'international') {
                    cards.push(`<div class="col-md-3"><div class="dash-card"><div class="kpi-title">International Ideas</div><div class="fs-4 fw-bold text-success">${Number(intl.total_international_ideas || 0).toLocaleString()}</div><div class="kpi-sub">Countries: ${Number(intl.total_countries || 0)}</div></div></div>`);
                }
                cards.push(`<div class="col-md-3"><div class="dash-card"><div class="kpi-title">${scope === 'international' ? 'Global Categories / Subcats' : 'Categories / Subcats'}</div><div class="fs-4 fw-bold">${scope === 'international' ? `${Number(intl.total_categories || 0)} / ${Number(intl.total_subcategories || 0)}` : `${Number(ind.total_categories || 0)} / ${Number(ind.total_subcategories || 0)}`}</div></div></div>`);
                cards.push(`<div class="col-md-3"><div class="dash-card"><div class="kpi-title">Assigned Scope</div><div class="fs-4 fw-bold text-info text-uppercase">${esc(scope)}</div></div></div>`);
                box.innerHTML = cards.join('');
            } catch (err) {
                box.innerHTML = `<div class="col-12"><div class="alert alert-danger py-2 small">${esc(err.message)}</div></div>`;
            }
        });
    }

    async function loadAdminConsole() {
        if (!hasRole('admin', 'super_admin')) return;
        applyRoleUiVisibility();
        await Promise.allSettled([loadAdminIdeas(), loadAdminUsers(), loadAdminAnalytics(), loadAdminExcelSummary()]);
    }

    // =========================================================================
    // SUPER ADMIN CONSOLE
    // =========================================================================
    function syncSubFormFromSelectedUser() {
        const sel = document.getElementById('sa-sub-userid');
        if (!sel) return;
        const uid = Number(sel.value || 0);
        const userObj = state.saUsersCache.find(u => Number(u.id) === uid);
        const sub = userObj?.subscription || {};
        const tierEl = document.getElementById('sa-sub-tier');
        const statusEl = document.getElementById('sa-sub-status');
        const sectionEl = document.getElementById('sa-sub-section');
        const scaleEl = document.getElementById('sa-sub-scale');
        const maxIdeasEl = document.getElementById('sa-sub-maxideas');
        const customEl = document.getElementById('sa-sub-maxideas-custom');
        if (tierEl) tierEl.value = String(sub.plan_tier || 'free').toLowerCase();
        if (statusEl) statusEl.value = String(sub.status || 'active').toLowerCase();
        if (sectionEl) {
            const secNorm = String(sub.allowed_section || 'all').toLowerCase();
            sectionEl.value = (secNorm === 'indian' || secNorm === 'international') ? secNorm : 'all';
        }
        if (scaleEl) {
            const scRaw = String(sub.allowed_scale || 'All').trim();
            const matchOpt = Array.from(scaleEl.options).find(o => o.value.toLowerCase() === scRaw.toLowerCase());
            scaleEl.value = matchOpt ? matchOpt.value : 'All';
        }
        if (maxIdeasEl) {
            const valStr = String(Number(sub.max_ideas || 0));
            const hasOpt = Array.from(maxIdeasEl.options).some(o => o.value === valStr);
            if (hasOpt) {
                maxIdeasEl.value = valStr;
                customEl?.classList.add('d-none');
            } else {
                maxIdeasEl.value = 'custom';
                if (customEl) {
                    customEl.classList.remove('d-none');
                    customEl.value = valStr;
                }
            }
        }
        state.saSelectedCategories = Array.isArray(sub.allowed_categories) ? [...sub.allowed_categories] : [];
        state.saSelectedSubcategories = Array.isArray(sub.allowed_subcategories) ? [...sub.allowed_subcategories] : [];
        state.saManualSubcatMode = false;
        renderSaCategoryPicker();
        renderSaSpecificSubcategories();
        loadSuperAdminSubscriptionTaxonomy();
    }

    function updateSaCategoryButtonLabel() {
        const lbl = document.getElementById('sa-sub-cat-btn-label');
        const summaryEl = document.getElementById('sa-sub-cat-picked-summary');
        const chipsEl = document.getElementById('sa-sub-cat-chips');
        const n = state.saSelectedCategories.length;
        if (lbl) {
            if (!n) {
                lbl.textContent = 'All Categories';
            } else if (n === 1) {
                lbl.textContent = state.saSelectedCategories[0];
            } else {
                lbl.textContent = `${n} Categories Selected (${state.saSelectedCategories.slice(0, 2).join(', ')}${n > 2 ? ', ...' : ''})`;
            }
        }
        if (summaryEl) {
            summaryEl.textContent = n > 0
                ? `Multi-Select: ${n} chosen`
                : 'Multi-Select Categories (All)';
        }
        if (chipsEl) {
            if (!n) {
                chipsEl.classList.add('d-none');
                chipsEl.innerHTML = '';
            } else {
                chipsEl.classList.remove('d-none');
                chipsEl.innerHTML = `<div class="d-flex flex-wrap align-items-center gap-1">
                    <span class="small text-muted me-1">Selected Categories (${n}):</span>
                    ${state.saSelectedCategories.map(cat => `<span class="badge bg-primary-subtle text-primary border border-primary-subtle d-inline-flex align-items-center gap-1 py-1 px-2">${esc(cat)}<button type="button" class="btn-close sa-cat-chip-rm" style="font-size:0.55rem;" data-cat="${esc(cat)}" aria-label="Remove"></button></span>`).join('')}
                </div>`;
                chipsEl.querySelectorAll('.sa-cat-chip-rm').forEach(btn => {
                    btn.addEventListener('click', () => {
                        const target = String(btn.dataset.cat || '').toLowerCase();
                        state.saSelectedCategories = state.saSelectedCategories.filter(x => x.toLowerCase() !== target);
                        renderSaCategoryPicker();
                        renderSaSpecificSubcategories();
                    });
                });
            }
        }
    }

    function getMergedTaxonomyForForm() {
        const tax = state.saTaxonomyCache || {
            india_categories: [],
            international_categories: [],
            india_subcategories: [],
            international_subcategories: [],
        };
        const sec = String(document.getElementById('sa-sub-section')?.value || 'all').toLowerCase();
        const catMap = new Map();
        const addCat = (name, cnt) => {
            const clean = String(name || '').trim();
            if (!clean) return;
            const k = clean.toLowerCase();
            if (!catMap.has(k)) catMap.set(k, { name: clean, count: 0 });
            catMap.get(k).count += Number(cnt || 0);
        };
        if (sec === 'all' || sec === 'indian') {
            (tax.india_categories || []).forEach(c => addCat(c.category || c.name, c.total_ideas || c.business_ideas_count || 0));
        }
        if (sec === 'all' || sec === 'international') {
            (tax.international_categories || []).forEach(c => addCat(c.category || c.name, c.international_ideas_count || c.total_ideas || 0));
        }
        const categories = Array.from(catMap.values()).sort((a, b) => a.name.localeCompare(b.name));

        const selectedCatSet = new Set(state.saSelectedCategories.map(c => c.toLowerCase()));
        const subMap = new Map();
        const addSub = (row, secName) => {
            const cat = String(row.category || '').trim();
            const sub = String(row.subcategory || '').trim();
            if (!cat || !sub) return;
            if (selectedCatSet.size && !selectedCatSet.has(cat.toLowerCase())) return;
            const k = `${secName}::${cat.toLowerCase()}::${sub.toLowerCase()}`;
            if (!subMap.has(k)) {
                subMap.set(k, {
                    section: secName,
                    category: cat,
                    subcategory: sub,
                    count: Number(row.total_ideas || row.international_ideas_count || 0),
                });
            }
        };
        if (sec === 'all' || sec === 'indian') {
            (tax.india_subcategories || []).forEach(s => addSub(s, 'india'));
        }
        if (sec === 'all' || sec === 'international') {
            (tax.international_subcategories || []).forEach(s => addSub(s, 'international'));
        }
        const subcategories = Array.from(subMap.values()).sort((a, b) =>
            a.category.localeCompare(b.category) || a.subcategory.localeCompare(b.subcategory)
        );
        return { categories, subcategories };
    }

    function renderSaCategoryPicker() {
        updateSaCategoryButtonLabel();
        const listEl = document.getElementById('sa-sub-cat-list');
        if (!listEl) return;
        const { categories } = getMergedTaxonomyForForm();
        const q = String(document.getElementById('sa-sub-cat-search')?.value || '').trim().toLowerCase();
        const selectedSet = new Set(state.saSelectedCategories.map(c => c.toLowerCase()));
        const filtered = q ? categories.filter(c => c.name.toLowerCase().includes(q)) : categories;
        if (!filtered.length) {
            listEl.innerHTML = '<div class="text-muted py-2 text-center">No matching categories found.</div>';
            return;
        }
        listEl.innerHTML = filtered.map((c, idx) => {
            const checked = selectedSet.has(c.name.toLowerCase()) ? 'checked' : '';
            return `<label class="d-flex align-items-center justify-content-between py-1 px-1 rounded cursor-pointer" style="cursor:pointer;">
                <span class="d-flex align-items-center gap-2 text-truncate me-2">
                    <input type="checkbox" class="form-check-input m-0 sa-cat-chk" value="${esc(c.name)}" id="sa-cat-chk-${idx}" ${checked}>
                    <span class="text-truncate">${esc(c.name)}</span>
                </span>
                <span class="badge bg-secondary-subtle text-secondary">${Number(c.count || 0)}</span>
            </label>`;
        }).join('');
        listEl.querySelectorAll('.sa-cat-chk').forEach(chk => {
            chk.addEventListener('change', () => {
                const name = chk.value;
                const key = name.toLowerCase();
                if (chk.checked) {
                    if (!state.saSelectedCategories.some(x => x.toLowerCase() === key)) {
                        state.saSelectedCategories.push(name);
                    }
                } else {
                    state.saSelectedCategories = state.saSelectedCategories.filter(x => x.toLowerCase() !== key);
                }
                updateSaCategoryButtonLabel();
                renderSaSpecificSubcategories();
            });
        });
    }

    function renderSaSpecificSubcategories() {
        const badgeEl = document.getElementById('sa-sub-specific-mode-badge');
        const cntEl = document.getElementById('sa-sub-specific-count-label');
        const listEl = document.getElementById('sa-sub-specific-list');
        if (badgeEl) {
            badgeEl.textContent = state.saManualSubcatMode
                ? 'Mode: Specific Subcategories Selected'
                : 'Mode: Auto Top N Subcategories';
            badgeEl.className = state.saManualSubcatMode ? 'me-2 text-info' : 'me-2 text-muted';
        }
        const selectedKeys = new Set(
            state.saSelectedSubcategories.map(s => `${String(s.section || '').toLowerCase()}::${String(s.category || '').toLowerCase()}::${String(s.subcategory || '').toLowerCase()}`)
        );
        if (cntEl) {
            cntEl.textContent = state.saSelectedSubcategories.length
                ? `(${state.saSelectedSubcategories.length} assigned)`
                : '';
        }
        if (!listEl) return;
        const { subcategories } = getMergedTaxonomyForForm();
        const q = String(document.getElementById('sa-sub-specific-search')?.value || '').trim().toLowerCase();
        const filtered = (q
            ? subcategories.filter(s => s.subcategory.toLowerCase().includes(q) || s.category.toLowerCase().includes(q))
            : subcategories
        ).slice(0, 250);
        if (!filtered.length) {
            listEl.innerHTML = '<div class="col-12 text-muted py-2 text-center">No subcategories match the current filters.</div>';
            return;
        }
        listEl.innerHTML = filtered.map(s => {
            const fullKey = `${s.section}::${s.category.toLowerCase()}::${s.subcategory.toLowerCase()}`;
            const noSecKey = `::${s.category.toLowerCase()}::${s.subcategory.toLowerCase()}`;
            const isChecked = selectedKeys.has(fullKey) || selectedKeys.has(noSecKey);
            const secTag = s.section === 'international' ? 'Global' : 'India';
            return `<div class="col-md-4 col-sm-6">
                <label class="d-flex align-items-center justify-content-between gap-1 px-2 py-1 rounded border small" style="cursor:pointer;">
                    <span class="d-flex align-items-center gap-1 text-truncate">
                        <input type="checkbox" class="form-check-input m-0 sa-spec-sub-chk" data-sec="${esc(s.section)}" data-cat="${esc(s.category)}" data-sub="${esc(s.subcategory)}" ${isChecked ? 'checked' : ''}>
                        <span class="text-truncate" title="${esc(s.category)} — ${esc(s.subcategory)}">${esc(s.subcategory)}</span>
                    </span>
                    <span class="text-muted flex-shrink-0" style="font-size:0.7rem;">${esc(secTag)} • ${Number(s.count || 0)}</span>
                </label>
            </div>`;
        }).join('');
        listEl.querySelectorAll('.sa-spec-sub-chk').forEach(chk => {
            chk.addEventListener('change', () => {
                const sec = chk.dataset.sec || '';
                const cat = chk.dataset.cat || '';
                const sub = chk.dataset.sub || '';
                state.saManualSubcatMode = true;
                if (chk.checked) {
                    if (!state.saSelectedSubcategories.some(x => String(x.section || '') === sec && String(x.category || '').toLowerCase() === cat.toLowerCase() && String(x.subcategory || '').toLowerCase() === sub.toLowerCase())) {
                        state.saSelectedSubcategories.push({ section: sec, category: cat, subcategory: sub });
                    }
                } else {
                    state.saSelectedSubcategories = state.saSelectedSubcategories.filter(x => !(String(x.section || '') === sec && String(x.category || '').toLowerCase() === cat.toLowerCase() && String(x.subcategory || '').toLowerCase() === sub.toLowerCase()));
                }
                renderSaSpecificSubcategories();
            });
        });
    }

    async function loadSuperAdminSubscriptionTaxonomy(force = false) {
        if (!hasRole('super_admin')) return;
        const secVal = document.getElementById('sa-sub-section')?.value || 'all';
        const scaleVal = document.getElementById('sa-sub-scale')?.value || 'All';
        const key = `${secVal}|${scaleVal}`;
        if (!force && state.saTaxonomyCache && state.saTaxonomyKey === key) {
            renderSaCategoryPicker();
            renderSaSpecificSubcategories();
            return;
        }
        try {
            const res = await apiFetch(`/api/superadmin/subscription-taxonomy?section=${encodeURIComponent(secVal)}&scale=${encodeURIComponent(scaleVal)}`);
            state.saTaxonomyCache = res;
            state.saTaxonomyKey = key;
            renderSaCategoryPicker();
            renderSaSpecificSubcategories();
        } catch (_e) {}
    }

    function renderSubscriptionDropdownAndTable(users, highlightUid = null) {
        state.saUsersCache = Array.isArray(users) ? users : [];
        const sel = document.getElementById('sa-sub-userid');
        if (sel) {
            const prev = highlightUid ? String(highlightUid) : sel.value;
            if (!state.saUsersCache.length) {
                sel.innerHTML = '<option value="">No users in database</option>';
            } else {
                sel.innerHTML = state.saUsersCache.map(u =>
                    `<option value="${Number(u.id)}">#${Number(u.id)} — ${esc(u.email)} (${esc(u.role)})</option>`
                ).join('');
                const exists = prev && state.saUsersCache.some(u => String(u.id) === String(prev));
                if (exists) {
                    sel.value = prev;
                } else {
                    const firstStd = state.saUsersCache.find(u => u.role === 'user') || state.saUsersCache[0];
                    if (firstStd) sel.value = String(firstStd.id);
                }
            }
            syncSubFormFromSelectedUser();
        }

        const subTbody = document.getElementById('sa-subs-tbody');
        if (subTbody) {
            // Show standard users first (then admins/super_admin), keeping recently updated row visible at top if highlighted
            const sortedUsers = [...state.saUsersCache].sort((a, b) => {
                if (highlightUid) {
                    if (Number(a.id) === Number(highlightUid)) return -1;
                    if (Number(b.id) === Number(highlightUid)) return 1;
                }
                const rank = r => (r === 'user' ? 0 : (r === 'admin' ? 1 : 2));
                const ra = rank(a.role);
                const rb = rank(b.role);
                if (ra !== rb) return ra - rb;
                return Number(b.id) - Number(a.id);
            });
            subTbody.innerHTML = sortedUsers.map(u => {
                const s = u.subscription || {};
                const secRaw = String(s.allowed_section || 'all').toLowerCase();
                const secLabel = secRaw === 'indian' ? 'India Only' : (secRaw === 'international' ? 'Global Only' : 'All');
                const secCls = secRaw === 'indian' ? 'bg-primary-subtle text-primary' : (secRaw === 'international' ? 'bg-success-subtle text-success' : 'bg-secondary-subtle text-dark');
                const ideasNum = Number(s.max_ideas || 0);
                const subcatsList = Array.isArray(s.allowed_subcategories) ? s.allowed_subcategories : [];
                const catsList = Array.isArray(s.allowed_categories) ? s.allowed_categories : [];
                const catTxt = catsList.length ? (catsList.length === 1 ? catsList[0] : `${catsList.length} Categories`) : 'All';
                const ideasTxt = ideasNum > 0
                    ? `${ideasNum.toLocaleString()} Subcategories`
                    : (subcatsList.length > 0 ? `${subcatsList.length} Selected` : 'Unlimited');
                const rowHighlight = highlightUid && Number(u.id) === Number(highlightUid) ? 'table-info' : '';
                return `<tr id="sa-sub-row-${Number(u.id)}" class="${rowHighlight}">
                    <td>#${Number(u.id)}</td>
                    <td>${esc(u.email)}</td>
                    <td>${esc(u.full_name || '-')}</td>
                    <td><span class="badge bg-info-subtle text-info text-uppercase">${esc(s.plan_tier || 'free')}</span></td>
                    <td><span class="badge ${s.status === 'active' ? 'bg-success-subtle text-success' : 'bg-warning-subtle text-warning'} text-capitalize">${esc(s.status || 'active')}</span></td>
                    <td><span class="badge ${secCls}">${esc(secLabel)}</span></td>
                    <td class="small" title="${esc(catsList.join(', ') || 'All Categories')}">${esc(catTxt)}</td>
                    <td>${esc(s.allowed_scale || 'All')}</td>
                    <td class="fw-semibold ${ideasNum > 0 || subcatsList.length > 0 ? 'text-warning' : ''}">${esc(ideasTxt)}</td>
                    <td><button type="button" class="btn btn-sm btn-outline-primary py-0 px-2" onclick="window.AuthPortal.selectSubscriptionUser(${Number(u.id)})">Select</button></td>
                </tr>`;
            }).join('') || '<tr><td colspan="10" class="text-center text-muted py-3">No database users found.</td></tr>';
            if (highlightUid) {
                document.getElementById(`sa-sub-row-${Number(highlightUid)}`)?.scrollIntoView({ block: 'nearest' });
            }
        }
    }

    async function refreshSubscriptionUsersFromDb(highlightUid = null) {
        if (!hasRole('super_admin')) return;
        const msgEl = document.getElementById('sa-sub-msg');
        try {
            const res = await apiFetch('/api/superadmin/users?role=All&limit=300');
            renderSubscriptionDropdownAndTable(res.users || [], highlightUid);
        } catch (err) {
            const sel = document.getElementById('sa-sub-userid');
            if (sel && !state.saUsersCache.length) {
                sel.innerHTML = `<option value="">Error loading users: ${esc(err.message)}</option>`;
            }
            const subTbody = document.getElementById('sa-subs-tbody');
            if (subTbody) {
                subTbody.innerHTML = `<tr><td colspan="10" class="text-center text-danger py-3">${esc(err.message)}</td></tr>`;
            }
            if (msgEl) {
                msgEl.className = 'text-danger';
                msgEl.textContent = err.message;
            }
        }
    }

    async function loadSuperAdminUsers(btnEl, highlightUid = null) {
        return withRefreshSpinner(btnEl, async () => {
            const tbody = document.getElementById('sa-users-tbody');
            const role = document.getElementById('sa-users-role-filter')?.value || 'All';
            const search = document.getElementById('sa-users-search')?.value || '';
            try {
                const [filteredRes] = await Promise.all([
                    apiFetch(`/api/superadmin/users?role=${encodeURIComponent(role)}&search=${encodeURIComponent(search)}&limit=300`),
                    role === 'All' && !search ? Promise.resolve(null) : apiFetch('/api/superadmin/users?role=All&limit=300').then(allRes => {
                        renderSubscriptionDropdownAndTable(allRes.users || [], highlightUid);
                    }).catch(() => null),
                ]);
                if (role === 'All' && !search) {
                    renderSubscriptionDropdownAndTable(filteredRes.users || [], highlightUid);
                }
                if (!tbody) return;
                tbody.innerHTML = (filteredRes.users || []).map(u => {
                    const scopeCell = u.role === 'admin'
                        ? `<select class="form-select form-select-sm py-0" style="width:140px;" onchange="window.AuthPortal.updateSuperAdminUserScope(${Number(u.id)}, this.value)">
                            <option value="all" ${(u.assigned_scope || 'all') === 'all' ? 'selected' : ''}>All Sections</option>
                            <option value="indian" ${u.assigned_scope === 'indian' ? 'selected' : ''}>Indian Only</option>
                            <option value="international" ${u.assigned_scope === 'international' ? 'selected' : ''}>International Only</option>
                           </select>`
                        : esc(u.assigned_scope || 'all');
                    const verifiedBadge = u.is_email_verified
                        ? '<span class="badge bg-success-subtle text-success">Verified</span>'
                        : '<span class="badge bg-warning-subtle text-warning">Pending</span>';
                    return `<tr>
                        <td>#${Number(u.id)}</td>
                        <td>${esc(u.email)}</td>
                        <td>${esc(u.full_name)}</td>
                        <td><span class="badge ${u.role === 'super_admin' ? 'bg-warning text-dark' : (u.role === 'admin' ? 'bg-info text-dark' : 'bg-secondary-subtle text-dark')}">${esc(u.role)}</span></td>
                        <td>${scopeCell}</td>
                        <td>${verifiedBadge}</td>
                        <td>${formatUserStatusBadge(u)}</td>
                        <td class="small text-muted">${esc(formatUtcToLocal(u.last_login_at))}</td>
                        <td>
                            <div class="d-flex gap-1 flex-wrap">
                                ${!u.is_email_verified ? `<button class="btn btn-sm btn-outline-success py-0 px-2" onclick="window.AuthPortal.verifySuperAdminUser(${Number(u.id)}, true)">Verify</button>` : ''}
                                ${u.role !== 'super_admin' ? `<button class="btn btn-sm btn-outline-secondary py-0 px-2" onclick="window.AuthPortal.toggleSuperAdminUserActive(${Number(u.id)}, ${!u.is_active})">${u.is_active ? 'Disable' : 'Enable'}</button>` : '<span class="text-muted small">Owner</span>'}
                            </div>
                        </td>
                    </tr>`;
                }).join('') || '<tr><td colspan="9" class="text-center text-muted py-3">No matching accounts found.</td></tr>';
            } catch (err) {
                if (tbody) tbody.innerHTML = `<tr><td colspan="9" class="text-danger">${esc(err.message)}</td></tr>`;
                const sel = document.getElementById('sa-sub-userid');
                if (sel && !state.saUsersCache.length) {
                    sel.innerHTML = `<option value="">Failed to load users: ${esc(err.message)}</option>`;
                }
                const subTbody = document.getElementById('sa-subs-tbody');
                if (subTbody) {
                    subTbody.innerHTML = `<tr><td colspan="10" class="text-danger text-center py-3">${esc(err.message)}</td></tr>`;
                }
            }
        });
    }

    async function loadSuperAdminLogs() {
        const tbody = document.getElementById('sa-logs-tbody');
        if (!tbody) return;
        const status = document.getElementById('sa-logs-status')?.value || 'All';
        const email = document.getElementById('sa-logs-email')?.value || '';
        try {
            const res = await apiFetch(`/api/superadmin/activity-logs?status=${encodeURIComponent(status)}&email=${encodeURIComponent(email)}&limit=100`);
            tbody.innerHTML = (res.logs || []).map(l => `<tr>
                <td class="small text-muted">${esc(l.created_at)}</td>
                <td>${esc(l.email || `#${l.user_id || '-'}`)}</td>
                <td><span class="badge bg-light text-dark border">${esc(l.role_name || '-')}</span></td>
                <td class="fw-semibold">${esc(l.action)}</td>
                <td><span class="badge ${l.status === 'SUCCESS' ? 'bg-success-subtle text-success' : 'bg-danger-subtle text-danger'}">${esc(l.status)}</span></td>
                <td class="small">${esc(l.details || '')}</td>
                <td class="small text-muted">${esc(l.ip_address || '')}</td>
            </tr>`).join('');
        } catch (_e) {}
    }

    async function loadSuperAdminConsole(btnEl) {
        if (!hasRole('super_admin')) return;
        return withRefreshSpinner(btnEl, async () => {
            const results = await Promise.allSettled([
                apiFetch('/api/superadmin/overview'),
                apiFetch('/api/superadmin/roles'),
                apiFetch('/api/superadmin/settings'),
                loadSuperAdminUsers(),
                loadSuperAdminLogs(),
                loadSuperAdminSubscriptionTaxonomy(),
            ]);
            const ov = results[0].status === 'fulfilled' ? results[0].value : null;
            const rolesRes = results[1].status === 'fulfilled' ? results[1].value : null;
            const setRes = results[2].status === 'fulfilled' ? results[2].value : null;
            if (ov) {
                const a = ov.auth_analytics || {};
                const kpiRow = document.getElementById('sa-kpi-row');
                if (kpiRow) {
                    kpiRow.innerHTML = `
                        <div class="col-6 col-md-3"><div class="dash-card"><div class="kpi-title">Total Accounts</div><div class="fs-4 fw-bold text-primary">${a.total_users || 0}</div><div class="kpi-sub">SA: ${a.users_by_role?.super_admin || 0} • Admins: ${a.users_by_role?.admin || 0} • Users: ${a.users_by_role?.user || 0}</div></div></div>
                        <div class="col-6 col-md-3"><div class="dash-card"><div class="kpi-title">Verified &amp; Active</div><div class="fs-4 fw-bold text-success">${a.verified_users || 0} / ${a.active_users || 0}</div></div></div>
                        <div class="col-6 col-md-3"><div class="dash-card"><div class="kpi-title">Active Sessions</div><div class="fs-4 fw-bold text-info">${a.active_sessions || 0}</div></div></div>
                        <div class="col-6 col-md-3"><div class="dash-card"><div class="kpi-title">Security Alerts</div><div class="fs-4 fw-bold text-danger">${a.security_alert_events || 0}</div><div class="kpi-sub">Failed / Blocked events</div></div></div>
                    `;
                }
            }
            const secBox = document.getElementById('sa-security-summary');
            if (secBox && setRes?.security_config) {
                const sc = setRes.security_config;
                secBox.innerHTML = Object.entries(sc).map(([k, v]) => `<div class="d-flex justify-content-between py-1 border-bottom"><span class="text-muted">${esc(k)}</span><span class="fw-semibold">${esc(String(v))}</span></div>`).join('');
            }
            const rolesBox = document.getElementById('sa-roles-summary');
            if (rolesBox && rolesRes?.roles) {
                rolesBox.innerHTML = rolesRes.roles.map(r => `<div class="mb-3 p-2 rounded border">
                    <div class="fw-bold">${esc(r.display_name)} <span class="badge bg-secondary-subtle text-dark">${esc(r.name)}</span></div>
                    <div class="text-muted mb-1">${esc(r.description || '')}</div>
                    <div class="d-flex flex-wrap gap-1">${(r.permissions || []).map(p => `<span class="badge bg-light text-dark border">${esc(p.code)}</span>`).join('')}</div>
                </div>`).join('');
            }
        });
    }

    async function syncCurrentUserSession(notifyOnChange = false) {
        if (!state.user) return;
        try {
            const prevSubJson = JSON.stringify(state.subscription || {});
            const prevUserJson = JSON.stringify({
                role: state.user.role,
                scope: state.user.assigned_scope,
                active: state.user.is_active,
                verified: state.user.is_email_verified,
                name: state.user.full_name,
            });
            const me = await apiFetch('/api/auth/me');
            if (!me || !me.user) return;
            state.user = me.user;
            if (me.subscription) state.subscription = me.subscription;
            applyRoleUiVisibility();
            const newSubJson = JSON.stringify(state.subscription || {});
            const newUserJson = JSON.stringify({
                role: state.user.role,
                scope: state.user.assigned_scope,
                active: state.user.is_active,
                verified: state.user.is_email_verified,
                name: state.user.full_name,
            });
            if (prevSubJson !== newSubJson || prevUserJson !== newUserJson) {
                const subPage = document.getElementById('page_user_subscription');
                if (subPage && subPage.style.display !== 'none') loadSubscription();
                const profPage = document.getElementById('page_user_profile');
                if (profPage && profPage.style.display !== 'none') loadProfileAndActivity();
                if (window.LiveMatrix && typeof window.LiveMatrix.onSubscriptionOrUserUpdated === 'function') {
                    window.LiveMatrix.onSubscriptionOrUserUpdated(state.user, state.subscription);
                }
                const admPage = document.getElementById('page_admin_console');
                if (admPage && admPage.style.display !== 'none' && hasRole('admin', 'super_admin')) {
                    loadAdminConsole();
                }
                if (notifyOnChange) {
                    showLiveUpdateToast('Your account & subscription settings were updated by Super Admin.', 'info');
                }
            }
        } catch (_e) {}
    }

    async function handleLiveUserUpdate(msg) {
        if (!state.user) return;
        const targetUid = msg && msg.user_id ? Number(msg.user_id) : null;
        if (hasRole('super_admin')) {
            const saPage = document.getElementById('page_superadmin_console');
            if (saPage && saPage.style.display !== 'none') {
                loadSuperAdminUsers(null, targetUid);
            } else {
                refreshSubscriptionUsersFromDb(targetUid);
            }
        }
        if (hasRole('admin', 'super_admin')) {
            const admPage = document.getElementById('page_admin_console');
            if (admPage && admPage.style.display !== 'none') {
                loadAdminUsers();
            }
        }
        if (msg && msg.user_id && Number(msg.user_id) !== Number(state.user.id)) {
            return;
        }
        await syncCurrentUserSession(true);
    }

    function onPageShow(pageId) {
        if (pageId === 'page_user_favourites') loadFavourites(true);
        else if (pageId === 'page_user_profile') loadProfileAndActivity();
        else if (pageId === 'page_user_subscription') loadSubscription();
        else if (pageId === 'page_admin_console') loadAdminConsole();
        else if (pageId === 'page_superadmin_console') loadSuperAdminConsole();
    }

    // =========================================================================
    // EVENT BINDINGS
    // =========================================================================
    function bindAuthEvents() {
        document.querySelectorAll('.bm-toggle-pw').forEach(btn => {
            btn.addEventListener('click', () => {
                const inp = document.getElementById(btn.dataset.target);
                if (!inp) return;
                const toText = inp.type === 'password';
                inp.type = toText ? 'text' : 'password';
                const icon = btn.querySelector('i');
                if (icon) {
                    icon.className = toText ? 'fa-regular fa-eye-slash' : 'fa-regular fa-eye';
                }
            });
        });

        document.getElementById('auth-step-email')?.addEventListener('submit', async e => {
            e.preventDefault();
            showAuthAlert('');
            const email = document.getElementById('auth-email-input').value.trim();
            const btn = document.getElementById('auth-continue-btn');
            setButtonLoading(btn, true, 'Checking...');
            try {
                const res = await apiFetch('/api/auth/check-email', {
                    method: 'POST',
                    body: JSON.stringify({ email }),
                });
                state.currentEmail = res.email;
                if (res.next_step === 'login') {
                    toggleLoginCaptcha(Boolean(res.captcha_required));
                    setAuthStep('login');
                } else if (res.next_step === 'verify_otp') {
                    state.otpPurpose = 'register';
                    setAuthStep('otp');
                    try {
                        const otpRes = await apiFetch('/api/auth/otp/send', {
                            method: 'POST',
                            body: JSON.stringify({ email: state.currentEmail, purpose: 'register' }),
                        });
                        if (otpRes.email_sent === false || otpRes.success === false) {
                            showOtpDeliveryFailedState(otpRes.message || 'Unable to send verification email. Please try again.');
                        } else {
                            beginOtpTimers(otpRes.expires_in_seconds || 300, otpRes.cooldown_seconds || 60);
                            showAuthAlert('Your email is pending verification. Enter the 6-digit OTP sent to your inbox.', 'info');
                        }
                    } catch (otpErr) {
                        if (otpErr.status === 429 && otpErr.data?.retry_after_seconds) {
                            beginOtpCooldown(otpErr.data.retry_after_seconds);
                            showAuthAlert(otpErr.message, 'warning');
                        } else {
                            showOtpDeliveryFailedState(otpErr.message || 'Unable to send verification email. Please try again.');
                        }
                    }
                } else {
                    setAuthStep('register');
                }
            } catch (err) {
                if (err.data?.code === 'account_already_active' || err.data?.account_already_active || err.status === 409) {
                    showAccountAlreadyActiveModal(err.message);
                    return;
                }
                showAuthAlert(err.message);
            } finally {
                setButtonLoading(btn, false);
            }
        });

        function startGoogleDirectLogin() {
            showAuthAlert('');
            if (!state.config.google_oauth_enabled) {
                const cbUri = `${API_BASE || window.location.origin}/api/auth/google/callback`;
                showAuthAlert(
                    `Google direct login requires GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env (Redirect URI: ${cbUri}).`,
                    'warning'
                );
                return;
            }
            window.location.href = `${API_BASE}/api/auth/google/start`;
        }

        document.getElementById('btn-continue-google')?.addEventListener('click', startGoogleDirectLogin);
        document.getElementById('btn-login-google')?.addEventListener('click', startGoogleDirectLogin);

        document.getElementById('btn-auth-back-home')?.addEventListener('click', () => {
            if (!state.user) enterGuestHomeLanding();
        });

        // When viewing Home page unauthenticated, clicking anywhere opens the Login section
        const appShell = document.getElementById('bm-app-shell');
        if (appShell) {
            let downPos = null;
            appShell.addEventListener('pointerdown', e => {
                downPos = { x: e.clientX, y: e.clientY };
            }, true);
            appShell.addEventListener('click', e => {
                if (state.user) return;
                if (downPos && e.target.closest('.bm-app-roam-sticker')) {
                    const dist = Math.hypot((e.clientX || 0) - downPos.x, (e.clientY || 0) - downPos.y);
                    if (dist > 6) return;
                }
                e.preventDefault();
                e.stopPropagation();
                openLoginGate('email');
            }, true);
        }

        document.getElementById('btn-go-register')?.addEventListener('click', () => {
            state.currentEmail = document.getElementById('auth-email-input').value.trim();
            setAuthStep('register');
        });
        document.getElementById('btn-go-forgot')?.addEventListener('click', () => {
            state.currentEmail = document.getElementById('auth-email-input').value.trim();
            setAuthStep('forgot');
        });
        document.getElementById('btn-login-edit-email')?.addEventListener('click', () => setAuthStep('email'));
        document.getElementById('btn-login-create')?.addEventListener('click', () => setAuthStep('register'));
        document.getElementById('btn-login-forgot')?.addEventListener('click', () => setAuthStep('forgot'));
        document.getElementById('btn-reg-to-login')?.addEventListener('click', () => setAuthStep('email'));
        document.getElementById('btn-forgot-back')?.addEventListener('click', () => setAuthStep('email'));
        document.getElementById('btn-otp-back')?.addEventListener('click', () => setAuthStep('email'));

        document.getElementById('auth-step-login')?.addEventListener('submit', async e => {
            e.preventDefault();
            showAuthAlert('');
            const password = document.getElementById('auth-login-password').value;
            const captchaVisible = !document.getElementById('auth-login-captcha-wrap').classList.contains('d-none');
            const captcha_token = captchaVisible ? getCaptchaToken('auth-login-captcha-box') : '';
            const btn = document.getElementById('auth-login-submit-btn');
            setButtonLoading(btn, true, 'Signing in...');
            try {
                const res = await apiFetch('/api/auth/login', {
                    method: 'POST',
                    body: JSON.stringify({ email: state.currentEmail, password, captcha_token }),
                });
                await enterAuthenticatedApp(res.user, true);
            } catch (err) {
                if (err.data?.captcha_required) {
                    toggleLoginCaptcha(true);
                    resetCaptcha('auth-login-captcha-box');
                }
                if (err.data?.requires_otp) {
                    state.otpPurpose = err.data.purpose || 'register';
                    setAuthStep('otp');
                    beginOtpTimers(err.data.expires_in_seconds || 300, err.data.cooldown_seconds || 60);
                    showAuthAlert(err.message, 'warning');
                    return;
                }
                if (err.data?.code === 'account_already_active' || err.data?.account_already_active || err.status === 409) {
                    showAccountAlreadyActiveModal(err.message);
                    return;
                }
                showAuthAlert(err.message);
            } finally {
                setButtonLoading(btn, false);
            }
        });

        document.getElementById('btn-login-with-otp')?.addEventListener('click', async () => {
            showAuthAlert('');
            const captchaVisible = !document.getElementById('auth-login-captcha-wrap').classList.contains('d-none');
            const captcha_token = captchaVisible ? getCaptchaToken('auth-login-captcha-box') : '';
            const otpBtn = document.getElementById('btn-login-with-otp');
            setButtonLoading(otpBtn, true, 'Sending OTP...');
            try {
                const res = await apiFetch('/api/auth/otp/send', {
                    method: 'POST',
                    body: JSON.stringify({ email: state.currentEmail, purpose: 'login', captcha_token }),
                });
                if (res.email_sent === false || res.success === false) {
                    showAuthAlert(res.message || 'Unable to send verification email. Please try again.');
                    return;
                }
                state.otpPurpose = 'login';
                setAuthStep('otp');
                beginOtpTimers(res.expires_in_seconds || 300, res.cooldown_seconds || 60);
                showAuthAlert('One-time sign-in code sent to your email.', 'success');
            } catch (err) {
                if (err.data?.captcha_required) {
                    toggleLoginCaptcha(true);
                    resetCaptcha('auth-login-captcha-box');
                }
                showAuthAlert(err.message);
            } finally {
                setButtonLoading(otpBtn, false);
            }
        });

        document.getElementById('auth-step-register')?.addEventListener('submit', async e => {
            e.preventDefault();
            showAuthAlert('');
            const full_name = document.getElementById('auth-reg-name').value.trim();
            const email = document.getElementById('auth-reg-email').value.trim();
            const password = document.getElementById('auth-reg-password').value;
            const confirm = document.getElementById('auth-reg-confirm').value;
            if (password !== confirm) {
                showAuthAlert('Passwords do not match.');
                return;
            }
            const captcha_token = getCaptchaToken('auth-register-captcha-box');
            const btn = document.getElementById('auth-register-submit-btn');
            setButtonLoading(btn, true, 'Creating Account...');
            try {
                const res = await apiFetch('/api/auth/register', {
                    method: 'POST',
                    body: JSON.stringify({ full_name, email, password, captcha_token }),
                });
                if (res.email_sent === false || res.success === false) {
                    showAuthAlert(res.message || 'Unable to send verification email. Please try again.');
                    return;
                }
                state.currentEmail = res.email || email;
                state.otpPurpose = 'register';
                setAuthStep('otp');
                beginOtpTimers(res.expires_in_seconds || 300, res.cooldown_seconds || 60);
                showAuthAlert(res.message || 'Verification OTP sent successfully.', 'success');
            } catch (err) {
                resetCaptcha('auth-register-captcha-box');
                if (err.data?.code === 'account_already_active' || err.data?.account_already_active || err.status === 409) {
                    showAccountAlreadyActiveModal(err.message);
                    return;
                }
                showAuthAlert(err.message);
            } finally {
                setButtonLoading(btn, false);
            }
        });

        document.getElementById('auth-step-otp')?.addEventListener('submit', async e => {
            e.preventDefault();
            showAuthAlert('');
            const otp = document.getElementById('auth-otp-code').value.trim();
            if (!otp) {
                showAuthAlert('Please enter the 6-digit verification code.');
                focusFirstEmptyOtpBox('bm-otp-widget');
                return;
            }
            if (!/^\d{6}$/.test(otp)) {
                showAuthAlert('Please enter all 6 digits of the verification code.');
                focusFirstEmptyOtpBox('bm-otp-widget');
                return;
            }
            if (state.otpExpired) {
                showAuthAlert('Your verification code has expired or was not sent. Please click Resend OTP.');
                return;
            }
            const btn = document.getElementById('auth-otp-submit-btn');
            setButtonLoading(btn, true, 'Verifying...');
            try {
                const res = await apiFetch('/api/auth/otp/verify', {
                    method: 'POST',
                    body: JSON.stringify({ email: state.currentEmail, purpose: state.otpPurpose, otp }),
                });
                await enterAuthenticatedApp(res.user, true);
            } catch (err) {
                if (err.data?.code === 'account_already_active' || err.data?.account_already_active || err.status === 409) {
                    showAccountAlreadyActiveModal(err.message);
                    return;
                }
                if (err.data?.code === 'otp_expired') {
                    state.otpExpired = true;
                }
                showAuthAlert(err.message);
                focusFirstEmptyOtpBox('bm-otp-widget');
            } finally {
                setButtonLoading(btn, false);
            }
        });

        document.getElementById('btn-resend-otp')?.addEventListener('click', async () => {
            if (state.otpResending) return;
            const resendBtn = document.getElementById('btn-resend-otp');
            if (resendBtn && resendBtn.disabled) return;
            showAuthAlert('');
            state.otpResending = true;
            if (resendBtn) {
                resendBtn.disabled = true;
                resendBtn.textContent = 'Sending...';
            }
            try {
                const res = await apiFetch('/api/auth/otp/send', {
                    method: 'POST',
                    body: JSON.stringify({ email: state.currentEmail, purpose: state.otpPurpose }),
                });
                if (res.email_sent === false || res.success === false) {
                    if (resendBtn) {
                        resendBtn.disabled = false;
                        resendBtn.textContent = 'Resend OTP';
                    }
                    showAuthAlert(res.message || 'Unable to send verification email. Please try again.', 'danger');
                    return;
                }
                setOtpWidgetValue('auth-otp-code', 'bm-otp-widget', '');
                beginOtpTimers(res.expires_in_seconds || 300, res.cooldown_seconds || 60);
                showAuthAlert(res.message || 'Verification OTP sent successfully.', 'success');
                setTimeout(() => focusFirstEmptyOtpBox('bm-otp-widget'), 40);
            } catch (err) {
                if (err.status === 429 && err.data?.retry_after_seconds) {
                    beginOtpCooldown(err.data.retry_after_seconds);
                    showAuthAlert(err.message, 'warning');
                } else {
                    if (resendBtn) {
                        resendBtn.disabled = false;
                        resendBtn.textContent = 'Resend OTP';
                    }
                    showAuthAlert(err.message || 'Unable to send verification email. Please try again.', 'danger');
                }
            } finally {
                state.otpResending = false;
            }
        });

        document.getElementById('btn-forgot-resend')?.addEventListener('click', async () => {
            if (state.forgotOtpResending) return;
            const resendBtn = document.getElementById('btn-forgot-resend');
            if (resendBtn && resendBtn.disabled) return;
            showAuthAlert('');
            state.forgotOtpResending = true;
            if (resendBtn) {
                resendBtn.disabled = true;
                resendBtn.textContent = 'Sending...';
            }
            try {
                const res = await apiFetch('/api/auth/otp/send', {
                    method: 'POST',
                    body: JSON.stringify({ email: state.currentEmail, purpose: 'password_reset' }),
                });
                setOtpWidgetValue('auth-forgot-otp', 'bm-forgot-otp-widget', '');
                beginForgotTimers(res.expires_in_seconds || 300, res.cooldown_seconds || 60);
                showAuthAlert(res.message || 'A fresh password reset code has been sent if your account exists.', 'info');
            } catch (err) {
                if (resendBtn) {
                    resendBtn.disabled = false;
                    resendBtn.textContent = 'Resend OTP';
                }
                showAuthAlert(err.message);
            } finally {
                state.forgotOtpResending = false;
            }
        });

        document.getElementById('btn-forgot-send-otp')?.addEventListener('click', async () => {
            showAuthAlert('');
            const email = document.getElementById('auth-forgot-email').value.trim();
            const captcha_token = getCaptchaToken('auth-forgot-captcha-box');
            const sendBtn = document.getElementById('btn-forgot-send-otp');
            setButtonLoading(sendBtn, true, 'Sending Reset Code...');
            try {
                const res = await apiFetch('/api/auth/forgot-password', {
                    method: 'POST',
                    body: JSON.stringify({ email, captcha_token }),
                });
                state.currentEmail = res.email || email;
                document.getElementById('forgot-email-label').textContent = state.currentEmail;
                document.getElementById('forgot-phase-request').classList.add('d-none');
                document.getElementById('forgot-phase-reset').classList.remove('d-none');
                updateStepper(3);
                setOtpWidgetValue('auth-forgot-otp', 'bm-forgot-otp-widget', '');
                beginForgotTimers(res.expires_in_seconds || 300, res.cooldown_seconds || 60);
                showAuthAlert(res.message || 'Reset code sent if email exists.', 'info');
                setTimeout(() => focusFirstEmptyOtpBox('bm-forgot-otp-widget'), 80);
            } catch (err) {
                resetCaptcha('auth-forgot-captcha-box');
                showAuthAlert(err.message);
            } finally {
                setButtonLoading(sendBtn, false);
            }
        });

        document.getElementById('auth-step-forgot')?.addEventListener('submit', async e => {
            e.preventDefault();
            showAuthAlert('');
            const otp = document.getElementById('auth-forgot-otp').value.trim();
            if (!/^\d{6}$/.test(otp)) {
                showAuthAlert('Please enter the 6-digit reset OTP.');
                focusFirstEmptyOtpBox('bm-forgot-otp-widget');
                return;
            }
            const new_password = document.getElementById('auth-forgot-newpw').value;
            const confirm = document.getElementById('auth-forgot-confirmpw').value;
            if (new_password !== confirm) {
                showAuthAlert('Passwords do not match.');
                return;
            }
            const btn = document.getElementById('btn-forgot-reset-submit');
            setButtonLoading(btn, true, 'Resetting Password...');
            try {
                const res = await apiFetch('/api/auth/reset-password', {
                    method: 'POST',
                    body: JSON.stringify({ email: state.currentEmail, otp, new_password }),
                });
                setAuthStep('email');
                document.getElementById('auth-email-input').value = state.currentEmail;
                showAuthAlert(res.message || 'Password updated. Please sign in.', 'success');
            } catch (err) {
                if (err.data?.code === 'account_already_active' || err.data?.account_already_active || err.status === 409) {
                    showAccountAlreadyActiveModal(err.message);
                    return;
                }
                showAuthAlert(err.message);
            } finally {
                setButtonLoading(btn, false);
            }
        });

        // Profile & Password Forms
        document.getElementById('profile-update-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            const msgEl = document.getElementById('prof-save-msg');
            try {
                const res = await apiFetch('/api/user/profile', {
                    method: 'PUT',
                    body: JSON.stringify({
                        full_name: document.getElementById('prof-fullname').value,
                        company_name: document.getElementById('prof-company').value,
                        job_title: document.getElementById('prof-title').value,
                        bio: document.getElementById('prof-bio').value,
                    }),
                });
                state.user = res.profile;
                applyRoleUiVisibility();
                if (msgEl) { msgEl.className = 'small ms-2 text-success'; msgEl.textContent = 'Profile saved.'; }
            } catch (err) {
                if (msgEl) { msgEl.className = 'small ms-2 text-danger'; msgEl.textContent = err.message; }
            }
        });

        document.getElementById('profile-password-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            const msgEl = document.getElementById('prof-pw-msg');
            const new_password = document.getElementById('prof-new-pw').value;
            if (new_password !== document.getElementById('prof-conf-pw').value) {
                if (msgEl) { msgEl.className = 'small ms-2 text-danger'; msgEl.textContent = 'Passwords do not match.'; }
                return;
            }
            try {
                await apiFetch('/api/user/change-password', {
                    method: 'POST',
                    body: JSON.stringify({
                        current_password: document.getElementById('prof-cur-pw').value,
                        new_password,
                    }),
                });
                e.target.reset();
                if (msgEl) { msgEl.className = 'small ms-2 text-success'; msgEl.textContent = 'Password updated.'; }
            } catch (err) {
                if (msgEl) { msgEl.className = 'small ms-2 text-danger'; msgEl.textContent = err.message; }
            }
        });

        // Admin Forms
        document.getElementById('adm-create-cat-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            try {
                await apiFetch('/api/categories', {
                    method: 'POST',
                    body: JSON.stringify({
                        name: document.getElementById('adm-cat-name').value,
                        economic_sector: document.getElementById('adm-cat-sector').value,
                        source_scope: document.getElementById('adm-cat-scope').value,
                        description: document.getElementById('adm-cat-desc').value,
                    }),
                });
                e.target.reset();
                loadAdminTaxonomy();
            } catch (err) { alert(err.message); }
        });

        document.getElementById('adm-create-sub-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            try {
                await apiFetch('/api/subcategories', {
                    method: 'POST',
                    body: JSON.stringify({
                        category: document.getElementById('adm-sub-cat').value,
                        name: document.getElementById('adm-sub-name').value,
                        source_scope: document.getElementById('adm-sub-scope').value,
                        description: document.getElementById('adm-sub-desc').value,
                    }),
                });
                e.target.reset();
                loadAdminTaxonomy();
            } catch (err) { alert(err.message); }
        });

        // Admin Tabs & Forms
        document.querySelector('[data-bs-target="#adm-tab-ideas"]')?.addEventListener('shown.bs.tab', () => loadAdminIdeas());
        document.querySelector('[data-bs-target="#adm-tab-users"]')?.addEventListener('shown.bs.tab', () => loadAdminUsers());
        document.querySelector('[data-bs-target="#adm-tab-analytics"]')?.addEventListener('shown.bs.tab', () => loadAdminAnalytics());
        document.querySelector('[data-bs-target="#adm-tab-excel-auto"]')?.addEventListener('shown.bs.tab', () => loadAdminExcelSummary());
        document.getElementById('adm-users-search')?.addEventListener('keydown', e => {
            if (e.key === 'Enter') {
                e.preventDefault();
                loadAdminUsers();
            }
        });

        document.getElementById('adm-idea-target')?.addEventListener('change', syncAdminCreateIdeaTarget);
        document.getElementById('adm-ideas-source')?.addEventListener('change', e => {
            const targetSel = document.getElementById('adm-idea-target');
            if (targetSel && !targetSel.options[targetSel.selectedIndex]?.disabled) {
                targetSel.value = e.target.value;
                syncAdminCreateIdeaTarget();
            }
        });
        syncAdminCreateIdeaTarget();

        document.getElementById('adm-create-idea-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            const msgEl = document.getElementById('adm-idea-msg');
            const btn = document.getElementById('btn-adm-create-idea');
            const target = document.getElementById('adm-idea-target')?.value || 'indian';
            const origHtml = btn ? btn.innerHTML : '';
            if (btn) {
                btn.disabled = true;
                btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Saving...';
            }
            try {
                if (target === 'international') {
                    await apiFetch('/api/international/ideas', {
                        method: 'POST',
                        body: JSON.stringify({
                            business_name: document.getElementById('adm-idea-name').value,
                            category: document.getElementById('adm-idea-cat').value,
                            subcategory: document.getElementById('adm-idea-sub').value,
                            economic_sector: document.getElementById('adm-idea-sector').value,
                            business_type: document.getElementById('adm-idea-scale').value,
                            investment_required_in_india: document.getElementById('adm-idea-inv').value,
                            suitable_indian_locations: document.getElementById('adm-idea-loc').value,
                            source_country: document.getElementById('adm-idea-country')?.value || 'United States',
                            approval_status: 'Approved',
                        }),
                    });
                    const srcEl = document.getElementById('adm-ideas-source');
                    if (srcEl) srcEl.value = 'international';
                } else {
                    await apiFetch('/api/business-ideas', {
                        method: 'POST',
                        body: JSON.stringify({
                            business_name: document.getElementById('adm-idea-name').value,
                            category: document.getElementById('adm-idea-cat').value,
                            subcategory: document.getElementById('adm-idea-sub').value,
                            economic_sector: document.getElementById('adm-idea-sector').value,
                            scale_of_business: document.getElementById('adm-idea-scale').value,
                            investment_required: document.getElementById('adm-idea-inv').value,
                            location: document.getElementById('adm-idea-loc').value,
                            approval_status: 'Approved',
                        }),
                    });
                    const srcEl = document.getElementById('adm-ideas-source');
                    if (srcEl) srcEl.value = 'indian';
                }
                e.target.reset();
                const tgtAfter = document.getElementById('adm-idea-target');
                if (tgtAfter) tgtAfter.value = target;
                syncAdminCreateIdeaTarget();
                if (msgEl) { msgEl.className = 'small ms-2 text-success'; msgEl.textContent = `${target === 'international' ? 'Global' : 'Indian'} idea created and saved.`; }
                loadAdminIdeas();
            } catch (err) {
                if (msgEl) { msgEl.className = 'small ms-2 text-danger'; msgEl.textContent = err.message; }
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.innerHTML = origHtml;
                }
            }
        });

        document.querySelectorAll('input[name="adm-auto-section"]').forEach(r => {
            r.addEventListener('change', syncAdminAutoCountryVisibility);
        });
        syncAdminAutoCountryVisibility();

        document.getElementById('adm-excel-quick-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            const msgEl = document.getElementById('adm-excel-quick-msg');
            const section = document.querySelector('input[name="adm-auto-section"]:checked')?.value || 'india';
            const cat = document.getElementById('adm-excel-cat')?.value?.trim() || '';
            const sub = document.getElementById('adm-excel-sub')?.value?.trim() || '';
            const country = document.getElementById('adm-auto-country')?.value?.trim() || 'United States';
            const secLabel = section === 'international' ? 'Global Ideas' : 'India Ideas';
            try {
                const res = await apiFetch('/api/automation/research', {
                    method: 'POST',
                    body: JSON.stringify({ rows: [{ section, category: cat, subcategory: sub, country }], auto_search: true }),
                });
                const catEl = document.getElementById('adm-excel-cat');
                const subEl = document.getElementById('adm-excel-sub');
                if (catEl) catEl.value = '';
                if (subEl) subEl.value = '';
                if (msgEl) {
                    msgEl.className = 'small text-success';
                    msgEl.textContent = `Queued [${secLabel}] ${cat} > ${sub} for automatic AI research & live DB sync (started=${Boolean(res.started)}).`;
                }
                loadAdminExcelSummary();
                if (window.LiveMatrix && typeof window.LiveMatrix.refreshAutomationControl === 'function') {
                    window.LiveMatrix.refreshAutomationControl(true);
                }
            } catch (err) {
                if (msgEl) {
                    msgEl.className = 'small text-danger';
                    msgEl.textContent = err.message;
                }
            }
        });

        // Super Admin Tabs & Forms
        document.querySelector('[data-bs-target="#sa-tab-admins"]')?.addEventListener('shown.bs.tab', () => loadSuperAdminUsers());
        document.querySelector('[data-bs-target="#sa-tab-logs"]')?.addEventListener('shown.bs.tab', () => loadSuperAdminLogs());
        document.getElementById('sa-create-admin-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            const msgEl = document.getElementById('sa-adm-msg');
            const btn = document.getElementById('btn-sa-create-admin');
            const full_name = document.getElementById('sa-adm-name')?.value?.trim() || '';
            const email = document.getElementById('sa-adm-email')?.value?.trim() || '';
            const password = document.getElementById('sa-adm-pw')?.value || '';
            const scopeVal = document.getElementById('sa-adm-scope')?.value || 'all';
            if (full_name.length < 2 || !email || password.length < 8) {
                if (msgEl) {
                    msgEl.className = 'text-danger';
                    msgEl.textContent = 'Enter a valid full name, email address, and password (at least 8 characters).';
                }
                return;
            }
            const origHtml = btn ? btn.innerHTML : '';
            if (btn) {
                btn.disabled = true;
                btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Creating...';
            }
            try {
                await apiFetch('/api/superadmin/admins', {
                    method: 'POST',
                    body: JSON.stringify({
                        full_name,
                        email,
                        password,
                        assigned_scope: scopeVal,
                    }),
                });
                e.target.reset();
                const scopeName = scopeVal === 'indian' ? 'Indian Only' : (scopeVal === 'international' ? 'Global Only' : 'All (India & Global)');
                if (msgEl) { msgEl.className = 'text-success'; msgEl.textContent = `Admin account created (${email} • Scope: ${scopeName}) and activated.`; }
                await loadSuperAdminConsole();
            } catch (err) {
                if (msgEl) { msgEl.className = 'text-danger'; msgEl.textContent = err.message; }
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.innerHTML = origHtml;
                }
            }
        });

        document.querySelector('[data-bs-target="#sa-tab-subs"]')?.addEventListener('shown.bs.tab', () => {
            refreshSubscriptionUsersFromDb();
            loadSuperAdminSubscriptionTaxonomy();
        });
        document.getElementById('sa-sub-userid')?.addEventListener('change', syncSubFormFromSelectedUser);
        document.getElementById('sa-sub-section')?.addEventListener('change', () => {
            loadSuperAdminSubscriptionTaxonomy();
        });
        document.getElementById('sa-sub-scale')?.addEventListener('change', () => {
            loadSuperAdminSubscriptionTaxonomy();
        });
        document.getElementById('sa-sub-cat-btn')?.addEventListener('click', async e => {
            e.stopPropagation();
            const panel = document.getElementById('sa-sub-cat-panel');
            const btn = document.getElementById('sa-sub-cat-btn');
            if (!panel) return;
            const willOpen = panel.classList.contains('d-none');
            panel.classList.toggle('d-none');
            if (btn) btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
            if (willOpen) {
                if (!state.saTaxonomyCache) {
                    await loadSuperAdminSubscriptionTaxonomy(true);
                } else {
                    renderSaCategoryPicker();
                }
                document.getElementById('sa-sub-cat-search')?.focus();
            }
        });
        document.getElementById('sa-sub-cat-done')?.addEventListener('click', e => {
            e.stopPropagation();
            document.getElementById('sa-sub-cat-panel')?.classList.add('d-none');
            document.getElementById('sa-sub-cat-btn')?.setAttribute('aria-expanded', 'false');
        });
        document.getElementById('sa-sub-cat-select-all')?.addEventListener('click', e => {
            e.stopPropagation();
            const { categories } = getMergedTaxonomyForForm();
            const q = String(document.getElementById('sa-sub-cat-search')?.value || '').trim().toLowerCase();
            const filtered = q ? categories.filter(c => c.name.toLowerCase().includes(q)) : categories;
            const existing = new Set(state.saSelectedCategories.map(x => x.toLowerCase()));
            filtered.forEach(c => {
                if (!existing.has(c.name.toLowerCase())) {
                    state.saSelectedCategories.push(c.name);
                    existing.add(c.name.toLowerCase());
                }
            });
            renderSaCategoryPicker();
            renderSaSpecificSubcategories();
        });
        document.getElementById('sa-sub-cat-search')?.addEventListener('input', renderSaCategoryPicker);
        document.getElementById('sa-sub-cat-clear')?.addEventListener('click', e => {
            e.stopPropagation();
            state.saSelectedCategories = [];
            renderSaCategoryPicker();
            renderSaSpecificSubcategories();
        });
        document.getElementById('sa-sub-specific-btn')?.addEventListener('click', () => {
            const panel = document.getElementById('sa-sub-specific-panel');
            if (!panel) return;
            panel.classList.toggle('d-none');
            if (!panel.classList.contains('d-none')) {
                renderSaSpecificSubcategories();
            }
        });
        document.getElementById('sa-sub-specific-search')?.addEventListener('input', renderSaSpecificSubcategories);
        document.getElementById('sa-sub-specific-auto-btn')?.addEventListener('click', () => {
            state.saManualSubcatMode = false;
            state.saSelectedSubcategories = [];
            renderSaSpecificSubcategories();
        });
        document.addEventListener('click', e => {
            const panel = document.getElementById('sa-sub-cat-panel');
            const btn = document.getElementById('sa-sub-cat-btn');
            if (panel && !panel.classList.contains('d-none') && !panel.contains(e.target) && (!btn || !btn.contains(e.target))) {
                panel.classList.add('d-none');
            }
        });
        document.getElementById('sa-sub-maxideas')?.addEventListener('change', e => {
            const customEl = document.getElementById('sa-sub-maxideas-custom');
            if (!customEl) return;
            if (e.target.value === 'custom') {
                customEl.classList.remove('d-none');
                customEl.focus();
            } else {
                customEl.classList.add('d-none');
            }
        });

        document.getElementById('sa-sub-form')?.addEventListener('submit', async e => {
            e.preventDefault();
            const msgEl = document.getElementById('sa-sub-msg');
            const saveBtn = document.getElementById('btn-sa-sub-save');
            const uid = Number(document.getElementById('sa-sub-userid').value);
            if (!uid) {
                if (msgEl) { msgEl.className = 'text-danger'; msgEl.textContent = 'Please select a valid User ID from the database.'; }
                return;
            }
            const maxIdeasSel = document.getElementById('sa-sub-maxideas')?.value || '0';
            const maxIdeas = maxIdeasSel === 'custom'
                ? Math.max(0, Number(document.getElementById('sa-sub-maxideas-custom')?.value || 0))
                : Math.max(0, Number(maxIdeasSel));
            const allowedScale = document.getElementById('sa-sub-scale')?.value || 'All';
            const allowedSection = document.getElementById('sa-sub-section')?.value || 'all';
            const origBtnHtml = saveBtn ? saveBtn.innerHTML : '';
            if (saveBtn) {
                saveBtn.disabled = true;
                saveBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span>Saving...';
            }
            try {
                const payload = {
                    plan_tier: document.getElementById('sa-sub-tier').value,
                    status: document.getElementById('sa-sub-status').value,
                    allowed_scale: allowedScale,
                    allowed_section: allowedSection,
                    max_ideas: maxIdeas,
                    allowed_categories: state.saSelectedCategories,
                };
                if (state.saManualSubcatMode) {
                    payload.allowed_subcategories = state.saSelectedSubcategories;
                } else if (maxIdeas === 0) {
                    // Explicit Unlimited Subcategories mode -> clear any previously locked subcategories
                    payload.allowed_subcategories = [];
                }
                const saveRes = await apiFetch(`/api/superadmin/users/${uid}/subscription`, {
                    method: 'PUT',
                    body: JSON.stringify(payload),
                });
                const savedSub = saveRes?.subscription || {};
                const savedScale = savedSub.allowed_scale || allowedScale;
                const savedSec = String(savedSub.allowed_section || allowedSection).toLowerCase();
                const secName = savedSec === 'indian' ? 'India Only' : (savedSec === 'international' ? 'Global Only' : 'All');
                const savedMaxIdeas = Number(savedSub.max_ideas !== undefined ? savedSub.max_ideas : maxIdeas);
                const savedCatsCnt = Array.isArray(savedSub.allowed_categories) ? savedSub.allowed_categories.length : 0;
                const savedSubcatsCnt = Array.isArray(savedSub.allowed_subcategories) ? savedSub.allowed_subcategories.length : 0;
                state.saSelectedSubcategories = Array.isArray(savedSub.allowed_subcategories) ? [...savedSub.allowed_subcategories] : [];
                state.saManualSubcatMode = false;
                renderSaSpecificSubcategories();
                const cachedUser = state.saUsersCache.find(u => Number(u.id) === uid);
                if (cachedUser) {
                    cachedUser.subscription = savedSub;
                    renderSubscriptionDropdownAndTable(state.saUsersCache, uid);
                }
                if (msgEl) {
                    const ideaText = savedMaxIdeas > 0
                        ? `${savedMaxIdeas.toLocaleString()} subcategories (${savedSubcatsCnt} active)`
                        : (savedSubcatsCnt > 0 ? `${savedSubcatsCnt} selected subcategories` : 'Unlimited subcategories');
                    const catText = savedCatsCnt > 0 ? `${savedCatsCnt} categories` : 'All categories';
                    msgEl.className = 'text-success';
                    msgEl.textContent = `Subscription updated for User #${uid} (Section: ${secName}, Category: ${catText}, Scale: ${savedScale}, Subcategory: ${ideaText}).`;
                }
                await refreshSubscriptionUsersFromDb(uid);
            } catch (err) {
                if (msgEl) { msgEl.className = 'text-danger'; msgEl.textContent = err.message; }
            } finally {
                if (saveBtn) {
                    saveBtn.disabled = false;
                    saveBtn.innerHTML = origBtnHtml;
                }
            }
        });
    }

    async function initAuthPortal() {
        bindAuthEvents();
        bindInteractiveAuthEffects();
        try {
            state.config = await apiFetch('/api/auth/config');
        } catch (_e) {}
        ensureCaptchaScriptLoaded();
        try {
            const st = await apiFetch('/api/auth/status');
            if (st && st.authenticated && st.user) {
                await enterAuthenticatedApp(st.user, false);
                return;
            }
        } catch (_e) {}

        const urlParams = new URLSearchParams(window.location.search || '');
        const googleErr = urlParams.get('google_error');
        const googleErrCode = urlParams.get('error_code');
        if (googleErr) {
            if (window.history && window.history.replaceState) {
                urlParams.delete('google_error');
                urlParams.delete('error_code');
                const cleanSearch = urlParams.toString();
                const cleanUrl = window.location.pathname + (cleanSearch ? `?${cleanSearch}` : '') + (window.location.hash || '');
                window.history.replaceState({}, '', cleanUrl);
            }
            if (googleErrCode === 'account_already_active') {
                openLoginGate('email', '', 'warning');
                showAccountAlreadyActiveModal(googleErr);
            } else {
                openLoginGate('email', googleErr, 'warning');
            }
            return;
        }
        enterGuestHomeLanding();
    }

    function showAccountAlreadyActiveModal(detailMessage) {
        const modalEl = document.getElementById('bmAccountAlreadyActiveModal');
        const msgEl = document.getElementById('bm-active-modal-msg');
        if (msgEl) {
            msgEl.textContent = 'This email account is already active on another device. Please log out from your existing device before logging in again.';
        }
        if (modalEl && window.bootstrap && window.bootstrap.Modal) {
            window.bootstrap.Modal.getOrCreateInstance(modalEl).show();
            return;
        }
        showAuthAlert(detailMessage || 'Your account is already logged in on another device. Please log out from your existing device before logging in here.', 'warning');
    }

    document.addEventListener('DOMContentLoaded', initAuthPortal);

    window.AuthPortal = {
        hasPermission,
        hasRole,
        getUser: () => state.user,
        getSubscription: () => state.subscription,
        getEffectiveSectionScope,
        isSectionAllowed,
        isFavourite,
        toggleFavourite,
        loadFavourites,
        openAccountPage,
        onPageShow,
        onUnauthorized,
        logout,
        syncCurrentUserSession,
        handleLiveUserUpdate,
        loadAdminTaxonomy,
        loadAdminIdeas,
        loadAdminUsers,
        loadAdminExcelSummary,
        loadAdminConsole,
        loadSuperAdminUsers,
        loadSuperAdminLogs,
        loadSuperAdminConsole,
        refreshSubscriptionUsersFromDb,
        selectSubscriptionUser: uid => {
            const sel = document.getElementById('sa-sub-userid');
            if (sel) {
                sel.value = String(uid);
                syncSubFormFromSelectedUser();
                sel.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }
        },
        deleteCategory: async id => {
            if (!confirm(`Delete category #${id}?`)) return;
            await apiFetch(`/api/categories/${id}`, { method: 'DELETE' });
            loadAdminTaxonomy();
        },
        setIdeaApproval: async (id, approval_status) => {
            const msgEl = document.getElementById('adm-ideas-list-msg');
            try {
                await apiFetch(`/api/business-ideas/${id}/approval`, { method: 'POST', body: JSON.stringify({ approval_status }) });
                if (msgEl) { msgEl.className = 'small text-success'; msgEl.textContent = `Idea #${id} marked ${approval_status}.`; }
                loadAdminIdeas();
            } catch (err) {
                if (msgEl) { msgEl.className = 'small text-danger'; msgEl.textContent = err.message; }
            }
        },
        deleteIndiaIdea: async id => {
            if (!confirm(`Delete business idea #${id}?`)) return;
            const msgEl = document.getElementById('adm-ideas-list-msg');
            try {
                await apiFetch(`/api/business-ideas/${id}`, { method: 'DELETE' });
                if (msgEl) { msgEl.className = 'small text-success'; msgEl.textContent = `Deleted India idea #${id}.`; }
                loadAdminIdeas();
                window.LiveMatrix?.refreshIndiaDashboard?.();
            } catch (err) {
                if (msgEl) { msgEl.className = 'small text-danger'; msgEl.textContent = err.message; }
            }
        },
        setIntlIdeaApproval: async (id, approval_status) => {
            const msgEl = document.getElementById('adm-ideas-list-msg');
            try {
                await apiFetch(`/api/international/ideas/${id}/approval`, { method: 'POST', body: JSON.stringify({ approval_status }) });
                if (msgEl) { msgEl.className = 'small text-success'; msgEl.textContent = `Global idea #${id} marked ${approval_status}.`; }
                loadAdminIdeas();
            } catch (err) {
                if (msgEl) { msgEl.className = 'small text-danger'; msgEl.textContent = err.message; }
            }
        },
        deleteIntlIdea: async id => {
            if (!confirm(`Delete international business idea #${id}?`)) return;
            const msgEl = document.getElementById('adm-ideas-list-msg');
            try {
                await apiFetch(`/api/international/ideas/${id}`, { method: 'DELETE' });
                if (msgEl) { msgEl.className = 'small text-success'; msgEl.textContent = `Deleted Global idea #${id}.`; }
                loadAdminIdeas();
                window.LiveMatrix?.refreshOutDashboard?.();
            } catch (err) {
                if (msgEl) { msgEl.className = 'small text-danger'; msgEl.textContent = err.message; }
            }
        },
        verifyAdminUser: async (id, is_email_verified) => {
            const msgEl = document.getElementById('adm-users-msg');
            try {
                await apiFetch(`/api/admin/users/${id}`, { method: 'PATCH', body: JSON.stringify({ is_email_verified }) });
                if (msgEl) { msgEl.className = 'small text-success'; msgEl.textContent = `User #${id} verified.`; }
                loadAdminUsers();
            } catch (err) {
                if (msgEl) { msgEl.className = 'small text-danger'; msgEl.textContent = err.message; }
            }
        },
        toggleAdminUserActive: async (id, is_active) => {
            const msgEl = document.getElementById('adm-users-msg');
            try {
                await apiFetch(`/api/admin/users/${id}`, { method: 'PATCH', body: JSON.stringify({ is_active }) });
                if (msgEl) { msgEl.className = 'small text-success'; msgEl.textContent = `User #${id} ${is_active ? 'activated' : 'deactivated'}.`; }
                loadAdminUsers();
            } catch (err) {
                if (msgEl) { msgEl.className = 'small text-danger'; msgEl.textContent = err.message; }
            }
        },
        verifySuperAdminUser: async (id, is_email_verified) => {
            await apiFetch(`/api/superadmin/users/${id}`, { method: 'PATCH', body: JSON.stringify({ is_email_verified }) });
            loadSuperAdminUsers();
        },
        updateSuperAdminUserScope: async (id, assigned_scope) => {
            await apiFetch(`/api/superadmin/users/${id}`, { method: 'PATCH', body: JSON.stringify({ assigned_scope }) });
            loadSuperAdminUsers();
        },
        toggleSuperAdminUserActive: async (id, is_active) => {
            await apiFetch(`/api/superadmin/users/${id}`, { method: 'PATCH', body: JSON.stringify({ is_active }) });
            loadSuperAdminUsers();
        },
    };
})();
