"""Watchdog-based real-time Excel monitoring and new-row change detector."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from config.settings import get_settings
from excel.excel_reader import ExcelReader, ExcelRowTask

logger = logging.getLogger("business_matrix.excel_monitor")


@dataclass
class MonitorStatus:
    """Thread-safe snapshot of the Excel file monitor state."""

    is_running: bool = False
    is_paused: bool = False
    mode: str = "automatic"  # "automatic" | "manual"
    workbook_path: str = ""
    last_scan_at: Optional[str] = None
    last_event_at: Optional[str] = None
    pending_detected: int = 0
    processed_fingerprints_count: int = 0
    recent_events: List[str] = field(default_factory=list)


class _WorkbookEventHandler(FileSystemEventHandler):
    """Watchdog event handler filtered strictly to the target Excel workbook."""

    def __init__(self, target_path: Path, on_change: Callable[[], None], debounce_seconds: float) -> None:
        super().__init__()
        self.target_path = target_path.resolve()
        self.on_change = on_change
        self.debounce_seconds = debounce_seconds
        self._timer: Optional[threading.Timer] = None
        self._lock = threading.Lock()

    def _matches_target(self, event_path: str) -> bool:
        try:
            p = Path(event_path).resolve()
        except OSError:
            return False
        if p.name.startswith("~$") or p.suffix.lower() == ".tmp":
            return False
        return p == self.target_path

    def _schedule_trigger(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.debounce_seconds, self.on_change)
            self._timer.daemon = True
            self._timer.start()

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory and self._matches_target(event.src_path):
            self._schedule_trigger()

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory and self._matches_target(event.src_path):
            self._schedule_trigger()

    def on_moved(self, event: FileSystemEvent) -> None:
        dest_path = getattr(event, "dest_path", "")
        if not event.is_directory and (self._matches_target(event.src_path) or self._matches_target(dest_path)):
            self._schedule_trigger()


class ExcelMonitor:
    """Monitors an Excel workbook for newly added rows needing AI research."""

    def __init__(
        self,
        workbook_path: str | Path,
        on_pending_rows: Optional[Callable[[List[ExcelRowTask]], None]] = None,
        debounce_seconds: Optional[float] = None,
        known_completed_fingerprints: Optional[Set[str]] = None,
    ) -> None:
        settings = get_settings()
        self.workbook_path = Path(workbook_path)
        self.on_pending_rows = on_pending_rows
        self.debounce_seconds = (
            debounce_seconds if debounce_seconds is not None else settings.watchdog_debounce_seconds
        )
        self._lock = threading.RLock()
        self._observer: Optional[Observer] = None
        self._status = MonitorStatus(workbook_path=str(self.workbook_path))
        self._seen_fingerprints: Set[str] = set(known_completed_fingerprints or set())
        self._in_flight_fingerprints: Set[str] = set()
        self._last_mtime: float = 0.0

    def mark_processed(self, fingerprint: str) -> None:
        """Mark a business fingerprint so it is not queued repeatedly."""
        with self._lock:
            self._seen_fingerprints.add(fingerprint)
            self._in_flight_fingerprints.discard(fingerprint)
            self._status.processed_fingerprints_count = len(self._seen_fingerprints)

    def unmark_in_flight(self, fingerprint: str) -> None:
        """Allow retry if processing failed before completion."""
        with self._lock:
            self._in_flight_fingerprints.discard(fingerprint)

    def clear_seen_cache(self) -> None:
        with self._lock:
            self._seen_fingerprints.clear()
            self._in_flight_fingerprints.clear()
            self._status.processed_fingerprints_count = 0

    def _record_event(self, message: str) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            self._status.last_event_at = ts
            self._status.recent_events.insert(0, f"[{ts}] {message}")
            self._status.recent_events = self._status.recent_events[:50]

    def scan_once(self, include_previously_seen: bool = False) -> List[ExcelRowTask]:
        """Scan workbook once and return newly detected rows requiring research."""
        if not self.workbook_path.exists():
            self._record_event(f"Workbook not found: {self.workbook_path}")
            return []

        try:
            reader = ExcelReader(self.workbook_path)
            pending_rows = reader.get_pending_rows()
        except Exception as exc:
            logger.exception("Error scanning workbook '%s': %s", self.workbook_path, exc)
            self._record_event(f"Scan error: {exc}")
            return []

        new_tasks: List[ExcelRowTask] = []
        with self._lock:
            for task in pending_rows:
                if task.fingerprint in self._in_flight_fingerprints:
                    continue
                if not include_previously_seen and task.fingerprint in self._seen_fingerprints:
                    continue
                new_tasks.append(task)

            self._status.last_scan_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._status.pending_detected = len(pending_rows)

        if new_tasks:
            self._record_event(f"Detected {len(new_tasks)} new row(s) requiring research.")
        else:
            self._record_event("Scan complete: no new unresearched rows found.")

        return new_tasks

    def _handle_fs_change(self) -> None:
        with self._lock:
            if not self._status.is_running or self._status.is_paused:
                return
            if not self.workbook_path.exists():
                return
            try:
                mtime = self.workbook_path.stat().st_mtime
            except OSError:
                return
            if mtime == self._last_mtime:
                return
            self._last_mtime = mtime

        self._record_event(f"Workbook modification detected: {self.workbook_path.name}")
        tasks = self.scan_once(include_previously_seen=False)
        if tasks and self.on_pending_rows and self._status.mode == "automatic":
            with self._lock:
                for t in tasks:
                    self._in_flight_fingerprints.add(t.fingerprint)
            try:
                self.on_pending_rows(tasks)
            except Exception as exc:
                logger.exception("Monitor callback failed: %s", exc)
                with self._lock:
                    for t in tasks:
                        self._in_flight_fingerprints.discard(t.fingerprint)
                self._record_event(f"Processing callback error: {exc}")

    def start(self, mode: str = "automatic", run_initial_scan: bool = True) -> None:
        """Start Watchdog observer on the workbook's parent directory."""
        with self._lock:
            if self._status.is_running:
                return
            watch_dir = self.workbook_path.parent
            watch_dir.mkdir(parents=True, exist_ok=True)
            self._status.mode = mode
            self._status.is_running = True
            self._status.is_paused = False
            if self.workbook_path.exists():
                self._last_mtime = self.workbook_path.stat().st_mtime

            handler = _WorkbookEventHandler(
                target_path=self.workbook_path,
                on_change=self._handle_fs_change,
                debounce_seconds=self.debounce_seconds,
            )
            observer = Observer()
            observer.schedule(handler, str(watch_dir), recursive=False)
            observer.daemon = True
            observer.start()
            self._observer = observer
            self._record_event(f"Started Watchdog monitor ({mode} mode) on {self.workbook_path}")

        if run_initial_scan:
            tasks = self.scan_once(include_previously_seen=False)
            if tasks and self.on_pending_rows and mode == "automatic":
                with self._lock:
                    for t in tasks:
                        self._in_flight_fingerprints.add(t.fingerprint)
                self.on_pending_rows(tasks)

    def pause(self) -> None:
        with self._lock:
            self._status.is_paused = True
            self._record_event("Monitor paused.")

    def resume(self) -> None:
        with self._lock:
            self._status.is_paused = False
            self._record_event("Monitor resumed.")

    def stop(self) -> None:
        with self._lock:
            observer = self._observer
            self._observer = None
            self._status.is_running = False
            self._status.is_paused = False
            self._record_event("Monitor stopped.")
        if observer is not None:
            observer.stop()
            observer.join(timeout=5.0)

    def get_status(self) -> MonitorStatus:
        with self._lock:
            return MonitorStatus(
                is_running=self._status.is_running,
                is_paused=self._status.is_paused,
                mode=self._status.mode,
                workbook_path=self._status.workbook_path,
                last_scan_at=self._status.last_scan_at,
                last_event_at=self._status.last_event_at,
                pending_detected=self._status.pending_detected,
                processed_fingerprints_count=len(self._seen_fingerprints),
                recent_events=list(self._status.recent_events),
            )
