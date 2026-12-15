"""Bounded scheduling for independent model calls; callers own DB writes."""
from __future__ import annotations

import os
import subprocess
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait


def worker_count(stage: str) -> int:
    try:
        value = int(os.environ.get(f"QUIZ_CODEX_{stage}_WORKERS", "3"))
        return value if 1 <= value <= 3 else 2
    except ValueError:
        return 2


def completed_tasks(items, worker, workers: int, stop_event=None, pause=None):
    """Yield (item, result, error), keeping at most `workers` tasks in flight."""
    iterator = iter(items)
    pending = {}
    stopped = lambda: (stop_event is not None and stop_event.is_set()) or (pause is not None and pause.is_set())
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="quiz-call") as pool:
        def submit_next():
            if stopped():
                return
            try:
                item = next(iterator)
            except StopIteration:
                return
            pending[pool.submit(worker, item)] = item

        for _ in range(workers):
            submit_next()
        try:
            while pending:
                finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in finished:
                    item = pending.pop(future)
                    try:
                        result, error = future.result(), None
                    except Exception as exc:
                        result, error = None, exc
                    yield item, result, error
                    submit_next()
        finally:
            for future in pending:
                future.cancel()


def terminate_process(process):
    """Kill the whole CLI tree on Windows so inherited output pipes close too."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           capture_output=True, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
