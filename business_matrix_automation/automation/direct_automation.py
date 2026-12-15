"""Direct Database + AI Web Research Automation Manager (no input Excel file required)."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from automation.india_discovery_processor import IndiaDiscoveryTaskManager
from database.integrated_db import IntegratedMatrixRepository
from database.international_db import InternationalDatabaseManager, infer_economic_sector

logger = logging.getLogger("business_matrix.direct_automation")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def normalize_target_section(raw_section: Optional[str]) -> str:
    """Normalize UI/API section value to canonical 'india' or 'international'."""
    val = str(raw_section or "india").strip().lower()
    if val in {"international", "global", "global_ideas", "global ideas", "out", "outside_india", "outside india"}:
        return "international"
    return "india"


@dataclass
class DirectBatchStatus:
    """Live progress snapshot for direct AI/Web research automation."""

    state: str = "IDLE"  # IDLE, RUNNING, PAUSED, COMPLETED, STOPPED, FAILED
    total_queued: int = 0
    processed_count: int = 0
    succeeded_count: int = 0
    duplicate_count: int = 0
    failed_count: int = 0
    current_item_label: Optional[str] = None
    last_error: Optional[str] = None
    recent_messages: List[str] = field(default_factory=list)


class DirectAutomationManager:
    """Runs Category + Subcategory AI & Web research directly into India or Global MySQL tables."""

    def __init__(
        self,
        repo: IntegratedMatrixRepository,
        intl_db: Optional[InternationalDatabaseManager] = None,
        discovery_tm: Optional[IndiaDiscoveryTaskManager] = None,
        india_researcher_factory: Optional[Callable[..., Any]] = None,
        intl_researcher_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.repo = repo
        self.intl_db = intl_db
        self.discovery_tm = discovery_tm
        self._india_researcher_factory = india_researcher_factory
        self._intl_researcher_factory = intl_researcher_factory

        self._lock = threading.Lock()
        self._jobs: List[Dict[str, Any]] = []
        self._next_job_id = 1
        self._batch = DirectBatchStatus()
        self._worker: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()

    def _broadcast(self, payload: Dict[str, Any]) -> None:
        if self.discovery_tm is not None:
            try:
                self.discovery_tm.broadcast(payload)
            except Exception:
                pass

    def _add_message(self, msg: str) -> None:
        with self._lock:
            self._batch.recent_messages.insert(0, msg)
            self._batch.recent_messages = self._batch.recent_messages[:25]

    def _build_india_researcher(self, provider: Optional[str], model: Optional[str], enable_web_search: bool) -> Any:
        if self._india_researcher_factory is not None:
            return self._india_researcher_factory(
                provider=provider,
                model=model,
                enable_web_search=enable_web_search,
            )
        import research.ai_research as _air

        return _air.AIBusinessResearcher(
            provider=provider,
            model=model,
            enable_web_search=enable_web_search,
        )

    def _build_intl_researcher(self, provider: Optional[str], model: Optional[str], enable_web_search: bool) -> Any:
        if self._intl_researcher_factory is not None:
            return self._intl_researcher_factory(
                provider=provider,
                model=model,
                enable_web_search=enable_web_search,
            )
        import research.international_research as _intlr

        return _intlr.InternationalAIResearcher(
            provider=provider,
            model=model,
            enable_web_search=enable_web_search,
        )

    def enqueue_rows(
        self,
        rows: List[Dict[str, Any]],
        auto_search: bool = True,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: bool = True,
    ) -> Dict[str, Any]:
        """Add or update Category + Subcategory automation items and optionally start research."""
        added = 0
        updated = 0
        with self._lock:
            for item in rows:
                section = normalize_target_section(item.get("section"))
                category = str(item.get("category", "")).strip()
                subcategory = str(item.get("subcategory", "")).strip()
                country = str(item.get("country", "")).strip() or ("United States" if section == "international" else "India")
                existing_id = item.get("job_id") or item.get("row_number")
                target_job: Optional[Dict[str, Any]] = None
                if existing_id is not None:
                    try:
                        jid = int(existing_id)
                        for j in self._jobs:
                            if int(j["job_id"]) == jid:
                                target_job = j
                                break
                    except (TypeError, ValueError):
                        target_job = None

                if target_job is not None:
                    target_job["section"] = section
                    target_job["section_label"] = "Global Ideas" if section == "international" else "India Ideas"
                    target_job["target_table"] = "international_business_ideas" if section == "international" else "business_ideas"
                    target_job["category"] = category
                    target_job["subcategory"] = subcategory
                    target_job["country"] = country
                    target_job["status"] = "Pending"
                    target_job["message"] = "Queued for AI & web re-research"
                    target_job["completed_at"] = None
                    updated += 1
                else:
                    jid = self._next_job_id
                    self._next_job_id += 1
                    self._jobs.append(
                        {
                            "job_id": jid,
                            "row_number": jid,
                            "section": section,
                            "section_label": "Global Ideas" if section == "international" else "India Ideas",
                            "target_table": "international_business_ideas" if section == "international" else "business_ideas",
                            "category": category,
                            "subcategory": subcategory,
                            "country": country,
                            "sr_no": "",
                            "business_name": "",
                            "idea_id": None,
                            "status": "Pending",
                            "message": "Queued for direct AI & web research",
                            "created_at": _utc_now_iso(),
                            "completed_at": None,
                        }
                    )
                    added += 1

        started = False
        if auto_search:
            started = self.start_pending(
                provider=provider,
                model=model,
                enable_web_search=enable_web_search,
            )

        self._broadcast(
            {
                "event": "excel_automation_updated",
                "source": "direct_automation",
                "added": added,
                "updated": updated,
            }
        )
        return {
            "added": added,
            "updated": updated,
            "started": started,
            "tasks_count": added + updated,
            "batch": self.get_batch_progress(),
        }

    def start_pending(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: bool = True,
    ) -> bool:
        """Start background research thread for any Pending jobs."""
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return False
            pending_count = sum(1 for j in self._jobs if j["status"] == "Pending")
            if pending_count == 0:
                return False
            self._stop_event.clear()
            self._pause_event.clear()
            self._batch = DirectBatchStatus(
                state="RUNNING",
                total_queued=pending_count,
                processed_count=0,
                succeeded_count=0,
                duplicate_count=0,
                failed_count=0,
                current_item_label="Initializing direct research...",
                recent_messages=list(self._batch.recent_messages[:10]),
            )
            self._worker = threading.Thread(
                target=self._run_worker,
                args=(provider, model, enable_web_search),
                name="direct-automation-worker",
                daemon=True,
            )
            self._worker.start()
            return True

    def _next_pending_job(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            for job in self._jobs:
                if job["status"] == "Pending":
                    return job
        return None

    def _run_worker(
        self,
        provider: Optional[str],
        model: Optional[str],
        enable_web_search: bool,
    ) -> None:
        try:
            while not self._stop_event.is_set():
                while self._pause_event.is_set() and not self._stop_event.is_set():
                    with self._lock:
                        self._batch.state = "PAUSED"
                    time.sleep(0.3)
                if self._stop_event.is_set():
                    break

                job = self._next_pending_job()
                if job is None:
                    break

                with self._lock:
                    self._batch.state = "RUNNING"
                    pending_left = sum(1 for j in self._jobs if j["status"] == "Pending")
                    self._batch.total_queued = max(
                        self._batch.total_queued,
                        self._batch.processed_count + pending_left,
                    )
                    job["status"] = "Running"
                    job["message"] = f"Researching {job['section_label']} via AI & Web..."
                    self._batch.current_item_label = f"[{job['section_label']}] {job['category']} > {job['subcategory']}"

                self._broadcast({"event": "excel_automation_updated", "source": "direct_automation"})

                try:
                    self._execute_job(job, provider=provider, model=model, enable_web_search=enable_web_search)
                except Exception as exc:
                    logger.exception("Direct automation job #%s failed", job["job_id"])
                    with self._lock:
                        job["status"] = "Failed"
                        job["message"] = str(exc)
                        job["completed_at"] = _utc_now_iso()
                        self._batch.processed_count += 1
                        self._batch.failed_count += 1
                        self._batch.last_error = str(exc)
                    self._add_message(f"[{job['section_label']}] Failed {job['category']} > {job['subcategory']}: {exc}")

                self._broadcast({"event": "excel_automation_updated", "source": "direct_automation"})

            with self._lock:
                self._batch.state = "STOPPED" if self._stop_event.is_set() else "COMPLETED"
                self._batch.current_item_label = None
        except Exception as exc:
            logger.exception("Direct automation worker crashed")
            with self._lock:
                self._batch.state = "FAILED"
                self._batch.last_error = str(exc)
        finally:
            self._broadcast({"event": "excel_automation_updated", "source": "direct_automation"})

    def _execute_job(
        self,
        job: Dict[str, Any],
        provider: Optional[str],
        model: Optional[str],
        enable_web_search: bool,
    ) -> None:
        section = job["section"]
        category = job["category"]
        subcategory = job["subcategory"]
        country = job.get("country") or "United States"

        if section == "international":
            if self.intl_db is None:
                raise RuntimeError("International database is not configured.")
            existing_names = self.intl_db.get_existing_business_names(limit=100)
            researcher = self._build_intl_researcher(provider=provider, model=model, enable_web_search=enable_web_search)
            ideas = researcher.research_country_ideas(
                country=country,
                count=1,
                category=f"{category} - {subcategory}" if subcategory else category,
                existing_business_names=existing_names,
            )
            if not ideas:
                raise ValueError("AI researcher returned no valid Global business idea.")
            idea = ideas[0]
            idea_data = dict(idea.data)
            idea_data["category"] = category
            idea_data["subcategory"] = subcategory
            if not str(idea_data.get("economic_sector") or "").strip():
                idea_data["economic_sector"] = infer_economic_sector(category)

            save_res = self.intl_db.save_international_idea(
                data=idea_data,
                verification_status=idea.verification_status,
                approval_status="Approved",
                ai_provider=idea.provider,
                ai_model=idea.model,
                warnings=idea.warnings,
            )
            try:
                self.intl_db.invalidate_cache()
                self.repo.invalidate_cache()
            except Exception:
                pass

            is_dup = bool(save_res.get("duplicate"))
            biz_name = str(idea_data.get("business_name") or subcategory)
            with self._lock:
                job["business_name"] = biz_name
                job["idea_id"] = save_res.get("idea_id")
                job["status"] = "Duplicate" if is_dup else "Completed"
                job["message"] = (
                    f"Already exists in Global DB ({biz_name})"
                    if is_dup
                    else f"Saved to Global DB (#{save_res.get('idea_id')} • {biz_name})"
                )
                job["completed_at"] = _utc_now_iso()
                self._batch.processed_count += 1
                if is_dup:
                    self._batch.duplicate_count += 1
                else:
                    self._batch.succeeded_count += 1

            self._add_message(f"[Global Ideas] {category} > {subcategory} -> {job['message']}")
            self._broadcast(
                {
                    "event": "international_excel_uploaded",
                    "source": "direct_automation",
                    "section": "international",
                    "category": category,
                    "subcategory": subcategory,
                    "business_name": biz_name,
                    **save_res,
                }
            )
            return

        # Default: India Ideas -> stored directly into Indian `business_ideas` table
        try:
            stats = self.repo.get_india_statistics()
            base_num = int(stats.get("total_business_ideas") or 0) + 20000
        except Exception:
            base_num = 20000
        auto_sr_no = str(base_num + int(job["job_id"]))

        researcher = self._build_india_researcher(provider=provider, model=model, enable_web_search=enable_web_search)
        outcome = researcher.research_business(sr_no=auto_sr_no, category=category, subcategory=subcategory)
        out_data = dict(getattr(outcome, "data", {}) or {})
        biz_name = str(out_data.get("business_name") or subcategory).strip()
        desc = str(
            out_data.get("requirement_of_business")
            or out_data.get("business_description")
            or f"AI researched Indian opportunity for {category} - {subcategory}."
        ).strip()
        save_payload = {
            "sr_no": auto_sr_no,
            "economic_sector": str(out_data.get("economic_sector") or "").strip(),
            "category": category,
            "subcategory": subcategory,
            "business_name": biz_name,
            "business_description": desc,
            **out_data,
        }
        save_res = self.repo.save_generated_india_idea(
            data=save_payload,
            verification_status=str(getattr(outcome, "verification_status", "Verified")),
            approval_status="Approved",
            record_source="ai_generated",
            ai_provider=str(getattr(outcome, "provider", provider or "gemini")),
            ai_model=str(getattr(outcome, "model", model or "")),
            source_records=getattr(outcome, "source_records", None),
            warnings=getattr(outcome, "validation_warnings", None),
        )
        try:
            self.repo.invalidate_cache()
        except Exception:
            pass

        is_dup = bool(save_res.get("duplicate"))
        with self._lock:
            job["sr_no"] = auto_sr_no
            job["business_name"] = biz_name
            job["idea_id"] = save_res.get("idea_id")
            job["status"] = "Duplicate" if is_dup else "Completed"
            job["message"] = (
                f"Already exists in India DB ({biz_name})"
                if is_dup
                else f"Saved to India DB (#{save_res.get('idea_id')} • {biz_name})"
            )
            job["completed_at"] = _utc_now_iso()
            self._batch.processed_count += 1
            if is_dup:
                self._batch.duplicate_count += 1
            else:
                self._batch.succeeded_count += 1

        self._add_message(f"[India Ideas] {category} > {subcategory} -> {job['message']}")
        self._broadcast(
            {
                "event": "idea_saved",
                "source": "direct_automation",
                "section": "india",
                "category": category,
                "subcategory": subcategory,
                "business_name": biz_name,
                **save_res,
            }
        )

    def pause(self) -> None:
        self._pause_event.set()

    def resume(self) -> None:
        self._pause_event.clear()

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def get_batch_progress(self) -> Dict[str, Any]:
        with self._lock:
            return asdict(self._batch)

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            total = len(self._jobs)
            pending = sum(1 for j in self._jobs if j["status"] in {"Pending", "Running"})
            completed = sum(1 for j in self._jobs if j["status"] == "Completed")
            failed = sum(1 for j in self._jobs if j["status"] == "Failed")
            india_count = sum(1 for j in self._jobs if j["section"] == "india")
            global_count = sum(1 for j in self._jobs if j["section"] == "international")
            return {
                "total_rows": total,
                "pending_count": pending,
                "completed_count": completed,
                "failed_count": failed,
                "india_jobs": india_count,
                "global_jobs": global_count,
            }

    def list_jobs(
        self,
        section: str = "All",
        status: str = "All",
        search: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        q = search.strip().lower()
        sec_norm = section.strip().lower()
        stat_norm = status.strip().lower()
        with self._lock:
            items = list(reversed(self._jobs))

        if sec_norm in {"india", "indian"}:
            items = [j for j in items if j["section"] == "india"]
        elif sec_norm in {"international", "global"}:
            items = [j for j in items if j["section"] == "international"]

        if stat_norm and stat_norm != "all":
            items = [j for j in items if j["status"].lower() == stat_norm]

        if q:
            items = [
                j
                for j in items
                if q in j["category"].lower()
                or q in j["subcategory"].lower()
                or q in j["business_name"].lower()
                or q in j["section_label"].lower()
                or q in j["country"].lower()
            ]

        total = len(items)
        page = items[offset : offset + limit]
        return {
            "total": total,
            "rows": [dict(r) for r in page],
            "summary": self.get_summary(),
        }
