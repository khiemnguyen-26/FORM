"""AutoForm Web Dashboard — Backend FastAPI vận hành trực quan cho AutoFormCLI.

Chạy độc lập, không thay đổi hành vi của CLI (`main.py` / `chay.bat`).
Khởi động:
    python web_app.py
hoặc bấm đúp `mo_dashboard.bat`.
"""
from __future__ import annotations

import asyncio
import csv
import json
import os
import re
import sys
import time
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
os.chdir(BASE_DIR)

import openpyxl
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from filler import FillError, FormFiller
from mapper import (
    DEFAULT_THRESHOLD,
    DataLoadError,
    auto_map,
    load_data,
    resolve_value,
    validate_mapping,
)
from models import FormSchema, MappingEntry
from scanner import FormScanner, ScannerError
from scheduler import (
    BatchRunner,
    RateLimiter,
    ScheduleConfig,
    ScheduleMode,
    StateStore,
    Status,
    parse_window,
)

DATA_DIR = BASE_DIR / "data"
SCHEMAS_DIR = BASE_DIR / "schemas"
STATE_DIR = BASE_DIR / "state"
SCREENSHOTS_DIR = BASE_DIR / "screenshots"
WEB_DIR = BASE_DIR / "web"

for _d in (DATA_DIR, SCHEMAS_DIR, STATE_DIR, SCREENSHOTS_DIR, WEB_DIR):
    _d.mkdir(parents=True, exist_ok=True)

ALLOWED_DATA_EXTS = {".csv", ".tsv", ".txt", ".xlsx", ".xlsm", ".xls", ".json"}

app = FastAPI(title="AutoForm Dashboard", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------------- #
# Helpers an toàn đường dẫn & dữ liệu
# --------------------------------------------------------------------------- #
def _safe_resolve(base: Path, name: str, must_exist: bool = True) -> Path:
    if not name or not name.strip():
        raise HTTPException(status_code=400, detail="Thiếu tên tệp.")
    clean = name.strip().replace("\\", "/")
    # Nếu người dùng truyền kiểu "schemas/schema.json" hoặc "data/data.csv", lấy phần tương đối
    prefix = f"{base.name}/"
    if clean.lower().startswith(prefix.lower()):
        clean = clean[len(prefix):]
    target = (base / clean).resolve()
    base_resolved = base.resolve()
    if not target.is_relative_to(base_resolved) or target == base_resolved:
        raise HTTPException(status_code=400, detail=f"Đường dẫn không hợp lệ: {name}")
    if must_exist and not target.exists():
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tệp: {base.name}/{clean}")
    return target


def _safe_filename(raw: str, default_ext: str = "") -> str:
    stem = Path(raw.strip()).stem
    ext = Path(raw.strip()).suffix or default_ext
    stem = re.sub(r"[^\w\-. ]+", "_", stem, flags=re.UNICODE).strip(" ._")
    if not stem:
        stem = f"form_{datetime.now():%Y%m%d_%H%M%S}"
    if default_ext and ext.lower() != default_ext.lower():
        ext = default_ext
    return f"{stem}{ext}"


def _state_path_for_schema(schema_path: Path) -> Path:
    return STATE_DIR / f"{schema_path.stem}.json"


def _excel_sheets(path: Path) -> list[str]:
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        return []
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            return list(wb.sheetnames)
        finally:
            wb.close()
    except Exception:
        return []


def _estimate_seconds(num_rows: int, cfg: ScheduleConfig, dry_run: bool) -> float:
    if num_rows <= 0:
        return 0.0
    avg_fill = 25.0
    if cfg.mode == ScheduleMode.FIXED:
        avg_delay = cfg.fixed_seconds
    else:
        avg_delay = (cfg.min_seconds + cfg.max_seconds) / 2.0
    if dry_run:
        avg_delay = min(avg_delay, 3.0)
    return num_rows * avg_fill + max(0, num_rows - 1) * avg_delay


def _list_screenshots(since_ts: Optional[float] = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for p in SCREENSHOTS_DIR.glob("*.png"):
        try:
            st = p.stat()
        except OSError:
            continue
        if since_ts is not None and st.st_mtime < since_ts:
            continue
        items.append({
            "name": p.name,
            "url": f"/api/screenshots/{p.name}",
            "size": st.st_size,
            "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "mtime": st.st_mtime,
        })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


# --------------------------------------------------------------------------- #
# Quản lý tác vụ chạy nền (JobManager)
# --------------------------------------------------------------------------- #
class JobManager:
    def __init__(self) -> None:
        self.task: Optional[asyncio.Task] = None
        self.runner: Optional[BatchRunner] = None
        self.running: bool = False
        self.status: Literal["idle", "running", "completed", "stopped", "error"] = "idle"
        self.schema_file: str = ""
        self.data_file: str = ""
        self.state_file: str = ""
        self.form_title: str = ""
        self.form_url: str = ""
        self.dry_run: bool = False
        self.cfg_text: str = ""
        self.preexisting: dict[str, int] = {"SUCCESS": 0, "FAILED": 0, "PENDING": 0}
        self.started_wall: float = 0.0
        self.finished_at: str = ""
        self.error_message: str = ""
        self.summary: str = ""
        self.last_snapshot_stats: dict[str, Any] = {}
        self.last_request: Optional[Any] = None
        self.saved_logs: list[tuple[str, str, str]] = []
        self.prev_session_done: int = 0
        self.prev_session_total: int = 0

    def reset_memory(self) -> None:
        if self.running:
            return
        self.runner = None
        self.status = "idle"
        self.schema_file = ""
        self.data_file = ""
        self.state_file = ""
        self.form_title = ""
        self.form_url = ""
        self.dry_run = False
        self.cfg_text = ""
        self.preexisting = {"SUCCESS": 0, "FAILED": 0, "PENDING": 0}
        self.started_wall = 0.0
        self.finished_at = ""
        self.error_message = ""
        self.summary = ""
        self.last_snapshot_stats = {}
        self.last_request = None
        self.saved_logs = []
        self.prev_session_done = 0
        self.prev_session_total = 0

    def snapshot(self) -> dict[str, Any]:
        stats_data: dict[str, Any]
        if self.runner is not None:
            s = self.runner.stats
            elapsed = max(0.0, time.monotonic() - s.started) if self.running else self.last_snapshot_stats.get("elapsed", 0.0)
            if self.running and s.done > 0:
                eta = (elapsed / s.done) * max(0, s.total - s.done)
            else:
                eta = 0.0
            stats_data = {
                "total": s.total,
                "done": s.done,
                "success": s.success,
                "failed": s.failed,
                "success_rate": round(s.success_rate, 1),
                "current_row": s.current_row,
                "next_row": s.next_row,
                "phase": s.phase,
                "countdown": round(max(0.0, s.countdown), 1),
                "elapsed": round(elapsed, 1),
                "eta": round(eta, 1),
                "stopped": s.stopped,
                "logs": [
                    {"time": ts, "message": msg, "style": style}
                    for ts, msg, style in list(s.log)
                ],
            }
            if self.running:
                self.last_snapshot_stats = stats_data
        else:
            stats_data = self.last_snapshot_stats or {
                "total": 0,
                "done": 0,
                "success": 0,
                "failed": 0,
                "success_rate": 0.0,
                "current_row": 0,
                "next_row": 0,
                "phase": "Sẵn sàng",
                "countdown": 0.0,
                "elapsed": 0.0,
                "eta": 0.0,
                "stopped": False,
                "logs": [],
            }

        recent_shots = _list_screenshots(self.started_wall - 1.0) if self.started_wall else []
        can_resume = bool(
            (not self.running)
            and self.status == "stopped"
            and self.last_request is not None
        )
        return {
            "running": self.running,
            "status": self.status,
            "can_resume": can_resume,
            "schema_file": self.schema_file,
            "data_file": self.data_file,
            "state_file": self.state_file,
            "form_title": self.form_title,
            "form_url": self.form_url,
            "dry_run": self.dry_run,
            "cfg_text": self.cfg_text,
            "preexisting": self.preexisting,
            "finished_at": self.finished_at,
            "error_message": self.error_message,
            "summary": self.summary,
            "stats": stats_data,
            "recent_screenshots": recent_shots[:10],
        }

    async def start(
        self,
        *,
        schema: FormSchema,
        schema_file: str,
        data_file: str,
        table,
        cfg: ScheduleConfig,
        store: StateStore,
        state_file: str,
        headless: bool,
        dry_run: bool,
        retries: int,
        retry_failed: bool,
        start_row: int,
        limit: Optional[int],
        type_delay: tuple[int, int],
        channel: Optional[str],
        cfg_text: str,
        preexisting: dict[str, int],
        source_request: Optional[Any] = None,
        is_resume: bool = False,
    ) -> None:
        if self.running:
            raise HTTPException(status_code=409, detail="Đang có tiến trình chạy. Hãy dừng trước khi chạy mới.")

        # Kiểm tra nhanh cấu hình FormFiller trước khi tạo task
        try:
            filler_cm = FormFiller(
                headless=headless,
                dry_run=dry_run,
                type_delay_ms=type_delay,
                channel=channel or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        prior_logs = list(self.saved_logs) if is_resume else []

        self.running = True
        self.status = "running"
        self.schema_file = schema_file
        self.data_file = data_file
        self.state_file = state_file
        self.form_title = schema.title or schema.url
        self.form_url = schema.url
        self.dry_run = dry_run
        self.cfg_text = cfg_text
        self.preexisting = preexisting
        if not is_resume:
            self.started_wall = time.time()
            self.prev_session_done = 0
            self.prev_session_total = 0
        self.finished_at = ""
        self.error_message = ""
        self.summary = ""
        self.runner = None
        self.last_snapshot_stats = {}
        if source_request is not None:
            self.last_request = source_request

        async def _worker() -> None:
            try:
                async with filler_cm as filler:
                    runner = BatchRunner(
                        schema,
                        table,
                        filler,
                        RateLimiter(cfg),
                        store,
                        dry_run=dry_run,
                        retries=retries,
                        retry_failed=retry_failed,
                        start_row=start_row,
                        limit=limit,
                    )
                    runner.stats.log = deque(prior_logs, maxlen=200)
                    if is_resume:
                        runner.stats.add_log(
                            f"▶ Tiếp tục chạy từ chỗ đã dừng — {schema.title or schema.url}",
                            "cyan" if dry_run else "green",
                        )
                    else:
                        runner.stats.add_log(
                            f"Bắt đầu {'DRY-RUN (không gửi)' if dry_run else 'GỬI THẬT'} — {schema.title or schema.url}",
                            "cyan" if dry_run else "green",
                        )
                    self.runner = runner
                    await runner.run()
                    s = runner.stats
                    self.saved_logs = list(s.log)
                    self.last_snapshot_stats = self.snapshot()["stats"]
                    self.status = "completed"
                    self.summary = f"Hoàn tất: {s.success} thành công, {s.failed} thất bại / {s.total} dòng."
            except asyncio.CancelledError:
                if self.runner is not None:
                    self.runner.stats.stopped = True
                    self.runner.stats.phase = "Đã dừng — bấm 'Tiếp tục chạy' để chạy tiếp"
                    self.runner.stats.add_log("Đã dừng an toàn. Bấm 'Tiếp tục chạy' để chạy tiếp từ dòng chưa xong.", "yellow")
                    self.saved_logs = list(self.runner.stats.log)
                    self.prev_session_done = self.runner.stats.done
                    self.prev_session_total = self.runner.stats.total
                    self.last_snapshot_stats = self.snapshot()["stats"]
                self.status = "stopped"
                self.summary = "Đã dừng an toàn. Bạn có thể bấm 'Tiếp tục chạy' để chạy tiếp ngay."
            except FillError as exc:
                self.error_message = str(exc)
                self.status = "error"
                self.summary = f"Lỗi trình duyệt/điền form: {exc}"
                if self.runner is not None:
                    self.runner.stats.phase = "Lỗi"
                    self.runner.stats.add_log(self.summary, "red")
                    self.saved_logs = list(self.runner.stats.log)
                    self.last_snapshot_stats = self.snapshot()["stats"]
            except Exception as exc:  # noqa: BLE001
                self.error_message = f"{type(exc).__name__}: {exc}"
                self.status = "error"
                self.summary = f"Lỗi không mong muốn: {self.error_message}"
                if self.runner is not None:
                    self.runner.stats.phase = "Lỗi"
                    self.runner.stats.add_log(self.summary, "red")
                    self.saved_logs = list(self.runner.stats.log)
                    self.last_snapshot_stats = self.snapshot()["stats"]
            finally:
                self.running = False
                self.finished_at = datetime.now().isoformat(timespec="seconds")

        self.task = asyncio.create_task(_worker())

    async def stop(self) -> dict[str, Any]:
        if not self.running or self.task is None:
            return {"stopped": False, "message": "Không có tiến trình nào đang chạy."}
        self.task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(self.task), timeout=10.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        return {"stopped": True, "message": "Đã gửi lệnh dừng an toàn."}


jobs = JobManager()


# --------------------------------------------------------------------------- #
# Request Models
# --------------------------------------------------------------------------- #
class ScanRequest(BaseModel):
    url: str
    name: str = ""
    headless: bool = True
    settle_ms: int = 1500
    channel: Optional[str] = None


class MappingEntryPayload(BaseModel):
    column: Optional[str] = None
    constant: Optional[str] = None
    score: float = 0.0
    suggestion: Optional[str] = None
    source: Literal["auto", "llm", "manual", "none"] = "none"


class AutoMapRequest(BaseModel):
    schema_file: str
    data_file: str
    sheet: Optional[str] = None
    threshold: float = DEFAULT_THRESHOLD
    keep_manual: bool = True


class ValidateMapRequest(BaseModel):
    schema_file: str
    data_file: str
    sheet: Optional[str] = None
    mapping: Optional[dict[str, MappingEntryPayload]] = None


class SaveMapRequest(BaseModel):
    schema_file: str
    mapping: dict[str, MappingEntryPayload]


class RunConfigRequest(BaseModel):
    schema_file: str
    data_file: str
    sheet: Optional[str] = None
    mode: ScheduleMode = ScheduleMode.JITTER
    delay: float = 60.0
    delay_min: float = 45.0
    delay_max: float = 180.0
    window: Optional[str] = None
    headless: bool = True
    dry_run: bool = False
    retries: int = 3
    retry_failed: bool = False
    start_row: int = 1
    limit: Optional[int] = None
    reset: bool = False
    type_delay_min: int = 20
    type_delay_max: int = 80
    channel: Optional[str] = None
    force: bool = False


class ResetStateRequest(BaseModel):
    schema_file: str


class DeleteProjectRequest(BaseModel):
    schema_file: str


class UpdateCellRequest(BaseModel):
    file: str
    sheet: Optional[str] = None
    row: int
    column: str
    value: str = ""


class UpdateRowRequest(BaseModel):
    file: str
    sheet: Optional[str] = None
    row: int
    values: dict[str, str]


# --------------------------------------------------------------------------- #
# Helper ghi sửa dữ liệu an toàn (CSV / JSON / XLSX)
# --------------------------------------------------------------------------- #
def _detect_csv_delimiter(path: Path) -> str:
    try:
        raw = path.read_bytes()[:4096]
        text = ""
        for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1258", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        first_line = text.splitlines()[0] if text else ""
        if "\t" in first_line and first_line.count("\t") >= first_line.count(","):
            return "\t"
        if ";" in first_line and first_line.count(";") > first_line.count(","):
            return ";"
    except Exception:
        pass
    return ","


def _atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding=encoding)
    os.replace(tmp, path)


def _update_data_file_row(
    path: Path,
    sheet: Optional[str],
    row_num: int,
    updates: dict[str, str],
) -> dict[str, str]:
    """Cập nhật 1 hoặc nhiều cột của dòng thứ `row_num` (1-based) trong CSV/JSON/XLSX."""
    if jobs.running:
        raise HTTPException(status_code=409, detail="Không thể sửa file dữ liệu khi tiến trình đang chạy.")
    if row_num < 1:
        raise HTTPException(status_code=400, detail="Chỉ số dòng phải >= 1.")

    table = load_data(path, sheet or None)
    if row_num > len(table.rows):
        raise HTTPException(status_code=400, detail=f"Dòng {row_num} vượt quá số dòng hiện có ({len(table.rows)}).")

    invalid_cols = [c for c in updates.keys() if c not in table.columns]
    if invalid_cols:
        raise HTTPException(status_code=400, detail=f"Không tìm thấy cột: {', '.join(invalid_cols)}")

    ext = path.suffix.lower()
    if ext in (".csv", ".tsv", ".txt"):
        delim = "\t" if ext == ".tsv" else _detect_csv_delimiter(path)
        for col, val in updates.items():
            table.rows[row_num - 1][col] = val
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=table.columns, delimiter=delim, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(table.rows)
        os.replace(tmp, path)
        return table.rows[row_num - 1]

    if ext == ".json":
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        container = None
        container_key = None
        if isinstance(raw, list):
            records = raw
        elif isinstance(raw, dict):
            for k in ("rows", "data", "records", "items"):
                if isinstance(raw.get(k), list):
                    container = raw
                    container_key = k
                    records = raw[k]
                    break
            else:
                raise HTTPException(status_code=400, detail="Cấu trúc JSON này chưa hỗ trợ sửa trực tiếp.")
        else:
            raise HTTPException(status_code=400, detail="Cấu trúc JSON không hợp lệ.")

        # Khớp dòng không rỗng thứ row_num (giống cách load_data lọc dòng trống)
        non_empty_idx = 0
        target_rec = None
        for rec in records:
            if not isinstance(rec, dict):
                continue
            if any(str(v or "").strip() for v in rec.values()):
                non_empty_idx += 1
                if non_empty_idx == row_num:
                    target_rec = rec
                    break
        if target_rec is None:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy dòng {row_num} trong JSON.")
        for col, val in updates.items():
            target_rec[col] = val
        payload = container if container is not None else records
        _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        for col, val in updates.items():
            table.rows[row_num - 1][col] = val
        return table.rows[row_num - 1]

    if ext in (".xlsx", ".xlsm"):
        wb = openpyxl.load_workbook(path)
        try:
            ws = wb[sheet] if (sheet and sheet in wb.sheetnames) else wb.active
            # Map tên cột -> chỉ số cột Excel (1-based) từ dòng tiêu đề 1
            header_map: dict[str, int] = {}
            for col_idx in range(1, ws.max_column + 1):
                hv = ws.cell(row=1, column=col_idx).value
                if hv is not None and str(hv).strip():
                    header_map[str(hv).strip()] = col_idx

            # Tìm dòng Excel ứng với dòng không trống thứ row_num
            non_empty_idx = 0
            target_excel_row = None
            for r_idx in range(2, ws.max_row + 1):
                vals = [ws.cell(row=r_idx, column=c).value for c in range(1, ws.max_column + 1)]
                if any(v is not None and str(v).strip() != "" for v in vals):
                    non_empty_idx += 1
                    if non_empty_idx == row_num:
                        target_excel_row = r_idx
                        break
            if target_excel_row is None:
                raise HTTPException(status_code=404, detail=f"Không tìm thấy dòng {row_num} trong sheet Excel.")

            for col, val in updates.items():
                col_idx = header_map.get(col)
                if col_idx is None:
                    raise HTTPException(status_code=400, detail=f"Không tìm thấy tiêu đề cột '{col}' trong Excel.")
                ws.cell(row=target_excel_row, column=col_idx).value = val

            tmp = path.with_name(path.stem + ".tmp" + path.suffix)
            wb.save(tmp)
        finally:
            wb.close()
        os.replace(tmp, path)
        for col, val in updates.items():
            table.rows[row_num - 1][col] = val
        return table.rows[row_num - 1]

    raise HTTPException(status_code=400, detail=f"Định dạng {ext} chưa hỗ trợ sửa trực tiếp (hỗ trợ .csv, .xlsx, .json).")


# --------------------------------------------------------------------------- #
# API: Workspace / Files
# --------------------------------------------------------------------------- #
@app.get("/api/overview")
def api_overview() -> dict[str, Any]:
    schemas: list[dict[str, Any]] = []
    for p in sorted(SCHEMAS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        info: dict[str, Any] = {
            "name": p.name,
            "size": p.stat().st_size,
            "modified": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
            "title": "",
            "url": "",
            "platform": "",
            "fields_count": 0,
            "mapped_count": 0,
            "state_summary": {"SUCCESS": 0, "FAILED": 0, "PENDING": 0},
            "valid": True,
        }
        try:
            sc = FormSchema.load(p)
            info["title"] = sc.title or p.stem
            info["url"] = sc.url
            info["platform"] = sc.platform
            info["page_count_hint"] = sc.page_count_hint
            info["fields_count"] = len(sc.fields)
            info["mapped_count"] = sum(
                1 for e in sc.mapping.values() if e.column is not None or e.constant is not None
            )
            st_path = _state_path_for_schema(p)
            if st_path.exists():
                raw_st = json.loads(st_path.read_text(encoding="utf-8"))
                counts = {"SUCCESS": 0, "FAILED": 0, "PENDING": 0}
                for r in raw_st.get("rows", {}).values():
                    k = r.get("status", "PENDING")
                    counts[k] = counts.get(k, 0) + 1
                info["state_summary"] = counts
        except Exception as exc:  # noqa: BLE001
            info["valid"] = False
            info["error"] = str(exc)
        schemas.append(info)

    data_files: list[dict[str, Any]] = []
    data_names: set[str] = set()
    for p in sorted(DATA_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not p.is_file() or p.suffix.lower() not in ALLOWED_DATA_EXTS:
            continue
        data_names.add(p.name)
        data_files.append({
            "name": p.name,
            "ext": p.suffix.lower(),
            "size": p.stat().st_size,
            "modified": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
            "sheets": _excel_sheets(p),
        })

    # Tổng hợp danh sách "Các dự án" (mỗi schema + trạng thái chạy + dữ liệu liên kết)
    job_snap = jobs.snapshot()
    projects: list[dict[str, Any]] = []
    for sc_info in schemas:
        if not sc_info.get("valid"):
            continue
        sc_path = SCHEMAS_DIR / sc_info["name"]
        st_path = _state_path_for_schema(sc_path)
        linked_data = ""
        last_activity = sc_info["modified"]
        counts = dict(sc_info["state_summary"])
        total_rows = counts["SUCCESS"] + counts["FAILED"] + counts["PENDING"]

        if st_path.exists():
            try:
                raw_st = json.loads(st_path.read_text(encoding="utf-8"))
                meta_data = Path(str(raw_st.get("meta", {}).get("data", ""))).name
                if meta_data and meta_data in data_names:
                    linked_data = meta_data
                ts_list = [r.get("timestamp", "") for r in raw_st.get("rows", {}).values() if r.get("timestamp")]
                if ts_list:
                    last_activity = max(ts_list)
            except Exception:
                pass

        # Nếu đang chạy live với schema này, ưu tiên data_file đang chạy
        is_running = bool(jobs.running and jobs.schema_file == sc_info["name"])
        if is_running and jobs.data_file in data_names:
            linked_data = jobs.data_file

        # Fallback: tìm file data cùng stem nếu chưa có trong state
        if not linked_data:
            for d in data_files:
                if Path(d["name"]).stem.lower() == sc_path.stem.lower():
                    linked_data = d["name"]
                    break
        if not linked_data and len(data_files) == 1:
            linked_data = data_files[0]["name"]

        # Tính tổng dòng chính xác từ file data nếu tìm được
        if linked_data:
            try:
                tbl = load_data(DATA_DIR / linked_data)
                store = StateStore.load(st_path, sc_info["url"], linked_data)
                counts = store.counts(tbl)
                total_rows = len(tbl.rows)
            except Exception:
                pass

        if is_running:
            proj_status = "running"
        elif counts["FAILED"] > 0:
            proj_status = "has_failed"
        elif counts["SUCCESS"] > 0 and counts["PENDING"] > 0:
            proj_status = "in_progress"
        elif total_rows > 0 and counts["SUCCESS"] >= total_rows:
            proj_status = "completed"
        elif counts["SUCCESS"] > 0:
            proj_status = "completed"
        else:
            proj_status = "idle"

        projects.append({
            "schema_file": sc_info["name"],
            "title": sc_info["title"],
            "url": sc_info["url"],
            "platform": sc_info["platform"],
            "data_file": linked_data,
            "state_file": st_path.name,
            "has_state": st_path.exists(),
            "fields_count": sc_info["fields_count"],
            "mapped_count": sc_info["mapped_count"],
            "is_running": is_running,
            "is_dry_run": bool(is_running and jobs.dry_run),
            "status": proj_status,
            "counts": counts,
            "total_rows": total_rows,
            "last_activity": last_activity,
            "live_stats": job_snap["stats"] if is_running else None,
        })

    # Sắp xếp: đang chạy -> đang dở -> có lỗi -> hoàn tất -> chưa chạy; cùng nhóm ưu tiên mới nhất
    order = {"running": 0, "in_progress": 1, "has_failed": 2, "completed": 3, "idle": 4}
    projects.sort(key=lambda x: x["last_activity"], reverse=True)
    projects.sort(key=lambda x: order.get(x["status"], 9))

    return {
        "schemas": schemas,
        "data_files": data_files,
        "projects": projects,
        "screenshots_count": len(list(SCREENSHOTS_DIR.glob("*.png"))),
        "job": job_snap,
    }


@app.post("/api/data/upload")
async def api_upload_data(
    file: UploadFile = File(...),
    overwrite: bool = Form(False),
) -> dict[str, Any]:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Không có tên tệp tải lên.")
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_DATA_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Định dạng {ext} không được hỗ trợ. Dùng: .csv, .xlsx, .json",
        )
    safe_name = _safe_filename(file.filename, default_ext=ext)
    dest = DATA_DIR / safe_name
    if dest.exists() and not overwrite:
        stem = dest.stem
        idx = 2
        while (DATA_DIR / f"{stem}_{idx}{ext}").exists():
            idx += 1
        dest = DATA_DIR / f"{stem}_{idx}{ext}"

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Tệp tải lên rỗng.")
    dest.write_bytes(content)

    # Kiểm tra đọc thử
    try:
        table = load_data(dest)
    except DataLoadError as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Tệp dữ liệu không hợp lệ: {exc}")

    return {
        "name": dest.name,
        "rows_count": len(table.rows),
        "columns": table.columns,
        "sheets": _excel_sheets(dest),
    }


@app.get("/api/data/preview")
def api_data_preview(
    file: str = Query(...),
    sheet: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
) -> dict[str, Any]:
    path = _safe_resolve(DATA_DIR, file, must_exist=True)
    try:
        table = load_data(path, sheet or None)
    except DataLoadError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "file": path.name,
        "sheets": _excel_sheets(path),
        "active_sheet": sheet or "",
        "columns": table.columns,
        "total_rows": len(table.rows),
        "rows": table.rows[:limit],
    }


@app.get("/api/data/row")
def api_data_get_row(
    file: str = Query(...),
    row: int = Query(..., ge=1),
    sheet: Optional[str] = Query(None),
) -> dict[str, Any]:
    path = _safe_resolve(DATA_DIR, file, must_exist=True)
    try:
        table = load_data(path, sheet or None)
    except DataLoadError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if row > len(table.rows):
        raise HTTPException(status_code=404, detail=f"Không có dòng {row} (tệp có {len(table.rows)} dòng).")
    return {
        "file": path.name,
        "row": row,
        "columns": table.columns,
        "values": table.rows[row - 1],
    }


@app.post("/api/data/update-cell")
def api_data_update_cell(req: UpdateCellRequest) -> dict[str, Any]:
    path = _safe_resolve(DATA_DIR, req.file, must_exist=True)
    updated_row = _update_data_file_row(path, req.sheet, req.row, {req.column: req.value})
    return {
        "updated": True,
        "file": path.name,
        "row": req.row,
        "column": req.column,
        "value": req.value,
        "row_values": updated_row,
    }


@app.post("/api/data/update-row")
def api_data_update_row(req: UpdateRowRequest) -> dict[str, Any]:
    path = _safe_resolve(DATA_DIR, req.file, must_exist=True)
    if not req.values:
        raise HTTPException(status_code=400, detail="Không có giá trị nào để cập nhật.")
    updated_row = _update_data_file_row(path, req.sheet, req.row, req.values)
    return {
        "updated": True,
        "file": path.name,
        "row": req.row,
        "row_values": updated_row,
    }


# --------------------------------------------------------------------------- #
# API: Bước 1 — Scan Form
# --------------------------------------------------------------------------- #
@app.post("/api/scan")
async def api_scan(req: ScanRequest) -> dict[str, Any]:
    if jobs.running:
        raise HTTPException(status_code=409, detail="Đang chạy điền form, vui lòng đợi hoặc dừng trước khi quét.")
    url = req.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="Vui lòng nhập URL biểu mẫu.")
    url = url.replace("/edit", "/viewform")

    out_name = _safe_filename(req.name or f"form_{datetime.now():%Y%m%d_%H%M%S}", default_ext=".json")
    out_path = _safe_resolve(SCHEMAS_DIR, out_name, must_exist=False)

    scanner = FormScanner(
        headless=req.headless,
        settle_ms=max(0, min(req.settle_ms, 15000)),
        channel=req.channel or None,
    )
    try:
        schema = await scanner.scan(url, out_path)
    except ScannerError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Lỗi khi quét form: {exc}")

    return {
        "file": out_path.name,
        "schema": schema.model_dump(mode="json"),
    }


@app.get("/api/schema")
def api_get_schema(file: str = Query(...)) -> dict[str, Any]:
    path = _safe_resolve(SCHEMAS_DIR, file, must_exist=True)
    try:
        schema = FormSchema.load(path)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "file": path.name,
        "schema": schema.model_dump(mode="json"),
    }


# --------------------------------------------------------------------------- #
# API: Bước 2 — Mapping & Validation
# --------------------------------------------------------------------------- #
def _build_mapping_response(schema: FormSchema, table) -> dict[str, Any]:
    issues = validate_mapping(schema, table)
    sample_row = table.rows[0] if table.rows else {}
    fields_view = []
    for f in schema.fields:
        entry = schema.mapping.get(f.key, MappingEntry())
        sample_val = resolve_value(entry, sample_row) if (entry.column or entry.constant is not None) else ""
        fields_view.append({
            "key": f.key,
            "label": f.label or f.key,
            "type": f.type.value,
            "required": f.required,
            "description": f.description,
            "options": [o.label for o in f.options],
            "mapping": entry.model_dump(mode="json"),
            "sample_value": sample_val,
        })
    issues_enriched = []
    for i in issues:
        item = i.model_dump(mode="json")
        f_obj = schema.field_by_key(i.field_key)
        entry = schema.mapping.get(i.field_key, MappingEntry())
        item["field_label"] = f_obj.label if f_obj else i.field_key
        item["field_type"] = f_obj.type.value if f_obj else ""
        item["column"] = entry.column
        item["options"] = [o.label for o in f_obj.options] if f_obj else []
        if i.row > 0 and entry.column and 1 <= i.row <= len(table.rows):
            item["current_value"] = table.rows[i.row - 1].get(entry.column, "")
        else:
            item["current_value"] = ""
        issues_enriched.append(item)

    return {
        "columns": table.columns,
        "sample_row": sample_row,
        "total_rows": len(table.rows),
        "fields": fields_view,
        "issues": issues_enriched,
        "error_count": sum(1 for i in issues if i.severity == "error"),
        "warning_count": sum(1 for i in issues if i.severity == "warning"),
    }


@app.post("/api/map/auto")
def api_map_auto(req: AutoMapRequest) -> dict[str, Any]:
    schema_path = _safe_resolve(SCHEMAS_DIR, req.schema_file, must_exist=True)
    data_path = _safe_resolve(DATA_DIR, req.data_file, must_exist=True)
    try:
        schema = FormSchema.load(schema_path)
        table = load_data(data_path, req.sheet or None)
    except (FileNotFoundError, DataLoadError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    previous = {}
    if req.keep_manual:
        previous = {
            k: e
            for k, e in schema.mapping.items()
            if (e.constant is not None or (e.column in table.columns)) and e.source == "manual"
        }
    schema.mapping = auto_map(schema, table, req.threshold)
    for k, e in previous.items():
        if schema.field_by_key(k):
            schema.mapping[k] = e

    return _build_mapping_response(schema, table)


@app.post("/api/map/validate")
def api_map_validate(req: ValidateMapRequest) -> dict[str, Any]:
    schema_path = _safe_resolve(SCHEMAS_DIR, req.schema_file, must_exist=True)
    data_path = _safe_resolve(DATA_DIR, req.data_file, must_exist=True)
    try:
        schema = FormSchema.load(schema_path)
        table = load_data(data_path, req.sheet or None)
    except (FileNotFoundError, DataLoadError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if req.mapping is not None:
        schema.mapping = {
            k: MappingEntry(**v.model_dump())
            for k, v in req.mapping.items()
            if schema.field_by_key(k)
        }
    return _build_mapping_response(schema, table)


@app.post("/api/map/save")
def api_map_save(req: SaveMapRequest) -> dict[str, Any]:
    schema_path = _safe_resolve(SCHEMAS_DIR, req.schema_file, must_exist=True)
    try:
        schema = FormSchema.load(schema_path)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    new_map: dict[str, MappingEntry] = {}
    for f in schema.fields:
        payload = req.mapping.get(f.key)
        if payload is None:
            new_map[f.key] = MappingEntry(source="none")
        else:
            new_map[f.key] = MappingEntry(**payload.model_dump())
    schema.mapping = new_map
    schema.save(schema_path)
    return {"saved": True, "file": schema_path.name, "mapped_count": sum(
        1 for e in schema.mapping.values() if e.column is not None or e.constant is not None
    )}


# --------------------------------------------------------------------------- #
# API: Bước 3 & 4 — Run, Monitor, State & Screenshots
# --------------------------------------------------------------------------- #
def _prepare_run(req: RunConfigRequest):
    schema_path = _safe_resolve(SCHEMAS_DIR, req.schema_file, must_exist=True)
    data_path = _safe_resolve(DATA_DIR, req.data_file, must_exist=True)
    state_path = _state_path_for_schema(schema_path)

    try:
        form = FormSchema.load(schema_path)
        table = load_data(data_path, req.sheet or None)
        cfg_kwargs: dict[str, Any] = dict(
            mode=req.mode,
            fixed_seconds=req.delay,
            min_seconds=req.delay_min,
            max_seconds=req.delay_max,
        )
        if req.window and req.window.strip():
            cfg_kwargs["window_start"], cfg_kwargs["window_end"] = parse_window(req.window.strip())
        cfg = ScheduleConfig(**cfg_kwargs)
    except (FileNotFoundError, DataLoadError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not form.mapping or all(e.column is None and e.constant is None for e in form.mapping.values()):
        raise HTTPException(status_code=400, detail="Schema chưa có ánh xạ. Hãy ghép cột và bấm Lưu trước.")
    if req.start_row < 1:
        raise HTTPException(status_code=400, detail="Dòng bắt đầu phải >= 1.")
    if req.limit is not None and req.limit < 1:
        raise HTTPException(status_code=400, detail="Giới hạn số dòng phải >= 1.")
    if req.type_delay_min < 0 or req.type_delay_min > req.type_delay_max:
        raise HTTPException(status_code=400, detail="Độ trễ gõ phím không hợp lệ (min <= max và >= 0).")

    issues = validate_mapping(form, table)
    errors = [i for i in issues if i.severity == "error"]

    try:
        store = StateStore.load(state_path, form.url, str(data_path.name))
    except ValueError as exc:
        if req.reset and not req.dry_run:
            store = StateStore(state_path, form.url, str(data_path.name))
        else:
            raise HTTPException(status_code=400, detail=str(exc))

    if cfg.mode == ScheduleMode.FIXED:
        cfg_text = f"Cố định {cfg.fixed_seconds:.0f}s"
    else:
        cfg_text = f"Ngẫu nhiên {cfg.min_seconds:.0f}–{cfg.max_seconds:.0f}s (phân phối chuẩn)"
    if cfg.window_start:
        cfg_text += f" · Khung giờ {cfg.window_start}-{cfg.window_end}"
    cfg_text += f" · {'Ẩn trình duyệt' if req.headless else 'Hiện trình duyệt'} · Retry {req.retries}"

    return schema_path, data_path, state_path, form, table, cfg, store, issues, errors, cfg_text


@app.post("/api/run/preview")
def api_run_preview(req: RunConfigRequest) -> dict[str, Any]:
    _, _, state_path, form, table, cfg, store, issues, errors, cfg_text = _prepare_run(req)
    if req.reset and not req.dry_run:
        todo = [i for i in range(req.start_row, len(table.rows) + 1)]
        counts = {"SUCCESS": 0, "FAILED": 0, "PENDING": len(table.rows)}
    else:
        todo = store.pending_indices(table, req.retry_failed, req.start_row)
        counts = store.counts(table)
    if req.limit is not None:
        todo = todo[: req.limit]

    est_s = _estimate_seconds(len(todo), cfg, req.dry_run)
    return {
        "form_title": form.title or form.url,
        "form_url": form.url,
        "state_file": state_path.name,
        "total_data_rows": len(table.rows),
        "todo_count": len(todo),
        "todo_sample": todo[:20],
        "counts": counts,
        "estimated_seconds": round(est_s),
        "cfg_text": cfg_text,
        "error_count": len(errors),
        "warning_count": len(issues) - len(errors),
        "issues": [i.model_dump(mode="json") for i in issues[:30]],
    }


@app.post("/api/run/start")
async def api_run_start(req: RunConfigRequest) -> dict[str, Any]:
    schema_path, data_path, state_path, form, table, cfg, store, _, errors, cfg_text = _prepare_run(req)
    if errors and not req.force:
        raise HTTPException(
            status_code=400,
            detail=f"Có {len(errors)} lỗi dữ liệu bắt buộc. Hãy sửa dữ liệu/ánh xạ hoặc bật tùy chọn 'Bỏ qua lỗi kiểm tra'.",
        )
    if req.reset and not req.dry_run:
        store.reset()

    todo = store.pending_indices(table, req.retry_failed, req.start_row)
    if req.limit is not None:
        todo = todo[: req.limit]
    counts = store.counts(table)
    if not todo:
        raise HTTPException(
            status_code=400,
            detail=f"Không còn dòng nào cần chạy (xong {counts['SUCCESS']}, lỗi {counts['FAILED']}). "
                   "Bật 'Chạy lại dòng lỗi' hoặc 'Reset trạng thái' nếu muốn chạy lại.",
        )

    await jobs.start(
        schema=form,
        schema_file=schema_path.name,
        data_file=data_path.name,
        table=table,
        cfg=cfg,
        store=store,
        state_file=state_path.name,
        headless=req.headless,
        dry_run=req.dry_run,
        retries=req.retries,
        retry_failed=req.retry_failed,
        start_row=req.start_row,
        limit=req.limit,
        type_delay=(req.type_delay_min, req.type_delay_max),
        channel=req.channel,
        cfg_text=cfg_text,
        preexisting=counts,
        source_request=req.model_copy(update={"reset": False}),
        is_resume=False,
    )
    return {"started": True, "job": jobs.snapshot()}


@app.post("/api/run/resume")
async def api_run_resume() -> dict[str, Any]:
    if jobs.running:
        raise HTTPException(status_code=409, detail="Tiến trình đang chạy.")
    if jobs.last_request is None:
        raise HTTPException(status_code=400, detail="Không có phiên chạy trước đó để tiếp tục.")

    req: RunConfigRequest = jobs.last_request.model_copy(update={"reset": False})
    # Nếu phiên trước có đặt limit và đã hoàn thành một phần, chỉ chạy tiếp phần còn lại
    if req.limit is not None and jobs.prev_session_total > 0:
        remaining = jobs.prev_session_total - jobs.prev_session_done
        if remaining <= 0:
            raise HTTPException(status_code=400, detail="Phiên trước đã chạy đủ số dòng giới hạn.")
        req = req.model_copy(update={"limit": remaining})

    schema_path, data_path, state_path, form, table, cfg, store, _, errors, cfg_text = _prepare_run(req)
    if errors and not req.force:
        raise HTTPException(
            status_code=400,
            detail=f"Có {len(errors)} lỗi dữ liệu bắt buộc. Hãy sửa dữ liệu trước khi tiếp tục.",
        )

    todo = store.pending_indices(table, req.retry_failed, req.start_row)
    if req.limit is not None:
        todo = todo[: req.limit]
    counts = store.counts(table)
    if not todo:
        jobs.status = "completed"
        jobs.summary = "Không còn dòng nào cần chạy tiếp."
        raise HTTPException(status_code=400, detail="Không còn dòng nào chưa xong để chạy tiếp.")

    await jobs.start(
        schema=form,
        schema_file=schema_path.name,
        data_file=data_path.name,
        table=table,
        cfg=cfg,
        store=store,
        state_file=state_path.name,
        headless=req.headless,
        dry_run=req.dry_run,
        retries=req.retries,
        retry_failed=req.retry_failed,
        start_row=req.start_row,
        limit=req.limit,
        type_delay=(req.type_delay_min, req.type_delay_max),
        channel=req.channel,
        cfg_text=cfg_text,
        preexisting=counts,
        source_request=req,
        is_resume=True,
    )
    return {"resumed": True, "job": jobs.snapshot()}


@app.post("/api/run/stop")
async def api_run_stop() -> dict[str, Any]:
    return await jobs.stop()


@app.post("/api/project/delete")
def api_delete_project(req: DeleteProjectRequest) -> dict[str, Any]:
    schema_path = _safe_resolve(SCHEMAS_DIR, req.schema_file, must_exist=True)
    if jobs.running and jobs.schema_file == schema_path.name:
        raise HTTPException(
            status_code=409,
            detail="Dự án này đang chạy. Hãy bấm 'Dừng an toàn' trước khi xóa khỏi Dashboard.",
        )

    removed: list[str] = []
    state_path = _state_path_for_schema(schema_path)
    schema_path.unlink(missing_ok=True)
    removed.append(f"schemas/{schema_path.name}")

    if state_path.exists():
        state_path.unlink(missing_ok=True)
        removed.append(f"state/{state_path.name}")

    if jobs.schema_file == schema_path.name and not jobs.running:
        jobs.reset_memory()

    return {
        "deleted": True,
        "schema_file": schema_path.name,
        "removed_files": removed,
    }


@app.get("/api/run/status")
def api_run_status() -> dict[str, Any]:
    return jobs.snapshot()


@app.get("/api/run/stream")
async def api_run_stream():
    async def event_gen():
        last_payload = ""
        ticks = 0
        while True:
            snap = jobs.snapshot()
            payload = json.dumps(snap, ensure_ascii=False)
            if payload != last_payload or ticks % 20 == 0:
                yield f"data: {payload}\n\n"
                last_payload = payload
            ticks += 1
            await asyncio.sleep(0.4 if snap["running"] else 1.5)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/state")
def api_state(
    schema_file: str = Query(...),
    data_file: Optional[str] = Query(None),
    sheet: Optional[str] = Query(None),
) -> dict[str, Any]:
    schema_path = _safe_resolve(SCHEMAS_DIR, schema_file, must_exist=True)
    schema = FormSchema.load(schema_path)
    state_path = _state_path_for_schema(schema_path)

    raw_rows: dict[str, Any] = {}
    state_url = schema.url
    state_data = ""
    if state_path.exists():
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            raw_rows = raw.get("rows", {})
            state_url = raw.get("meta", {}).get("url", schema.url)
            state_data = raw.get("meta", {}).get("data", "")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"Không đọc được state: {exc}")

    rows_view: list[dict[str, Any]] = []
    counts = {"SUCCESS": 0, "FAILED": 0, "PENDING": 0}

    if data_file:
        data_path = _safe_resolve(DATA_DIR, data_file, must_exist=True)
        table = load_data(data_path, sheet or None)
        try:
            store = StateStore.load(state_path, schema.url, data_path.name)
        except ValueError:
            store = StateStore(state_path, schema.url, data_path.name)
        preview_cols = table.columns[:3]
        for idx, row in enumerate(table.rows, start=1):
            st_enum = store.status_of(idx, row)
            counts[st_enum.value] += 1
            rs = store.rows.get(str(idx))
            shot_name = Path(rs.screenshot).name if (rs and rs.screenshot) else ""
            rows_view.append({
                "index": idx,
                "status": st_enum.value,
                "attempts": rs.attempts if rs else 0,
                "error": rs.error if rs else "",
                "screenshot": shot_name,
                "screenshot_url": f"/api/screenshots/{shot_name}" if shot_name and (SCREENSHOTS_DIR / shot_name).exists() else "",
                "timestamp": rs.timestamp if rs else "",
                "duration": rs.duration if rs else 0.0,
                "preview": " · ".join(str(row.get(c, ""))[:40] for c in preview_cols if row.get(c, "")),
            })
    else:
        for k in sorted(raw_rows.keys(), key=lambda x: int(x) if x.isdigit() else 0):
            r = raw_rows[k]
            st = r.get("status", Status.PENDING.value)
            counts[st] = counts.get(st, 0) + 1
            shot_name = Path(r.get("screenshot", "")).name if r.get("screenshot") else ""
            rows_view.append({
                "index": int(k) if k.isdigit() else 0,
                "status": st,
                "attempts": r.get("attempts", 0),
                "error": r.get("error", ""),
                "screenshot": shot_name,
                "screenshot_url": f"/api/screenshots/{shot_name}" if shot_name and (SCREENSHOTS_DIR / shot_name).exists() else "",
                "timestamp": r.get("timestamp", ""),
                "duration": r.get("duration", 0.0),
                "preview": "",
            })

    return {
        "state_file": state_path.name,
        "exists": state_path.exists(),
        "url": state_url,
        "data_source": state_data,
        "counts": counts,
        "rows": rows_view,
    }


@app.post("/api/state/reset")
def api_state_reset(req: ResetStateRequest) -> dict[str, Any]:
    if jobs.running:
        raise HTTPException(status_code=409, detail="Không thể reset khi tiến trình đang chạy.")
    schema_path = _safe_resolve(SCHEMAS_DIR, req.schema_file, must_exist=True)
    schema = FormSchema.load(schema_path)
    state_path = _state_path_for_schema(schema_path)
    store = StateStore(state_path, schema.url, "")
    store.reset()
    return {"reset": True, "state_file": state_path.name}


@app.get("/api/screenshots")
def api_list_screenshots() -> dict[str, Any]:
    return {"items": _list_screenshots()}


@app.get("/api/screenshots/{filename}")
def api_get_screenshot(filename: str):
    path = _safe_resolve(SCREENSHOTS_DIR, filename, must_exist=True)
    return FileResponse(path, media_type="image/png")


# --------------------------------------------------------------------------- #
# Static Frontend
# --------------------------------------------------------------------------- #
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
def index():
    idx = WEB_DIR / "index.html"
    if not idx.exists():
        raise HTTPException(status_code=404, detail="Chưa có giao diện web/index.html")
    return FileResponse(idx, headers={"Cache-Control": "no-cache"})


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    host = os.environ.get("AUTOFORM_HOST", "127.0.0.1")
    port = int(os.environ.get("AUTOFORM_PORT", "8000"))
    url = f"http://{host}:{port}"
    print(f"\n  AutoForm Dashboard dang chay tai: {url}")
    print("  Nhan Ctrl+C trong cua so nay de tat server.\n")
    if os.environ.get("AUTOFORM_NO_BROWSER", "0") != "1":
        # Mở trình duyệt sau 1 giây khi server đã sẵn sàng
        import threading

        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
