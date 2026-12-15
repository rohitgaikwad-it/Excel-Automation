"""Chunked batch processor supporting 200,000+ rows with pause, resume, stop, and checkpoints."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from automation.retry_manager import RetryManager
from config.settings import get_settings
from database.connection import DatabaseManager
from excel.excel_reader import ExcelReader, ExcelRowTask
from excel.excel_updater import ExcelUpdater, WorkbookLockedError, is_workbook_writable
from research.ai_research import AIBusinessResearcher, RateLimiter, ResearchOutcome

logger = logging.getLogger("business_matrix.batch_processor")


@dataclass
class BatchProgress:
    """Live telemetry snapshot for batch processing."""

    batch_id: str = ""
    state: str = "IDLE"  # IDLE | RUNNING | PAUSED | STOPPED | COMPLETED | FAILED
    total_queued: int = 0
    processed_count: int = 0
    succeeded_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    current_batch_index: int = 0
    total_batches: int = 0
    current_item_label: str = ""
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    last_error: Optional[str] = None
    recent_messages: List[str] = field(default_factory=list)


class CheckpointStore:
    """Lightweight local JSON checkpoint store complementing MySQL processing_status."""

    def __init__(self, path: Optional[Path] = None) -> None:
        settings = get_settings()
        self.path = path or (settings.log_dir / "checkpoint.json")
        self._lock = threading.Lock()

    def load_completed_hashes(self) -> Set[str]:
        with self._lock:
            if not self.path.exists():
                return set()
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                return set(data.get("completed_hashes", []))
            except Exception:
                return set()

    def save_completed_hash(self, record_hash: str) -> None:
        with self._lock:
            data: Dict[str, Any] = {"completed_hashes": [], "updated_at": ""}
            if self.path.exists():
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            hashes = set(data.get("completed_hashes", []))
            hashes.add(record_hash)
            data["completed_hashes"] = sorted(hashes)
            data["updated_at"] = datetime.now().isoformat(timespec="seconds")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class BatchProcessor:
    """Executes the 11-step Business Matrix workflow in configurable batches."""

    def __init__(
        self,
        workbook_path: str | Path,
        db_manager: Optional[DatabaseManager] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        batch_size: Optional[int] = None,
        enable_web_search: bool = True,
        rate_limit_rpm: Optional[int] = None,
        max_retries: Optional[int] = None,
        on_row_completed: Optional[Callable[[ExcelRowTask, ResearchOutcome], None]] = None,
        backup_dir: Optional[str | Path] = None,
        checkpoint_path: Optional[str | Path] = None,
    ) -> None:
        settings = get_settings()
        self.workbook_path = Path(workbook_path)
        self.backup_dir = Path(backup_dir) if backup_dir else settings.backup_dir
        self.db_manager = db_manager
        self.provider = (provider or settings.default_ai_provider).lower()
        self.model = model
        self.batch_size = max(1, batch_size or settings.batch_size)
        self.enable_web_search = enable_web_search
        self.rate_limiter = RateLimiter(rpm=rate_limit_rpm or settings.api_rate_limit_rpm)
        self.retry_manager = RetryManager(
            max_retries=max_retries or settings.max_retries,
            base_delay=settings.retry_base_delay,
        )
        self.on_row_completed = on_row_completed
        self.checkpoint_store = CheckpointStore(path=Path(checkpoint_path) if checkpoint_path else None)

        self._lock = threading.RLock()
        self._pause_event = threading.Event()
        self._pause_event.set()  # Set means NOT paused
        self._stop_event = threading.Event()
        self._progress = BatchProgress()

    def pause(self) -> None:
        self._pause_event.clear()
        with self._lock:
            if self._progress.state == "RUNNING":
                self._progress.state = "PAUSED"
                self._add_message("Batch processing paused by user.")

    def resume(self) -> None:
        self._pause_event.set()
        with self._lock:
            if self._progress.state == "PAUSED":
                self._progress.state = "RUNNING"
                self._add_message("Batch processing resumed by user.")

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()
        with self._lock:
            if self._progress.state in {"RUNNING", "PAUSED"}:
                self._progress.state = "STOPPED"
                self._add_message("Stop signal received; finishing current atomic step.")

    def get_progress(self) -> BatchProgress:
        with self._lock:
            return BatchProgress(
                batch_id=self._progress.batch_id,
                state=self._progress.state,
                total_queued=self._progress.total_queued,
                processed_count=self._progress.processed_count,
                succeeded_count=self._progress.succeeded_count,
                failed_count=self._progress.failed_count,
                skipped_count=self._progress.skipped_count,
                current_batch_index=self._progress.current_batch_index,
                total_batches=self._progress.total_batches,
                current_item_label=self._progress.current_item_label,
                started_at=self._progress.started_at,
                finished_at=self._progress.finished_at,
                last_error=self._progress.last_error,
                recent_messages=list(self._progress.recent_messages),
            )

    def _add_message(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._progress.recent_messages.insert(0, f"[{ts}] {msg}")
        self._progress.recent_messages = self._progress.recent_messages[:60]

    def _load_known_completed_hashes(self) -> Set[str]:
        hashes = self.checkpoint_store.load_completed_hashes()
        if self.db_manager is not None:
            try:
                hashes |= self.db_manager.get_completed_hashes()
            except Exception as exc:
                logger.warning("Could not load completed hashes from DB (using local checkpoint): %s", exc)
        return hashes

    def process_tasks(
        self,
        tasks: Optional[List[ExcelRowTask]] = None,
        max_records: Optional[int] = None,
        skip_already_completed_hash: bool = True,
    ) -> BatchProgress:
        """
        Process either the supplied list of ExcelRowTask or scan the workbook for pending rows.
        Chunks tasks by `self.batch_size` and flushes Excel + MySQL after each batch.
        """
        self._stop_event.clear()
        self._pause_event.set()

        batch_id = f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        reader = ExcelReader(self.workbook_path)
        updater = ExcelUpdater(self.workbook_path, backup_dir=self.backup_dir)
        researcher = AIBusinessResearcher(
            provider=self.provider,
            model=self.model,
            enable_web_search=self.enable_web_search,
            rate_limiter=self.rate_limiter,
        )

        if tasks is None:
            tasks = reader.get_pending_rows(limit=max_records)
        elif max_records is not None:
            tasks = tasks[:max_records]

        known_hashes = self._load_known_completed_hashes() if skip_already_completed_hash else set()
        filtered_tasks: List[ExcelRowTask] = []
        skipped_initial = 0
        seen_in_run: Set[str] = set()

        for task in tasks:
            if not task.needs_research:
                skipped_initial += 1
                continue
            if task.fingerprint in seen_in_run:
                skipped_initial += 1
                continue
            if skip_already_completed_hash and task.fingerprint in known_hashes:
                skipped_initial += 1
                continue
            seen_in_run.add(task.fingerprint)
            filtered_tasks.append(task)

        total_batches = (len(filtered_tasks) + self.batch_size - 1) // self.batch_size if filtered_tasks else 0

        with self._lock:
            self._progress = BatchProgress(
                batch_id=batch_id,
                state="RUNNING" if filtered_tasks else "COMPLETED",
                total_queued=len(filtered_tasks),
                skipped_count=skipped_initial,
                total_batches=total_batches,
                started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            self._add_message(
                f"Batch {batch_id} initialized: {len(filtered_tasks)} pending, {skipped_initial} skipped."
            )

        if not filtered_tasks:
            with self._lock:
                self._progress.finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return self.get_progress()

        if not is_workbook_writable(self.workbook_path):
            msg = (
                f"Workbook '{self.workbook_path}' is currently locked (likely open in Excel). "
                "Close Excel first or switch to 'input/Business Ideas.xlsx' in Excel Upload."
            )
            with self._lock:
                self._progress.state = "FAILED"
                self._progress.last_error = msg
                self._progress.finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._add_message(f"ABORTED BEFORE AI CALLS: {msg}")
            raise WorkbookLockedError(msg)

        for batch_idx in range(total_batches):
            if self._stop_event.is_set():
                break

            start_i = batch_idx * self.batch_size
            chunk = filtered_tasks[start_i : start_i + self.batch_size]

            with self._lock:
                self._progress.current_batch_index = batch_idx + 1
                self._add_message(f"Starting chunk {batch_idx + 1}/{total_batches} ({len(chunk)} row(s))")

            excel_row_updates: List[Dict[str, Any]] = []
            excel_source_records: List[Dict[str, Any]] = []
            chunk_outcomes: List[tuple[ExcelRowTask, ResearchOutcome, int]] = []

            for task in chunk:
                # Honor pause and stop between every record
                while not self._pause_event.is_set():
                    if self._stop_event.is_set():
                        break
                    time.sleep(0.25)
                if self._stop_event.is_set():
                    break

                with self._lock:
                    self._progress.current_item_label = f"Row {task.row_number} | {task.subcategory}"

                if self.db_manager is not None:
                    try:
                        self.db_manager.mark_processing_state(
                            sr_no=task.sr_no,
                            category=task.category,
                            subcategory=task.subcategory,
                            status="IN_PROGRESS",
                            workbook_path=str(self.workbook_path),
                            excel_row_number=task.row_number,
                            batch_id=batch_id,
                        )
                    except Exception as exc:
                        logger.warning("Failed to mark IN_PROGRESS in DB: %s", exc)

                t0 = time.monotonic()
                try:
                    outcome, _attempts = self.retry_manager.run_with_retry(
                        lambda t=task: researcher.research_business(t.sr_no, t.category, t.subcategory),
                        label=f"Sr.No={task.sr_no} ({task.subcategory})",
                    )
                    duration_ms = int((time.monotonic() - t0) * 1000)

                    # Only supply data for empty keys so verified cells are strictly preserved
                    filtered_data = {
                        k: v for k, v in outcome.data.items() if k in set(task.empty_json_keys)
                    }
                    excel_row_updates.append(
                        {
                            "row_number": task.row_number,
                            "sr_no": task.sr_no,
                            "category": task.category,
                            "subcategory": task.subcategory,
                            "data": filtered_data,
                        }
                    )
                    excel_source_records.extend(outcome.source_records)
                    chunk_outcomes.append((task, outcome, duration_ms))
                except Exception as exc:
                    duration_ms = int((time.monotonic() - t0) * 1000)
                    logger.exception("Failed researching Row %s (%s): %s", task.row_number, task.subcategory, exc)
                    with self._lock:
                        self._progress.processed_count += 1
                        self._progress.failed_count += 1
                        self._progress.last_error = str(exc)
                        self._add_message(f"FAILED Row {task.row_number} ({task.subcategory}): {exc}")

                    if self.db_manager is not None:
                        try:
                            self.db_manager.log_failure(
                                sr_no=task.sr_no,
                                category=task.category,
                                subcategory=task.subcategory,
                                ai_provider=researcher.provider,
                                ai_model=researcher.model,
                                error_message=str(exc),
                                retry_count=self.retry_manager.max_retries,
                                workbook_path=str(self.workbook_path),
                                excel_row_number=task.row_number,
                                batch_id=batch_id,
                                duration_ms=duration_ms,
                            )
                        except Exception as db_exc:
                            logger.warning("Failed logging failure to DB: %s", db_exc)

            # Flush chunk updates atomically to Excel (backup created before write)
            if excel_row_updates:
                try:
                    update_summary, _ = self.retry_manager.run_with_retry(
                        lambda: updater.update_rows(
                            row_updates=excel_row_updates,
                            source_records=excel_source_records,
                            overwrite_existing=False,
                            create_backup=True,
                        ),
                        label=f"Excel save chunk {batch_idx + 1}",
                    )
                    with self._lock:
                        self._add_message(
                            f"Excel saved chunk {batch_idx + 1}: {update_summary['updated_rows']} row(s), "
                            f"{update_summary['updated_cells']} cell(s), {update_summary['sources_added']} source(s)."
                        )

                    # Persist completed items to MySQL & checkpoint store
                    for task, outcome, duration_ms in chunk_outcomes:
                        if self.db_manager is not None:
                            try:
                                self.db_manager.save_completed_research(
                                    sr_no=task.sr_no,
                                    category=task.category,
                                    subcategory=task.subcategory,
                                    data=outcome.data,
                                    source_records=outcome.source_records,
                                    verification_status=outcome.verification_status,
                                    ai_provider=outcome.provider,
                                    ai_model=outcome.model,
                                    workbook_path=str(self.workbook_path),
                                    excel_row_number=task.row_number,
                                    batch_id=batch_id,
                                    duration_ms=duration_ms,
                                    warnings=outcome.validation_warnings,
                                )
                            except Exception as db_exc:
                                logger.warning("MySQL save warning for Row %s: %s", task.row_number, db_exc)

                        self.checkpoint_store.save_completed_hash(task.fingerprint)
                        if self.on_row_completed:
                            self.on_row_completed(task, outcome)

                        with self._lock:
                            self._progress.processed_count += 1
                            self._progress.succeeded_count += 1
                            self._add_message(
                                f"COMPLETED Row {task.row_number} | {task.subcategory} ({outcome.verification_status})"
                            )
                except Exception as excel_exc:
                    logger.exception("Excel save failed for chunk %d: %s", batch_idx + 1, excel_exc)
                    with self._lock:
                        self._progress.last_error = str(excel_exc)
                        self._add_message(f"EXCEL SAVE ERROR (chunk {batch_idx + 1}): {excel_exc}")
                    for task, _outcome, duration_ms in chunk_outcomes:
                        with self._lock:
                            self._progress.processed_count += 1
                            self._progress.failed_count += 1
                        if self.db_manager is not None:
                            try:
                                self.db_manager.log_failure(
                                    sr_no=task.sr_no,
                                    category=task.category,
                                    subcategory=task.subcategory,
                                    ai_provider=researcher.provider,
                                    ai_model=researcher.model,
                                    error_message=f"Excel save failed: {excel_exc}",
                                    retry_count=self.retry_manager.max_retries,
                                    workbook_path=str(self.workbook_path),
                                    excel_row_number=task.row_number,
                                    batch_id=batch_id,
                                    duration_ms=duration_ms,
                                )
                            except Exception:
                                pass

        with self._lock:
            if self._stop_event.is_set():
                self._progress.state = "STOPPED"
            else:
                self._progress.state = "COMPLETED"
            self._progress.current_item_label = ""
            self._progress.finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._add_message(
                f"Batch {batch_id} finished ({self._progress.state}): "
                f"{self._progress.succeeded_count} succeeded, {self._progress.failed_count} failed."
            )

        return self.get_progress()
