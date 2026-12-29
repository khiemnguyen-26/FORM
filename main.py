"""AutoFormCLI — scan / map / run.

    python main.py scan --url "<URL>" --out schema.json
    python main.py map  --schema schema.json --data data.csv
    python main.py run  --schema schema.json --data data.csv --delay-min 30 --delay-max 120 --headless
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Confirm
from rich.table import Table
from rich.text import Text

from filler import FillError, FormFiller
from mapper import (AnthropicLLMHook, DataLoadError, DEFAULT_THRESHOLD, _issues_table, load_data, run_mapping,
                    validate_mapping)
from models import FormSchema
from scanner import FormScanner, ScannerError, render_schema_table
from scheduler import (BatchRunner, RateLimiter, RunStats, ScheduleConfig, ScheduleMode, StateStore, parse_window)

app = typer.Typer(help="AutoFormCLI — tự động nhận diện & điền biểu mẫu web.", add_completion=False,
                  no_args_is_help=True)
console = Console()


def _fail(msg: str, code: int = 1) -> "typer.Exit":
    console.print(f"[red]✖ {msg}[/]")
    return typer.Exit(code)


# --------------------------------------------------------------------------- scan
@app.command()
def scan(
    url: str = typer.Option(..., "--url", help="URL của form"),
    out: Path = typer.Option(Path("schemas/form_schema.json"), "--out", help="File schema xuất ra"),
    headless: bool = typer.Option(True, "--headless/--headed", help="Ẩn/hiện cửa sổ trình duyệt"),
    settle_ms: int = typer.Option(1500, help="Thời gian chờ thêm cho SPA render (ms)"),
    channel: Optional[str] = typer.Option(None, help="vd: chrome để dùng Google Chrome cài sẵn"),
) -> None:
    """Quét form và tạo file schema."""
    scanner = FormScanner(headless=headless, settle_ms=settle_ms, channel=channel)
    try:
        with console.status("Đang quét form..."):
            schema = asyncio.run(scanner.scan(url, out))
    except ScannerError as exc:
        raise _fail(str(exc))
    console.print(render_schema_table(schema))
    nav = ", ".join(f"{b.kind}:'{b.text}'" for b in schema.navigation) or "(không thấy)"
    console.print(f"Nút điều hướng: {nav}")
    console.print(f"[green]✔ Đã lưu {len(schema.fields)} trường vào {out}[/]")
    console.print(f"Bước tiếp: python main.py map --schema {out} --data <data.csv>")


# --------------------------------------------------------------------------- map
@app.command("map")
def map_cmd(
    schema: Path = typer.Option(..., "--schema"),
    data: Path = typer.Option(..., "--data"),
    sheet: Optional[str] = typer.Option(None, help="Tên sheet (chỉ với .xlsx)"),
    threshold: float = typer.Option(DEFAULT_THRESHOLD, help="Điểm tối thiểu (0-100) để tự ghép"),
    yes: bool = typer.Option(False, "--yes", help="Không hỏi, nhận kết quả tự ghép"),
    llm: bool = typer.Option(False, "--llm", help="Dùng Claude ghép các trường còn thiếu (cần ANTHROPIC_API_KEY)"),
) -> None:
    """Kiểm tra và tinh chỉnh ánh xạ cột dữ liệu ↔ câu hỏi."""
    try:
        run_mapping(schema, data, sheet, threshold, interactive=not yes,
                    llm_hook=AnthropicLLMHook() if llm else None)
    except (DataLoadError, FileNotFoundError, ValueError) as exc:
        raise _fail(str(exc))


# --------------------------------------------------------------------------- run
def _fmt_secs(sec: float) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def render_dashboard(stats: RunStats, cfg_text: str, dry_run: bool, preexisting: dict[str, int]) -> Panel:
    width = 40
    frac = stats.done / stats.total if stats.total else 0
    bar = "█" * int(frac * width) + "░" * (width - int(frac * width))
    elapsed = time.monotonic() - stats.started
    eta = (elapsed / stats.done * (stats.total - stats.done)) if stats.done else 0

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold"); grid.add_column()
    grid.add_row("Tiến độ", f"[cyan]{bar}[/] {stats.done}/{stats.total} ({frac * 100:.0f}%)")
    grid.add_row("Thành công", f"[green]{stats.success}[/]   Thất bại: [red]{stats.failed}[/]   "
                               f"Tỷ lệ: {stats.success_rate:.0f}%")
    grid.add_row("Trước đó", f"đã xong {preexisting.get('SUCCESS', 0)}, lỗi {preexisting.get('FAILED', 0)}")
    grid.add_row("Hiện tại", f"{stats.phase}" + (f"  (dòng {stats.current_row})" if stats.current_row else ""))
    if stats.countdown > 0:
        nxt = f" → dòng {stats.next_row}" if stats.next_row else ""
        grid.add_row("Đếm ngược", f"[yellow]{_fmt_secs(stats.countdown)}[/]{nxt}")
    grid.add_row("Thời gian", f"đã chạy {_fmt_secs(elapsed)} · ước tính còn {_fmt_secs(eta)}")
    grid.add_row("Cấu hình", cfg_text)

    log = Text()
    for ts, msg, style in list(stats.log)[-8:]:
        log.append(f"{ts} ", style="dim"); log.append(msg + "\n", style=style or None)
    title = "AutoFormCLI — DRY-RUN (không bấm Submit)" if dry_run else "AutoFormCLI — đang chạy"
    return Panel(Group(grid, Text(""), Panel(log, title="Nhật ký", border_style="dim")), title=title,
                 border_style="yellow" if dry_run else "green")


@app.command()
def run(
    schema: Path = typer.Option(..., "--schema"),
    data: Path = typer.Option(..., "--data"),
    sheet: Optional[str] = typer.Option(None),
    mode: ScheduleMode = typer.Option(ScheduleMode.JITTER, help="fixed | jitter | window"),
    delay: float = typer.Option(60.0, "--delay", help="Giây nghỉ cố định (mode fixed)"),
    delay_min: float = typer.Option(45.0, "--delay-min", help="Nghỉ tối thiểu (giây)"),
    delay_max: float = typer.Option(180.0, "--delay-max", help="Nghỉ tối đa (giây)"),
    window: Optional[str] = typer.Option(None, "--window", help="Khung giờ chạy, vd 08:00-22:00"),
    headless: bool = typer.Option(False, "--headless/--headed", help="Chạy ẩn / hiện trình duyệt"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Điền thử, KHÔNG bấm Submit"),
    state: Path = typer.Option(Path("state/state.json"), "--state", help="File lưu trạng thái để resume"),
    retries: int = typer.Option(3, help="Số lần thử lại khi lỗi mạng/timeout"),
    retry_failed: bool = typer.Option(False, "--retry-failed", help="Chạy lại cả các dòng FAILED"),
    start_row: int = typer.Option(1, "--start-row", help="Bắt đầu từ dòng số (1 = dòng dữ liệu đầu)"),
    limit: Optional[int] = typer.Option(None, "--limit", help="Chỉ chạy tối đa N dòng"),
    reset: bool = typer.Option(False, "--reset", help="Xóa state cũ, chạy lại từ đầu"),
    type_delay_min: int = typer.Option(20, help="Độ trễ gõ phím tối thiểu (ms)"),
    type_delay_max: int = typer.Option(80, help="Độ trễ gõ phím tối đa (ms)"),
    channel: Optional[str] = typer.Option(None, help="vd: chrome"),
    force: bool = typer.Option(False, "--force", help="Chạy dù dữ liệu còn lỗi kiểm tra"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Bỏ qua bước xác nhận"),
) -> None:
    """Chạy tiến trình điền tự động với dashboard trực tiếp."""
    # ---- nạp & kiểm tra đầu vào
    try:
        form = FormSchema.load(schema)
        table = load_data(data, sheet)
        cfg_kwargs = dict(mode=mode, fixed_seconds=delay, min_seconds=delay_min, max_seconds=delay_max)
        if window:
            cfg_kwargs["window_start"], cfg_kwargs["window_end"] = parse_window(window)
        cfg = ScheduleConfig(**cfg_kwargs)
    except (FileNotFoundError, DataLoadError, ValueError) as exc:
        raise _fail(str(exc))

    if not form.mapping or all(e.column is None and e.constant is None for e in form.mapping.values()):
        raise _fail(f"Schema chưa có ánh xạ. Chạy trước: python main.py map --schema {schema} --data {data}")
    if start_row < 1:
        raise _fail("--start-row phải >= 1")

    issues = validate_mapping(form, table)
    errors = [i for i in issues if i.severity == "error"]
    if issues:
        console.print(_issues_table(issues, form))
    if errors and not force:
        raise _fail(f"Có {len(errors)} lỗi dữ liệu. Sửa dữ liệu/ánh xạ hoặc dùng --force.")

    try:
        store = StateStore.load(state, form.url, str(data))
    except ValueError as exc:
        raise _fail(str(exc))
    if reset and not dry_run:
        store.reset()

    todo = store.pending_indices(table, retry_failed, start_row)
    if limit is not None:
        todo = todo[:limit]
    counts = store.counts(table)
    if not todo:
        console.print(f"[green]Không còn dòng nào cần chạy[/] (xong {counts['SUCCESS']}, lỗi {counts['FAILED']}; "
                      "dùng --retry-failed hoặc --reset nếu cần).")
        raise typer.Exit(0)

    if cfg.mode == ScheduleMode.FIXED:
        cfg_text = f"fixed {cfg.fixed_seconds:.0f}s"
    else:
        cfg_text = f"jitter {cfg.min_seconds:.0f}–{cfg.max_seconds:.0f}s (phân phối chuẩn)"
    if cfg.window_start:
        cfg_text += f" · khung giờ {cfg.window_start}-{cfg.window_end}"
    cfg_text += f" · {'headless' if headless else 'headed'} · retry {retries}"

    console.print(Panel(
        f"Form: {form.title or form.url}\nSẽ chạy [bold]{len(todo)}[/] dòng (đã xong {counts['SUCCESS']}, "
        f"lỗi {counts['FAILED']})\n{cfg_text}\nChế độ: "
        + ("[yellow]DRY-RUN — không gửi[/]" if dry_run else "[red]GỬI THẬT[/]"), title="Xác nhận"))
    if not yes and not dry_run and not Confirm.ask("Bắt đầu gửi thật?", default=False):
        raise typer.Exit(0)

    asyncio.run(_run_async(form, table, cfg, store, headless, dry_run, retries, retry_failed, start_row, limit,
                           (type_delay_min, type_delay_max), channel, cfg_text, counts, state))


async def _run_async(form, table, cfg, store, headless, dry_run, retries, retry_failed, start_row, limit,
                     type_delay, channel, cfg_text, counts, state_path) -> None:
    try:
        filler_cm = FormFiller(headless=headless, dry_run=dry_run, type_delay_ms=type_delay, channel=channel)
    except ValueError as exc:
        raise _fail(str(exc))
    runner = None
    try:
        async with filler_cm as filler:
            runner = BatchRunner(form, table, filler, RateLimiter(cfg), store, dry_run=dry_run, retries=retries,
                                 retry_failed=retry_failed, start_row=start_row, limit=limit)
            with Live(render_dashboard(runner.stats, cfg_text, dry_run, counts), console=console,
                      refresh_per_second=4, transient=False) as live:
                task = asyncio.create_task(runner.run())
                while not task.done():
                    live.update(render_dashboard(runner.stats, cfg_text, dry_run, counts))
                    await asyncio.sleep(0.25)
                live.update(render_dashboard(runner.stats, cfg_text, dry_run, counts))
                await task
    except FillError as exc:
        raise _fail(str(exc))
    except (KeyboardInterrupt, asyncio.CancelledError):
        console.print("\n[yellow]Đã dừng bởi người dùng.[/] Dòng đang chạy dở vẫn ở trạng thái PENDING.")
        console.print(f"Chạy lại cùng lệnh để tiếp tục từ chỗ dừng (state: {state_path}).")
        raise typer.Exit(130)

    s = runner.stats
    console.print(f"\n[bold]Kết thúc:[/] {s.success} thành công, {s.failed} thất bại / {s.total} dòng.")
    if s.failed:
        console.print("Ảnh chụp lỗi trong thư mục screenshots/. Chạy lại các dòng lỗi bằng --retry-failed.")
        raise typer.Exit(2)


if __name__ == "__main__":
    try:
        app()
    except KeyboardInterrupt:
        console.print("\n[yellow]Đã dừng.[/]")
        sys.exit(130)
