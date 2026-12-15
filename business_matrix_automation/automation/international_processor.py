"""Resumable international business research automation processor with Pause/Resume/Stop."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from automation.retry_manager import RetryManager
from config.international_settings import DEFAULT_INTERNATIONAL_CHECKPOINT_PATH, INTERNATIONAL_COUNTRIES
from config.settings import get_settings
from database.international_db import InternationalDatabaseManager
from excel.international_excel import InternationalExcelExporter
from research.ai_research import RateLimiter
from research.international_research import InternationalAIResearcher, ResearchedInternationalIdea

logger = logging.getLogger("business_matrix.international_processor")


@dataclass
class InternationalAutomationProgress:
    """Live progress snapshot for Outside India automation."""

    batch_id: str = ""
    state: str = "IDLE"  # IDLE | RUNNING | PAUSED | STOPPED | COMPLETED | FAILED
    target_countries: List[str] = field(default_factory=list)
    target_categories: List[str] = field(default_factory=list)
    requested_count: int = 0
    processed_count: int = 0
    succeeded_count: int = 0
    failed_count: int = 0
    duplicate_count: int = 0
    new_categories_count: int = 0
    new_subcategories_count: int = 0
    current_country: str = ""
    current_item_label: str = ""
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    last_error: Optional[str] = None
    recent_messages: List[str] = field(default_factory=list)


class InternationalCheckpointStore:
    """Stores resume checkpoints for interrupted international research runs."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or DEFAULT_INTERNATIONAL_CHECKPOINT_PATH
        self._lock = threading.Lock()

    def save_checkpoint(self, payload: Dict[str, Any]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {**payload, "updated_at": datetime.now().isoformat(timespec="seconds")}
            self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def load_checkpoint(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not self.path.exists():
                return None
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                return None

    def clear_checkpoint(self) -> None:
        with self._lock:
            if self.path.exists():
                try:
                    self.path.unlink()
                except OSError:
                    pass


class InternationalAutomationProcessor:
    """Executes the end-to-end Outside India AI research -> Taxonomy -> MySQL -> Excel/API pipeline."""

    def __init__(
        self,
        db_manager: InternationalDatabaseManager,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: bool = True,
        rate_limit_rpm: Optional[int] = None,
        max_retries: Optional[int] = None,
        auto_export_excel: bool = True,
        on_idea_saved: Optional[Callable[[Dict[str, Any]], None]] = None,
        checkpoint_path: Optional[Path] = None,
    ) -> None:
        settings = get_settings()
        self.db_manager = db_manager
        self.provider = (provider or settings.default_ai_provider).lower()
        self.model = model
        self.enable_web_search = enable_web_search
        self.auto_export_excel = auto_export_excel
        self.on_idea_saved = on_idea_saved
        self.rate_limiter = RateLimiter(rpm=rate_limit_rpm or settings.api_rate_limit_rpm)
        self.retry_manager = RetryManager(
            max_retries=max_retries or settings.max_retries,
            base_delay=settings.retry_base_delay,
        )
        self.checkpoint_store = InternationalCheckpointStore(path=checkpoint_path)

        self._lock = threading.RLock()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._stop_event = threading.Event()
        self._progress = InternationalAutomationProgress()

    def pause(self) -> None:
        self._pause_event.clear()
        with self._lock:
            if self._progress.state == "RUNNING":
                self._progress.state = "PAUSED"
                self._add_message("International automation paused by user.")

    def resume(self) -> None:
        self._pause_event.set()
        with self._lock:
            if self._progress.state == "PAUSED":
                self._progress.state = "RUNNING"
                self._add_message("International automation resumed by user.")

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()
        with self._lock:
            if self._progress.state in {"RUNNING", "PAUSED"}:
                self._progress.state = "STOPPED"
                self._add_message("Stop requested; finishing current atomic step.")

    def _add_message(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._progress.recent_messages.insert(0, f"[{ts}] {msg}")
        self._progress.recent_messages = self._progress.recent_messages[:80]

    def get_progress(self) -> InternationalAutomationProgress:
        with self._lock:
            return InternationalAutomationProgress(
                batch_id=self._progress.batch_id,
                state=self._progress.state,
                target_countries=list(self._progress.target_countries),
                target_categories=list(self._progress.target_categories),
                requested_count=self._progress.requested_count,
                processed_count=self._progress.processed_count,
                succeeded_count=self._progress.succeeded_count,
                failed_count=self._progress.failed_count,
                duplicate_count=self._progress.duplicate_count,
                new_categories_count=self._progress.new_categories_count,
                new_subcategories_count=self._progress.new_subcategories_count,
                current_country=self._progress.current_country,
                current_item_label=self._progress.current_item_label,
                started_at=self._progress.started_at,
                finished_at=self._progress.finished_at,
                last_error=self._progress.last_error,
                recent_messages=list(self._progress.recent_messages),
            )

    def _build_work_plan(
        self,
        countries: List[str],
        categories: List[str],
        total_ideas: int,
    ) -> List[tuple[str, str]]:
        """Distribute `total_ideas` evenly across selected countries and categories."""
        clean_countries = [c for c in countries if c.strip()] or [INTERNATIONAL_COUNTRIES[0]]
        clean_categories = [c for c in categories if c.strip() and c.lower() != "all"] or ["Auto-Discover"]
        plan: List[tuple[str, str]] = []
        pairs: List[tuple[str, str]] = []
        for country in clean_countries:
            for cat in clean_categories:
                pairs.append((country, cat))

        for i in range(max(1, total_ideas)):
            plan.append(pairs[i % len(pairs)])
        return plan

    def run_research(
        self,
        countries: List[str],
        categories: Optional[List[str]] = None,
        total_ideas: int = 5,
        resume_from_checkpoint: bool = False,
    ) -> InternationalAutomationProgress:
        """Execute international research with Pause/Resume/Stop, deduplication, and MySQL sync."""
        self._stop_event.clear()
        self._pause_event.set()

        start_index = 0
        batch_id = f"intl_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        clean_countries = list(countries or [INTERNATIONAL_COUNTRIES[0]])
        clean_categories = list(categories or ["Auto-Discover"])

        if resume_from_checkpoint:
            cp = self.checkpoint_store.load_checkpoint()
            if cp and cp.get("status") in {"STOPPED", "PAUSED", "FAILED"}:
                batch_id = cp.get("batch_id", batch_id)
                clean_countries = cp.get("countries", clean_countries)
                clean_categories = cp.get("categories", clean_categories)
                total_ideas = int(cp.get("requested_count", total_ideas))
                start_index = int(cp.get("next_index", 0))

        work_plan = self._build_work_plan(clean_countries, clean_categories, total_ideas)
        researcher = InternationalAIResearcher(
            provider=self.provider,
            model=self.model,
            enable_web_search=self.enable_web_search,
            rate_limiter=self.rate_limiter,
        )

        with self._lock:
            self._progress = InternationalAutomationProgress(
                batch_id=batch_id,
                state="RUNNING",
                target_countries=clean_countries,
                target_categories=clean_categories,
                requested_count=len(work_plan),
                processed_count=start_index,
                started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            self._add_message(
                f"Started international run {batch_id}: {len(work_plan)} idea(s) across {', '.join(clean_countries)}"
            )

        self.db_manager.upsert_automation_run(
            batch_id=batch_id,
            countries=clean_countries,
            categories=clean_categories,
            requested_count=len(work_plan),
            status="RUNNING",
            processed_count=start_index,
        )

        for idx in range(start_index, len(work_plan)):
            while not self._pause_event.is_set():
                if self._stop_event.is_set():
                    break
                time.sleep(0.25)
            if self._stop_event.is_set():
                break

            country, category = work_plan[idx]
            with self._lock:
                self._progress.current_country = country
                self._progress.current_item_label = f"#{idx + 1}/{len(work_plan)} | {country} ({category})"

            existing_names = self.db_manager.get_existing_business_names(limit=150)
            t0 = time.monotonic()
            try:
                researched_list: List[ResearchedInternationalIdea]
                researched_list, _attempts = self.retry_manager.run_with_retry(
                    lambda c=country, cat=category, names=existing_names: researcher.research_country_ideas(
                        country=c,
                        count=1,
                        category="" if cat == "Auto-Discover" else cat,
                        existing_business_names=names,
                    ),
                    label=f"Intl {country} / {category}",
                )
                duration_ms = int((time.monotonic() - t0) * 1000)

                for item in researched_list:
                    save_res = self.db_manager.save_international_idea(
                        data=item.data,
                        verification_status=item.verification_status,
                        approval_status=item.approval_status,
                        ai_provider=item.provider,
                        ai_model=item.model,
                        batch_id=batch_id,
                        duration_ms=duration_ms,
                        warnings=item.warnings,
                    )
                    with self._lock:
                        self._progress.processed_count += 1
                        if save_res.get("duplicate"):
                            self._progress.duplicate_count += 1
                            self._add_message(
                                f"DUPLICATE skipped: {item.data.get('business_name')} ({item.data.get('source_country')})"
                            )
                        elif save_res.get("inserted"):
                            self._progress.succeeded_count += 1
                            tax = save_res.get("taxonomy") or {}
                            if tax.get("created_category"):
                                self._progress.new_categories_count += 1
                            if tax.get("created_subcategory"):
                                self._progress.new_subcategories_count += 1
                            self._add_message(
                                f"SAVED #{save_res.get('sr_no')}: {item.data.get('business_name')} "
                                f"[{item.data.get('source_country')}] -> {tax.get('category')} / {tax.get('subcategory')}"
                            )
                            if self.on_idea_saved:
                                try:
                                    self.on_idea_saved(
                                        {
                                            "event": "idea_saved",
                                            "idea_id": save_res.get("idea_id"),
                                            "sr_no": save_res.get("sr_no"),
                                            "business_name": item.data.get("business_name"),
                                            "country": item.data.get("source_country"),
                                            "category": tax.get("category"),
                                            "subcategory": tax.get("subcategory"),
                                        }
                                    )
                                except Exception:
                                    pass
            except Exception as exc:
                duration_ms = int((time.monotonic() - t0) * 1000)
                logger.exception("International research failed for %s (%s): %s", country, category, exc)
                with self._lock:
                    self._progress.processed_count += 1
                    self._progress.failed_count += 1
                    self._progress.last_error = str(exc)
                    self._add_message(f"FAILED {country} ({category}): {exc}")

                self.db_manager.log_international_attempt(
                    batch_id=batch_id,
                    target_country=country,
                    target_category=category,
                    business_name="",
                    ai_provider=researcher.provider,
                    ai_model=researcher.model,
                    status="FAILED",
                    duration_ms=duration_ms,
                    error_message=str(exc),
                )

            snap = self.get_progress()
            cp_payload = {
                "batch_id": batch_id,
                "countries": clean_countries,
                "categories": clean_categories,
                "requested_count": len(work_plan),
                "next_index": idx + 1,
                "status": "STOPPED" if self._stop_event.is_set() else "RUNNING",
            }
            self.checkpoint_store.save_checkpoint(cp_payload)
            self.db_manager.upsert_automation_run(
                batch_id=batch_id,
                countries=clean_countries,
                categories=clean_categories,
                requested_count=len(work_plan),
                status=cp_payload["status"],
                processed_count=snap.processed_count,
                succeeded_count=snap.succeeded_count,
                failed_count=snap.failed_count,
                duplicate_count=snap.duplicate_count,
                checkpoint=cp_payload,
            )

        final_state = "STOPPED" if self._stop_event.is_set() else "COMPLETED"
        if self.auto_export_excel and self._progress.succeeded_count > 0:
            try:
                exported_path = InternationalExcelExporter(self.db_manager).export_to_file()
                with self._lock:
                    self._add_message(f"Auto-exported Excel: {exported_path.name}")
            except Exception as exp_exc:
                logger.warning("Auto-export Excel warning: %s", exp_exc)

        with self._lock:
            self._progress.state = final_state
            self._progress.current_item_label = ""
            self._progress.finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._add_message(
                f"Run {batch_id} finished ({final_state}): {self._progress.succeeded_count} saved, "
                f"{self._progress.duplicate_count} duplicate(s), {self._progress.failed_count} failed."
            )

        final_snap = self.get_progress()
        if final_state == "COMPLETED":
            self.checkpoint_store.clear_checkpoint()
        elif final_state == "STOPPED":
            existing_cp = self.checkpoint_store.load_checkpoint() or {
                "batch_id": batch_id,
                "countries": clean_countries,
                "categories": clean_categories,
                "requested_count": len(work_plan),
                "next_index": start_index,
            }
            existing_cp["status"] = "STOPPED"
            self.checkpoint_store.save_checkpoint(existing_cp)

        self.db_manager.upsert_automation_run(
            batch_id=batch_id,
            countries=clean_countries,
            categories=clean_categories,
            requested_count=len(work_plan),
            status=final_state,
            processed_count=final_snap.processed_count,
            succeeded_count=final_snap.succeeded_count,
            failed_count=final_snap.failed_count,
            duplicate_count=final_snap.duplicate_count,
            finished=True,
        )
        return final_snap
