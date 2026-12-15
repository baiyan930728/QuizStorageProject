"""Shared adaptive capacity and local per-call timing. No prompt or CLI log is stored."""
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone

PAUSED = 'Codex 额度耗尽，队列暂停，等待手动继续'


class QuotaExhausted(RuntimeError):
    pass


class Throttled(RuntimeError):
    pass


def quota_error(log):
    return bool(re.search(r'insufficient_quota|usage_limit_reached|quota exceeded|usage limit (?:reached|exceeded)|hit your usage limit|out of credits', log, re.I))


def budget(drafts, default):
    if 'QUIZ_CODEX_QUESTION_TIMEOUT_SECONDS' in os.environ or len(drafts) != 1:
        return default
    d = drafts[0]
    stem = re.sub('<[^>]*>', '', d.get('stemHtml', ''))
    if (d.get('figureHtml') or d.get('figureCropImage') or d.get('continuationPageImage')
            or re.search('如图|阴影|三角形|四边形|辅助线|平行线|圆周', stem)):
        return 240
    if len(re.findall('[一-龥]', stem)) >= 15 or d.get('answerCropImage'):
        return 210
    return default


_current = threading.local()


def mark(phase):
    record = getattr(_current, 'record', None)
    if record is not None:
        record.append((phase, time.perf_counter()))


def check_pause():
    gate = getattr(_current, 'gate', None)
    if gate and gate.stop.is_set():
        raise InterruptedError("服务正在停止")
    if gate and gate.paused.is_set():
        raise QuotaExhausted(PAUSED)


class ModelGate:
    def __init__(self, stop):
        self.stop = stop
        self.paused = threading.Event()
        self.cv = threading.Condition()
        self.active = self.good = 0
        self.limit = 2
        self.reason = '初始并发'
        self.latest = None
        self.running = {}
        self.ceiling = 2 if os.getenv('QUIZ_CODEX_MAX_PARALLEL') == '2' else 3

    def snapshot(self):
        with self.cv:
            now = time.perf_counter()
            running = [dict(stage=stage, number=n, phase=marks[-1][0],
                            seconds=int(now-marks[0][1]))
                       for stage,n,marks in self.running.values()]
            return dict(active=self.active, limit=self.limit, reason=self.reason, running=running,
                        paused=self.paused.is_set(), latest=self.latest)

    def adjust(self, error, elapsed, stage):
        if isinstance(error, QuotaExhausted):
            self.paused.set()
            self.good = 0
            self.limit = 2
            self.reason = PAUSED
        elif self.paused.is_set():
            return
        elif error or elapsed >= (210 if stage == 'page' else 175):
            self.good = 0
            self.limit = max(1, self.limit - 1) if error else min(self.limit, 2)
            self.reason = '调用异常或限流' if error else '响应变慢'
        elif elapsed < 165:
            self.good += 1
            if self.good >= 3 and self.limit < self.ceiling:
                self.limit += 1
                self.reason = '连续稳定'
                self.good = 0
        else:
            self.good = 0

    @contextmanager
    def call(self, stage, folder, number):
        queued = time.perf_counter()
        with self.cv:
            while self.active >= self.limit and not self.paused.is_set() and not self.stop.is_set():
                self.cv.wait(.5)
            if self.paused.is_set():
                raise QuotaExhausted(PAUSED)
            if self.stop.is_set():
                raise InterruptedError('服务正在停止')
            self.active += 1
            capacity = self.limit
            start = time.perf_counter()
            _current.record = [('prepare', start)]
            self.running[threading.get_ident()] = (stage,number,_current.record)
        _current.gate = self
        error = None
        try:
            yield
        except BaseException as exc:
            error = exc
            raise
        finally:
            mark('end')
            points = _current.record
            _current.record = _current.gate = None
            elapsed = points[-1][1] - start
            phases = {}
            for (phase, a), (_, b) in zip(points, points[1:]):
                phases[phase] = round(phases.get(phase, 0) + b - a, 4)
            record = dict(endedAt=datetime.now(timezone.utc).isoformat(), stage=stage,
                          number=number, wait=round(start-queued, 3), seconds=round(elapsed, 3),
                          phases=phases, capacity=capacity,
                          outcome=type(error).__name__ if error else 'ok')
            with self.cv:
                self.active -= 1
                self.running.pop(threading.get_ident(), None)
                if not ('cache' in phases or 'skipped' in phases) or error:
                    self.adjust(error, elapsed, stage)
                if 'skipped' in phases:
                    record['outcome'] = 'skipped'
                else:
                    self.latest = record
                self.cv.notify_all()
                try:
                    folder.mkdir(exist_ok=True, parents=True)
                    with (folder/'timings.jsonl').open('a', encoding='utf8') as f:
                        print(json.dumps(record, ensure_ascii=False), file=f)
                except OSError:
                    pass
