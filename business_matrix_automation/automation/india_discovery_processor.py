"""Background automation processor & SSE task manager for India AI Business Discovery."""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from automation.retry_manager import RetryManager
from config.settings import get_settings
from database.integrated_db import IntegratedMatrixRepository
from research.ai_research import RateLimiter
from research.india_idea_generator import GeneratedIndiaIdea, IndiaIdeaGenerator

logger = logging.getLogger("business_matrix.india_discovery")


@dataclass
class IndiaDiscoveryProgress:
    """Live telemetry snapshot for India AI Business Discovery automation."""

    batch_id: str = ""
    state: str = "IDLE"  # IDLE | RUNNING | PAUSED | STOPPED | COMPLETED | FAILED
    target_categories: List[str] = field(default_factory=list)
    sector_hint: str = ""
    requested_count: int = 0
    processed_count: int = 0
    succeeded_count: int = 0
    pending_approval_count: int = 0
    failed_count: int = 0
    duplicate_count: int = 0
    new_categories_count: int = 0
    new_subcategories_count: int = 0
    current_item_label: str = ""
    generated_categories: List[str] = field(default_factory=list)
    generated_subcategories: List[str] = field(default_factory=list)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    last_error: Optional[str] = None
    recent_messages: List[str] = field(default_factory=list)


class IndiaDiscoveryProcessor:
    """Executes AI Business Idea Discovery -> Taxonomy Creation -> Validation -> MySQL -> Live Sync."""

    def __init__(
        self,
        repo: IntegratedMatrixRepository,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: bool = True,
        auto_approve_verified: Optional[bool] = None,
        rate_limit_rpm: Optional[int] = None,
        max_retries: Optional[int] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        settings = get_settings()
        self.repo = repo
        self.provider = (provider or settings.default_ai_provider).lower()
        self.model = model
        self.enable_web_search = enable_web_search
        self.auto_approve_verified = (
            settings.auto_approve_verified if auto_approve_verified is None else auto_approve_verified
        )
        self.rate_limiter = RateLimiter(rpm=rate_limit_rpm or settings.api_rate_limit_rpm)
        self.retry_manager = RetryManager(
            max_retries=max_retries or settings.max_retries,
            base_delay=settings.retry_base_delay,
        )
        self.on_event = on_event

        self._lock = threading.RLock()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._stop_event = threading.Event()
        self._progress = IndiaDiscoveryProgress()

    def pause(self) -> None:
        self._pause_event.clear()
        with self._lock:
            if self._progress.state == "RUNNING":
                self._progress.state = "PAUSED"
                self._add_message("Automation paused by user.")

    def resume(self) -> None:
        self._pause_event.set()
        with self._lock:
            if self._progress.state == "PAUSED":
                self._progress.state = "RUNNING"
                self._add_message("Automation resumed by user.")

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()
        with self._lock:
            if self._progress.state in {"RUNNING", "PAUSED"}:
                self._progress.state = "STOPPED"
                self._add_message("Stop requested; completing active step.")

    def _add_message(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._progress.recent_messages.insert(0, f"[{ts}] {msg}")
        self._progress.recent_messages = self._progress.recent_messages[:80]

    def _emit(self, payload: Dict[str, Any]) -> None:
        if self.on_event:
            try:
                self.on_event(payload)
            except Exception:
                pass

    def get_progress(self) -> IndiaDiscoveryProgress:
        with self._lock:
            return IndiaDiscoveryProgress(
                batch_id=self._progress.batch_id,
                state=self._progress.state,
                target_categories=list(self._progress.target_categories),
                sector_hint=self._progress.sector_hint,
                requested_count=self._progress.requested_count,
                processed_count=self._progress.processed_count,
                succeeded_count=self._progress.succeeded_count,
                pending_approval_count=self._progress.pending_approval_count,
                failed_count=self._progress.failed_count,
                duplicate_count=self._progress.duplicate_count,
                new_categories_count=self._progress.new_categories_count,
                new_subcategories_count=self._progress.new_subcategories_count,
                current_item_label=self._progress.current_item_label,
                generated_categories=list(self._progress.generated_categories),
                generated_subcategories=list(self._progress.generated_subcategories),
                started_at=self._progress.started_at,
                finished_at=self._progress.finished_at,
                last_error=self._progress.last_error,
                recent_messages=list(self._progress.recent_messages),
            )

    def run_discovery(
        self,
        categories: Optional[List[str]] = None,
        sector_hint: str = "",
        total_ideas: int = 3,
        chunk_size: int = 3,
        generator: Optional[IndiaIdeaGenerator] = None,
    ) -> IndiaDiscoveryProgress:
        """Run batch AI discovery -> validation -> duplicate check -> MySQL -> live website sync."""
        self._stop_event.clear()
        self._pause_event.set()

        clean_cats = [c.strip() for c in (categories or ["Auto-Discover"]) if c and c.strip()] or ["Auto-Discover"]
        requested = max(1, int(total_ideas))
        batch_id = f"ind_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

        ai_gen = generator or IndiaIdeaGenerator(
            provider=self.provider,
            model=self.model,
            enable_web_search=self.enable_web_search,
            rate_limiter=self.rate_limiter,
            auto_approve_verified=self.auto_approve_verified,
        )

        with self._lock:
            self._progress = IndiaDiscoveryProgress(
                batch_id=batch_id,
                state="RUNNING",
                target_categories=clean_cats,
                sector_hint=sector_hint,
                requested_count=requested,
                started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            self._add_message(f"Started AI Discovery {batch_id}: {requested} idea(s) for {', '.join(clean_cats)}")

        self._emit({"event": "run_started", "batch_id": batch_id, "requested_count": requested})

        generated_total = 0
        cat_cursor = 0
        while generated_total < requested:
            while not self._pause_event.is_set():
                if self._stop_event.is_set():
                    break
                time.sleep(0.25)
            if self._stop_event.is_set():
                break

            cat_hint = clean_cats[cat_cursor % len(clean_cats)]
            cat_cursor += 1
            to_request = min(chunk_size, requested - generated_total)

            with self._lock:
                self._progress.current_item_label = (
                    f"Batch {generated_total + 1}-{generated_total + to_request}/{requested} | {cat_hint}"
                )

            known_cats = [c["category"] for c in self.repo.query_categories_detailed()]
            existing_titles = self.repo.get_existing_idea_titles(category=cat_hint, limit=60)
            t0 = time.monotonic()

            try:
                ideas: List[GeneratedIndiaIdea]
                ideas, _attempts = self.retry_manager.run_with_retry(
                    lambda ch=cat_hint, cnt=to_request, kc=known_cats, et=existing_titles: ai_gen.generate_ideas(
                        category_hint=ch,
                        sector_hint=sector_hint,
                        count=cnt,
                        existing_categories=kc,
                        existing_titles=et,
                    ),
                    label=f"IndiaDiscovery({cat_hint})",
                )
                duration_ms = int((time.monotonic() - t0) * 1000)

                for idea in ideas:
                    save_res = self.repo.save_generated_india_idea(
                        data=idea.data,
                        verification_status=idea.verification_status,
                        approval_status=idea.approval_status,
                        record_source="ai_generated",
                        ai_provider=idea.provider,
                        ai_model=idea.model,
                        batch_id=batch_id,
                        duration_ms=duration_ms,
                        warnings=idea.warnings,
                        source_records=idea.source_records,
                        category_description=idea.category_description,
                        subcategory_description=idea.subcategory_description,
                    )
                    generated_total += 1
                    with self._lock:
                        self._progress.processed_count += 1
                        if save_res.get("duplicate"):
                            self._progress.duplicate_count += 1
                            self._add_message(f"DUPLICATE skipped: {idea.data.get('business_name')}")
                        elif save_res.get("inserted"):
                            if idea.approval_status == "Pending":
                                self._progress.pending_approval_count += 1
                            else:
                                self._progress.succeeded_count += 1
                            tax = save_res.get("taxonomy") or {}
                            if tax.get("created_category"):
                                self._progress.new_categories_count += 1
                                self._progress.generated_categories.append(tax["category"])
                            if tax.get("created_subcategory"):
                                self._progress.new_subcategories_count += 1
                                self._progress.generated_subcategories.append(
                                    f"{tax['category']} -> {tax['subcategory']}"
                                )
                            self._add_message(
                                f"SAVED #{save_res.get('sr_no')}: {save_res.get('business_name')} "
                                f"[{tax.get('category')} / {tax.get('subcategory')}] ({idea.approval_status})"
                            )
                            self._emit(
                                {
                                    "event": "idea_saved",
                                    "batch_id": batch_id,
                                    "idea_id": save_res.get("idea_id"),
                                    "business_name": save_res.get("business_name"),
                                    "economic_sector": tax.get("economic_sector"),
                                    "category": tax.get("category"),
                                    "subcategory": tax.get("subcategory"),
                                    "created_category": tax.get("created_category"),
                                    "created_subcategory": tax.get("created_subcategory"),
                                    "approval_status": idea.approval_status,
                                }
                            )
            except Exception as exc:
                duration_ms = int((time.monotonic() - t0) * 1000)
                generated_total += to_request
                logger.exception("India AI discovery failed for %s: %s", cat_hint, exc)
                status_tag = "REJECTED" if "invalid" in str(exc).lower() or "validation" in str(exc).lower() else "FAILED"
                self.repo.log_ai_research(
                    batch_id=batch_id,
                    research_mode="india_discovery",
                    economic_sector=sector_hint or "",
                    category=cat_hint,
                    subcategory="",
                    business_name="",
                    ai_provider=ai_gen.provider,
                    ai_model=ai_gen.model,
                    status=status_tag,
                    duration_ms=duration_ms,
                    error_message=str(exc),
                )
                with self._lock:
                    self._progress.processed_count += to_request
                    self._progress.failed_count += to_request
                    self._progress.last_error = str(exc)
                    self._add_message(f"{status_tag} ({cat_hint}): {exc}")

        final_state = "STOPPED" if self._stop_event.is_set() else "COMPLETED"
        with self._lock:
            self._progress.state = final_state
            self._progress.current_item_label = ""
            self._progress.finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._add_message(
                f"Run {batch_id} {final_state}: {self._progress.succeeded_count} approved, "
                f"{self._progress.pending_approval_count} pending, "
                f"{self._progress.duplicate_count} duplicate(s), {self._progress.failed_count} failed."
            )

        snap = self.get_progress()
        self._emit(
            {
                "event": "run_finished",
                "batch_id": batch_id,
                "state": final_state,
                "succeeded_count": snap.succeeded_count,
                "new_categories_count": snap.new_categories_count,
                "new_subcategories_count": snap.new_subcategories_count,
            }
        )
        return snap


class IndiaDiscoveryTaskManager:
    """Thread-safe background coordinator, scheduler, and SSE broadcaster."""

    def __init__(self, repo: IntegratedMatrixRepository) -> None:
        self.repo = repo
        self._lock = threading.RLock()
        self._processor: Optional[IndiaDiscoveryProcessor] = None
        self._worker: Optional[threading.Thread] = None
        self._last_progress = IndiaDiscoveryProgress()
        self._subscribers: List[queue.Queue[Dict[str, Any]]] = []
        self._scheduler_stop = threading.Event()
        self._scheduler_thread: Optional[threading.Thread] = None

    def is_running(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    def subscribe(self) -> queue.Queue[Dict[str, Any]]:
        q: queue.Queue[Dict[str, Any]] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[Dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def broadcast(self, event_payload: Dict[str, Any]) -> None:
        with self._lock:
            dead: List[queue.Queue[Dict[str, Any]]] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(event_payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)

    def start_async(
        self,
        categories: Optional[List[str]] = None,
        sector_hint: str = "",
        total_ideas: int = 3,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: bool = True,
        auto_approve_verified: Optional[bool] = None,
        rate_limit_rpm: Optional[int] = None,
    ) -> bool:
        with self._lock:
            if self.is_running():
                return False

            processor = IndiaDiscoveryProcessor(
                repo=self.repo,
                provider=provider,
                model=model,
                enable_web_search=enable_web_search,
                auto_approve_verified=auto_approve_verified,
                rate_limit_rpm=rate_limit_rpm,
                on_event=self.broadcast,
            )
            self._processor = processor

            def _runner() -> None:
                try:
                    res = processor.run_discovery(
                        categories=categories,
                        sector_hint=sector_hint,
                        total_ideas=total_ideas,
                    )
                    with self._lock:
                        self._last_progress = res
                except Exception as exc:
                    logger.exception("India discovery thread crashed: %s", exc)
                    with self._lock:
                        self._last_progress = processor.get_progress()
                        self._last_progress.state = "FAILED"
                        self._last_progress.last_error = str(exc)
                    self.broadcast({"event": "run_failed", "error": str(exc)})

            t = threading.Thread(target=_runner, name="IndiaDiscoveryWorker", daemon=True)
            self._worker = t
            t.start()
            return True

    def pause(self) -> None:
        with self._lock:
            if self._processor is not None:
                self._processor.pause()
                self.broadcast({"event": "paused"})

    def resume(self) -> None:
        with self._lock:
            if self._processor is not None:
                self._processor.resume()
                self.broadcast({"event": "resumed"})

    def stop(self) -> None:
        with self._lock:
            if self._processor is not None:
                self._processor.stop()
                self.broadcast({"event": "stopped"})

    def get_progress(self) -> IndiaDiscoveryProgress:
        with self._lock:
            if self._processor is not None:
                return self._processor.get_progress()
            return self._last_progress

    def start_scheduler(self, interval_minutes: int, categories: Optional[List[str]] = None, count: int = 2) -> None:
        """Optional periodic background research job."""
        if interval_minutes <= 0:
            return
        self.stop_scheduler()
        self._scheduler_stop.clear()

        def _loop() -> None:
            interval_sec = max(60, interval_minutes * 60)
            while not self._scheduler_stop.wait(interval_sec):
                if not self.is_running():
                    self.start_async(categories=categories or ["Auto-Discover"], total_ideas=count)

        t = threading.Thread(target=_loop, name="IndiaDiscoveryScheduler", daemon=True)
        self._scheduler_thread = t
        t.start()

    def stop_scheduler(self) -> None:
        self._scheduler_stop.set()
