"""Rate Limiter, Jitter Scheduler, State/Resume và BatchRunner.

* RateLimiter: Fixed / Random Jitter (phân phối chuẩn, cắt trong [min,max]) / khung giờ.
* StateStore : state.json ghi nguyên tử; Ctrl+C rồi chạy lại sẽ tiếp tục từ dòng chưa xong.
* BatchRunner: vòng lặp điền từng dòng, retry + exponential backoff cho lỗi tạm thời.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

from pydantic import BaseModel, field_validator, model_validator

from filler import FillError, FormError, FormFiller, TransientError
from mapper import DataTable, resolve_row
from models import FormSchema


# --------------------------------------------------------------------------- #
# Cấu hình & Rate limiter
# --------------------------------------------------------------------------- #
class ScheduleMode(str, Enum):
    FIXED = "fixed"
    JITTER = "jitter"
    WINDOW = "window"        # jitter + chỉ chạy trong khung giờ


_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_window(text: str) -> tuple[str, str]:
    m = re.fullmatch(r"\s*(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})\s*", text or "")
    if not m or not _HHMM.match(m.group(1)) or not _HHMM.match(m.group(2)):
        raise ValueError(f"Khung giờ không hợp lệ: {text!r} (ví dụ đúng: 08:00-22:00)")
    return m.group(1), m.group(2)


def _to_time(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


class ScheduleConfig(BaseModel):
    mode: ScheduleMode = ScheduleMode.JITTER
    fixed_seconds: float = 60.0
    min_seconds: float = 45.0
    max_seconds: float = 180.0
    window_start: Optional[str] = None
    window_end: Optional[str] = None

    @field_validator("fixed_seconds", "min_seconds", "max_seconds")
    @classmethod
    def _non_negative(cls, v: float) -> float:
        if v < 0:
            raise ValueError("Thời gian nghỉ không được âm")
        return v

    @field_validator("window_start", "window_end")
    @classmethod
    def _hhmm(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not _HHMM.match(v):
            raise ValueError(f"Giờ không hợp lệ: {v!r} (HH:MM)")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> "ScheduleConfig":
        if self.min_seconds > self.max_seconds:
            raise ValueError("delay-min không được lớn hơn delay-max")
        if (self.window_start is None) != (self.window_end is None):
            raise ValueError("Cần cả giờ bắt đầu và giờ kết thúc của khung giờ")
        if self.mode == ScheduleMode.WINDOW and self.window_start is None:
            raise ValueError("Chế độ window yêu cầu --window HH:MM-HH:MM")
        if self.window_start and self.window_start == self.window_end:
            raise ValueError("Khung giờ có giờ bắt đầu trùng giờ kết thúc")
        return self


TickFn = Callable[[float], None]


class RateLimiter:
    def __init__(self, config: ScheduleConfig, rng: Optional[random.Random] = None) -> None:
        self.cfg = config
        self.rng = rng or random.Random()

    def next_delay(self) -> float:
        c = self.cfg
        if c.mode == ScheduleMode.FIXED:
            return c.fixed_seconds
        if c.max_seconds == c.min_seconds:
            return c.min_seconds
        mean = (c.min_seconds + c.max_seconds) / 2
        sigma = (c.max_seconds - c.min_seconds) / 6        # ±3σ phủ trọn khoảng
        return min(c.max_seconds, max(c.min_seconds, self.rng.gauss(mean, sigma)))

    # -- khung giờ ------------------------------------------------------------
    def in_window(self, now: Optional[datetime] = None) -> bool:
        c = self.cfg
        if not c.window_start or not c.window_end:
            return True
        t = (now or datetime.now()).time()
        start, end = _to_time(c.window_start), _to_time(c.window_end)
        return start <= t < end if start < end else (t >= start or t < end)   # qua đêm

    def seconds_until_open(self, now: Optional[datetime] = None) -> float:
        if self.in_window(now):
            return 0.0
        now = now or datetime.now()
        start = _to_time(self.cfg.window_start or "00:00")
        opening = datetime.combine(now.date(), start)
        if opening <= now:
            opening += timedelta(days=1)
        return (opening - now).total_seconds()

    # -- chờ có đếm ngược --------------------------------------------------------
    @staticmethod
    async def sleep(seconds: float, on_tick: Optional[TickFn] = None) -> None:
        end = time.monotonic() + seconds
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            if on_tick:
                on_tick(remaining)
            await asyncio.sleep(min(0.25, remaining))
        if on_tick:
            on_tick(0.0)

    async def wait_for_window(self, on_tick: Optional[TickFn] = None) -> float:
        """Nếu đang ngoài khung giờ thì chờ đến khi mở. Trả về số giây đã chờ."""
        waited = 0.0
        while not self.in_window():
            wait = self.seconds_until_open() + self.rng.uniform(1, 30)   # lệch vài giây cho tự nhiên
            waited += wait
            await self.sleep(wait, on_tick)
        return waited


async def retry_with_backoff(
    op: Callable[[int], "asyncio.Future | object"],
    retries: int,
    base: float = 5.0,
    cap: float = 120.0,
    on_retry: Optional[Callable[[int, float, Exception], None]] = None,
    on_tick: Optional[TickFn] = None,
    rng: Optional[random.Random] = None,
):
    """Gọi `await op(attempt)`; lỗi TransientError (chưa submit) → chờ 5s, 10s, 20s… rồi thử lại."""
    rng = rng or random.Random()
    attempt = 0
    while True:
        attempt += 1
        try:
            return await op(attempt)       # type: ignore[misc]
        except TransientError as exc:
            if exc.submitted or attempt > retries:
                raise
            delay = min(cap, base * 2 ** (attempt - 1)) * rng.uniform(0.8, 1.2)
            if on_retry:
                on_retry(attempt, delay, exc)
            await RateLimiter.sleep(delay, on_tick)


# --------------------------------------------------------------------------- #
# State & Resume
# --------------------------------------------------------------------------- #
class Status(str, Enum):
    PENDING = "PENDING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class RowState(BaseModel):
    status: Status = Status.PENDING
    attempts: int = 0
    error: str = ""
    screenshot: str = ""
    timestamp: str = ""
    duration: float = 0.0
    row_hash: str = ""


def row_hash(row: dict[str, str]) -> str:
    return hashlib.sha1(json.dumps(row, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


class StateStore:
    """state.json: {"meta": {...}, "rows": {"1": {...}}} — chỉ số dòng bắt đầu từ 1."""

    def __init__(self, path: str | Path, schema_url: str, data_source: str) -> None:
        self.path = Path(path)
        self.meta = {"url": schema_url, "data": data_source}
        self.rows: dict[str, RowState] = {}

    @classmethod
    def load(cls, path: str | Path, schema_url: str, data_source: str) -> "StateStore":
        store = cls(path, schema_url, data_source)
        if store.path.exists():
            try:
                raw = json.loads(store.path.read_text(encoding="utf-8"))
                old_meta = raw.get("meta", {})
                if old_meta.get("url") not in (None, schema_url):
                    raise ValueError(
                        f"{store.path} thuộc form khác ({old_meta.get('url')}). Đổi --state hoặc dùng --reset.")
                store.rows = {k: RowState.model_validate(v) for k, v in raw.get("rows", {}).items()}
            except (json.JSONDecodeError, OSError) as exc:
                raise ValueError(f"Không đọc được state file {store.path}: {exc}") from exc
        return store

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"meta": self.meta, "rows": {k: v.model_dump(mode="json") for k, v in self.rows.items()}}
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)           # ghi nguyên tử: Ctrl+C giữa chừng không làm hỏng file

    def reset(self) -> None:
        self.rows = {}
        self.save()

    def status_of(self, idx: int, row: dict[str, str]) -> Status:
        st = self.rows.get(str(idx))
        if st is None:
            return Status.PENDING
        if st.row_hash and st.row_hash != row_hash(row):
            return Status.PENDING            # dữ liệu dòng này đã bị sửa → coi như mới
        return st.status

    def pending_indices(self, table: DataTable, retry_failed: bool = False, start_row: int = 1) -> list[int]:
        out = []
        for i, row in enumerate(table.rows, start=1):
            if i < start_row:
                continue
            s = self.status_of(i, row)
            if s == Status.PENDING or (retry_failed and s == Status.FAILED):
                out.append(i)
        return out

    def counts(self, table: DataTable) -> dict[str, int]:
        c = {s.value: 0 for s in Status}
        for i, row in enumerate(table.rows, start=1):
            c[self.status_of(i, row).value] += 1
        return c

    def mark(self, idx: int, row: dict[str, str], status: Status, attempts: int,
             error: str = "", screenshot: str = "", duration: float = 0.0) -> None:
        self.rows[str(idx)] = RowState(
            status=status, attempts=attempts, error=error, screenshot=screenshot,
            timestamp=datetime.now().isoformat(timespec="seconds"), duration=round(duration, 1),
            row_hash=row_hash(row),
        )
        self.save()


# --------------------------------------------------------------------------- #
# BatchRunner
# --------------------------------------------------------------------------- #
@dataclass
class RunStats:
    total: int = 0                       # số dòng sẽ chạy trong lần này
    done: int = 0
    success: int = 0
    failed: int = 0
    current_row: int = 0
    next_row: int = 0
    phase: str = "Khởi động"
    countdown: float = 0.0
    started: float = field(default_factory=time.monotonic)
    log: deque = field(default_factory=lambda: deque(maxlen=12))
    stopped: bool = False

    def add_log(self, msg: str, style: str = "") -> None:
        self.log.append((datetime.now().strftime("%H:%M:%S"), msg, style))

    @property
    def success_rate(self) -> float:
        return (self.success / self.done * 100) if self.done else 0.0


class BatchRunner:
    def __init__(
        self,
        schema: FormSchema,
        table: DataTable,
        filler: FormFiller,
        limiter: RateLimiter,
        store: StateStore,
        dry_run: bool = False,
        retries: int = 3,
        retry_failed: bool = False,
        start_row: int = 1,
        limit: Optional[int] = None,
    ) -> None:
        self.schema, self.table, self.filler = schema, table, filler
        self.limiter, self.store = limiter, store
        self.dry_run, self.retries = dry_run, retries
        self.retry_failed, self.start_row, self.limit = retry_failed, start_row, limit
        self.stats = RunStats()

    def _tick(self, remaining: float) -> None:
        self.stats.countdown = remaining

    async def run(self) -> RunStats:
        s = self.stats
        todo = self.store.pending_indices(self.table, self.retry_failed, self.start_row)
        if self.limit is not None:
            todo = todo[: self.limit]
        s.total = len(todo)
        s.started = time.monotonic()
        if not todo:
            s.phase = "Không còn dòng nào cần chạy"
            return s

        try:
            for n, idx in enumerate(todo):
                s.next_row = todo[n + 1] if n + 1 < len(todo) else 0
                if not self.limiter.in_window():
                    s.phase = f"Ngoài khung giờ {self.limiter.cfg.window_start}-{self.limiter.cfg.window_end}, đang chờ"
                    s.add_log(s.phase, "yellow")
                    await self.limiter.wait_for_window(self._tick)

                await self._process(idx)

                if n + 1 < len(todo):
                    delay = self.limiter.next_delay()
                    if self.dry_run:
                        delay = min(delay, 3.0)          # dry-run không cần giãn cách dài
                    s.phase = f"Nghỉ {delay:.0f}s trước dòng {todo[n + 1]}"
                    await self.limiter.sleep(delay, self._tick)
            s.phase = "Hoàn tất"
        except asyncio.CancelledError:
            s.stopped = True
            s.phase = "Đã dừng — chạy lại cùng lệnh để tiếp tục"
            raise
        finally:
            if not self.dry_run:
                self.store.save()
        return s

    async def _process(self, idx: int) -> None:
        s = self.stats
        row = self.table.rows[idx - 1]
        s.current_row = idx
        s.phase = f"Đang điền dòng {idx}"
        s.countdown = 0.0
        values = resolve_row(self.schema, row)
        attempts = 0
        t0 = time.monotonic()

        async def op(attempt: int):
            nonlocal attempts
            attempts = attempt
            s.phase = f"Đang điền dòng {idx}" + (f" (lần {attempt})" if attempt > 1 else "")
            return await self.filler.fill_row(self.schema, row, row_label=f"row{idx}")

        def on_retry(attempt: int, delay: float, exc: Exception) -> None:
            s.phase = f"Dòng {idx} lỗi tạm thời, thử lại sau {delay:.0f}s"
            s.add_log(f"Dòng {idx} lần {attempt}: {exc} → backoff {delay:.0f}s", "yellow")

        try:
            result = await retry_with_backoff(op, self.retries, on_retry=on_retry, on_tick=self._tick)
        except asyncio.CancelledError:
            raise
        except FormError as exc:
            self._finish(idx, row, Status.FAILED, attempts, str(exc), exc.screenshot or "", time.monotonic() - t0)
            return
        except Exception as exc:  # noqa: BLE001 - lỗi bất ngờ không được làm sập cả lô
            self._finish(idx, row, Status.FAILED, attempts, f"{type(exc).__name__}: {exc}", "", time.monotonic() - t0)
            return

        _ = values
        if result.status == "dry_run":
            s.done += 1
            s.success += 1
            s.add_log(f"Dòng {idx}: dry-run OK ({result.filled} trường) → {result.screenshot}", "cyan")
        else:
            self._finish(idx, row, Status.SUCCESS, attempts, "", "", time.monotonic() - t0)

    def _finish(self, idx: int, row: dict[str, str], status: Status, attempts: int,
                error: str, shot: str, duration: float) -> None:
        s = self.stats
        s.done += 1
        if status == Status.SUCCESS:
            s.success += 1
            s.add_log(f"Dòng {idx}: thành công ({duration:.0f}s)", "green")
        else:
            s.failed += 1
            s.add_log(f"Dòng {idx}: THẤT BẠI — {error}" + (f" [{shot}]" if shot else ""), "red")
        if not self.dry_run:
            self.store.mark(idx, row, status, attempts, error, shot, duration)
