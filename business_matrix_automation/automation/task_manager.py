"""Background task coordinator uniting Watchdog monitoring and batch execution."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable, List, Optional

from automation.batch_processor import BatchProcessor, BatchProgress, CheckpointStore
from config.settings import get_settings
from database.connection import DatabaseManager
from excel.excel_monitor import ExcelMonitor, MonitorStatus
from excel.excel_reader import ExcelRowTask

logger = logging.getLogger("business_matrix.task_manager")


class BackgroundTaskManager:
    """Thread-safe manager for background Watchdog monitoring and batch processing."""

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        checkpoint_path: Optional[str | Path] = None,
        on_row_completed_callback: Optional[Callable[[ExcelRowTask, object], None]] = None,
    ) -> None:
        self.db_manager = db_manager
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path else None
        self._on_row_completed_callback = on_row_completed_callback
        self._lock = threading.RLock()
        self._monitor: Optional[ExcelMonitor] = None
        self._batch_processor: Optional[BatchProcessor] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._last_progress = BatchProgress()

    def is_batch_running(self) -> bool:
        with self._lock:
            return self._worker_thread is not None and self._worker_thread.is_alive()

    def start_batch_async(
        self,
        workbook_path: str | Path,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        batch_size: Optional[int] = None,
        enable_web_search: bool = True,
        rate_limit_rpm: Optional[int] = None,
        max_records: Optional[int] = None,
        tasks: Optional[List[ExcelRowTask]] = None,
        skip_already_completed: bool = True,
    ) -> bool:
        """Launch batch processing in a background daemon thread. Returns False if already running."""
        with self._lock:
            if self.is_batch_running():
                return False

            processor = BatchProcessor(
                workbook_path=workbook_path,
                db_manager=self.db_manager,
                provider=provider,
                model=model,
                batch_size=batch_size,
                enable_web_search=enable_web_search,
                rate_limit_rpm=rate_limit_rpm,
                on_row_completed=self._on_row_completed,
                checkpoint_path=self.checkpoint_path,
            )
            self._batch_processor = processor

            def _runner() -> None:
                try:
                    result = processor.process_tasks(
                        tasks=tasks,
                        max_records=max_records,
                        skip_already_completed_hash=skip_already_completed,
                    )
                    with self._lock:
                        self._last_progress = result
                except Exception as exc:
                    logger.exception("Background batch thread crashed: %s", exc)
                    with self._lock:
                        self._last_progress = processor.get_progress()
                        self._last_progress.state = "FAILED"
                        self._last_progress.last_error = str(exc)

            thread = threading.Thread(target=_runner, name="BusinessMatrixBatchWorker", daemon=True)
            self._worker_thread = thread
            thread.start()
            return True

    def _on_row_completed(self, task: ExcelRowTask, outcome: object) -> None:
        with self._lock:
            if self._monitor is not None:
                self._monitor.mark_processed(task.fingerprint)
        if self._on_row_completed_callback is not None:
            try:
                self._on_row_completed_callback(task, outcome)
            except Exception as exc:
                logger.warning("Row completed callback error: %s", exc)

    def pause_batch(self) -> None:
        with self._lock:
            if self._batch_processor is not None:
                self._batch_processor.pause()

    def resume_batch(self) -> None:
        with self._lock:
            if self._batch_processor is not None:
                self._batch_processor.resume()

    def stop_batch(self) -> None:
        with self._lock:
            if self._batch_processor is not None:
                self._batch_processor.stop()

    def get_batch_progress(self) -> BatchProgress:
        with self._lock:
            if self._batch_processor is not None:
                return self._batch_processor.get_progress()
            return self._last_progress

    def start_monitor(
        self,
        workbook_path: str | Path,
        mode: str = "automatic",
        provider: Optional[str] = None,
        model: Optional[str] = None,
        batch_size: Optional[int] = None,
        enable_web_search: bool = True,
    ) -> None:
        """Start the Watchdog monitor; in automatic mode, new rows trigger background batch runs."""
        with self._lock:
            self.stop_monitor()
            known_hashes = CheckpointStore(path=self.checkpoint_path).load_completed_hashes()
            if self.db_manager is not None:
                try:
                    known_hashes |= self.db_manager.get_completed_hashes()
                except Exception:
                    pass

            def _on_detected(detected_tasks: List[ExcelRowTask]) -> None:
                settings = get_settings()
                started = self.start_batch_async(
                    workbook_path=workbook_path,
                    provider=provider or settings.default_ai_provider,
                    model=model,
                    batch_size=batch_size or settings.batch_size,
                    enable_web_search=enable_web_search,
                    tasks=detected_tasks,
                    skip_already_completed=True,
                )
                if not started:
                    logger.info("Batch already running; newly detected rows will be picked up next scan.")

            monitor = ExcelMonitor(
                workbook_path=workbook_path,
                on_pending_rows=_on_detected,
                known_completed_fingerprints=known_hashes,
            )
            self._monitor = monitor
            monitor.start(mode=mode, run_initial_scan=True)

    def pause_monitor(self) -> None:
        with self._lock:
            if self._monitor is not None:
                self._monitor.pause()

    def resume_monitor(self) -> None:
        with self._lock:
            if self._monitor is not None:
                self._monitor.resume()

    def stop_monitor(self) -> None:
        with self._lock:
            if self._monitor is not None:
                self._monitor.stop()
                self._monitor = None

    def trigger_manual_scan(self) -> List[ExcelRowTask]:
        with self._lock:
            if self._monitor is not None:
                return self._monitor.scan_once(include_previously_seen=False)
        return []

    def get_monitor_status(self) -> Optional[MonitorStatus]:
        with self._lock:
            if self._monitor is not None:
                return self._monitor.get_status()
            return None
