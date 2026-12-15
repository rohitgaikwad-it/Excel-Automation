"""Background task manager & live event broadcaster for Outside India automation."""

from __future__ import annotations

import logging
import queue
import threading
from typing import Any, Dict, List, Optional

from automation.international_processor import InternationalAutomationProcessor, InternationalAutomationProgress
from database.international_db import InternationalDatabaseManager

logger = logging.getLogger("business_matrix.international_task_manager")


class InternationalTaskManager:
    """Thread-safe coordinator for background international AI research and SSE subscribers."""

    def __init__(self, db_manager: InternationalDatabaseManager) -> None:
        self.db_manager = db_manager
        self._lock = threading.RLock()
        self._processor: Optional[InternationalAutomationProcessor] = None
        self._worker: Optional[threading.Thread] = None
        self._last_progress = InternationalAutomationProgress()
        self._subscribers: List[queue.Queue[Dict[str, Any]]] = []

    def is_running(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    def subscribe(self) -> queue.Queue[Dict[str, Any]]:
        q: queue.Queue[Dict[str, Any]] = queue.Queue(maxsize=100)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[Dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _broadcast(self, event_payload: Dict[str, Any]) -> None:
        with self._lock:
            dead: List[queue.Queue[Dict[str, Any]]] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(event_payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)

    def start_research_async(
        self,
        countries: List[str],
        categories: Optional[List[str]] = None,
        total_ideas: int = 5,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        enable_web_search: bool = True,
        rate_limit_rpm: Optional[int] = None,
        auto_export_excel: bool = True,
        resume_from_checkpoint: bool = False,
    ) -> bool:
        with self._lock:
            if self.is_running():
                return False

            processor = InternationalAutomationProcessor(
                db_manager=self.db_manager,
                provider=provider,
                model=model,
                enable_web_search=enable_web_search,
                rate_limit_rpm=rate_limit_rpm,
                auto_export_excel=auto_export_excel,
                on_idea_saved=self._broadcast,
            )
            self._processor = processor

            def _runner() -> None:
                try:
                    result = processor.run_research(
                        countries=countries,
                        categories=categories,
                        total_ideas=total_ideas,
                        resume_from_checkpoint=resume_from_checkpoint,
                    )
                    with self._lock:
                        self._last_progress = result
                    self._broadcast({"event": "run_finished", "state": result.state, "batch_id": result.batch_id})
                except Exception as exc:
                    logger.exception("International automation thread crashed: %s", exc)
                    with self._lock:
                        self._last_progress = processor.get_progress()
                        self._last_progress.state = "FAILED"
                        self._last_progress.last_error = str(exc)
                    self._broadcast({"event": "run_failed", "error": str(exc)})

            thread = threading.Thread(target=_runner, name="OutsideIndiaResearchWorker", daemon=True)
            self._worker = thread
            thread.start()
            return True

    def pause(self) -> None:
        with self._lock:
            if self._processor is not None:
                self._processor.pause()
                self._broadcast({"event": "paused"})

    def resume(self) -> None:
        with self._lock:
            if self._processor is not None:
                self._processor.resume()
                self._broadcast({"event": "resumed"})

    def stop(self) -> None:
        with self._lock:
            if self._processor is not None:
                self._processor.stop()
                self._broadcast({"event": "stopped"})

    def get_progress(self) -> InternationalAutomationProgress:
        with self._lock:
            if self._processor is not None:
                return self._processor.get_progress()
            return self._last_progress
