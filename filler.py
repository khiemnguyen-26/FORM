"""Universal Action Engine: điền form giống người thật.

`FormFiller.fill_row()` mở một context trình duyệt sạch cho mỗi lần gửi, lặp qua
từng trang (nhận diện Next → ... → Submit), điền từng loại trường, rồi xác nhận
gửi thành công. Khi lỗi sẽ chụp ảnh vào `screenshots/`.

Quy ước lỗi (quan trọng cho cơ chế retry ở scheduler.py):
  * TransientError  — lỗi mạng/timeout, CHƯA bấm Submit → được retry với backoff.
  * FillError       — lỗi dữ liệu/cấu trúc form → không retry.
  * `submitted=True` — đã bấm Submit mà không xác nhận được → TUYỆT ĐỐI không retry
    (tránh gửi trùng).
"""
from __future__ import annotations

import asyncio
import random
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd
from playwright.async_api import (
    Browser,
    Error as PlaywrightError,
    Frame,
    Locator,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)
from rapidfuzz import fuzz

from mapper import match_option, normalize, resolve_value, score_field_column, split_multi
from models import FieldOption, FieldType, FormField, FormSchema, NavButton
from scanner import CONTROL_SELECTOR, assign_keys, extract_page, slugify
from stealth import launch_browser, new_stealth_context

SCREENSHOT_DIR = Path("screenshots")
MAX_PAGES = 40

TRUE_WORDS = {"1", "true", "yes", "y", "x", "on", "co", "có", "dong y", "đồng ý", "checked", "v", "✓"}
SUCCESS_RE = re.compile(
    r"(đã ghi lại câu trả lời|câu trả lời của bạn đã được ghi lại|response has been recorded|"
    r"cảm ơn|cam on|thank you|thanks for|gửi thành công|đã gửi|đã được gửi|submitted|"
    r"submission (?:received|successful)|hoàn tất|hoàn thành|success|all done|đăng ký thành công)",
    re.IGNORECASE,
)

EXTRA_FIELD_SCORE = 80.0   # ngưỡng ghép trường lạ (chỉ xuất hiện ở trang sau) với cột dữ liệu


class FormError(RuntimeError):
    def __init__(self, message: str, submitted: bool = False, screenshot: Optional[str] = None) -> None:
        super().__init__(message)
        self.submitted = submitted
        self.screenshot = screenshot


class FillError(FormError):
    """Lỗi dữ liệu / cấu trúc form — retry vô ích."""


class TransientError(FormError):
    """Lỗi mạng, timeout — có thể retry."""


class SubmitUnconfirmed(FillError):
    """Đã bấm Submit nhưng không xác nhận được kết quả."""


@dataclass
class FillResult:
    status: str                      # "success" | "dry_run"
    message: str = ""
    pages: int = 1
    filled: int = 0
    duration: float = 0.0
    screenshot: Optional[str] = None
    skipped: list[str] = field(default_factory=list)


def _frame_for(page: Page, frame_url: str) -> Frame:
    if not frame_url:
        return page.main_frame
    for fr in page.frames:
        if fr.url == frame_url:
            return fr
    for fr in page.frames:                      # URL có thể đổi query
        if fr.url.split("?")[0] == frame_url.split("?")[0]:
            return fr
    return page.main_frame


def _format_temporal(value: str, field_: FormField) -> str:
    """Chuẩn hóa ngày/giờ về định dạng input HTML yêu cầu."""
    it = field_.input_type
    if it not in ("date", "time", "datetime-local", "month", "week"):
        return value
    try:
        ts = pd.to_datetime(value, dayfirst=True, errors="raise")
    except (ValueError, TypeError):
        return value
    if it == "date":
        return ts.strftime("%Y-%m-%d")
    if it == "time":
        return ts.strftime("%H:%M")
    if it == "month":
        return ts.strftime("%Y-%m")
    if it == "week":
        iso = ts.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    return ts.strftime("%Y-%m-%dT%H:%M")


class FormFiller:
    """Dùng: `async with FormFiller(...) as f: await f.fill_row(schema, row)`."""

    def __init__(
        self,
        headless: bool = True,
        dry_run: bool = False,
        type_delay_ms: tuple[int, int] = (20, 80),
        timeout_ms: int = 30_000,
        pause_between_fields: tuple[float, float] = (0.15, 0.6),
        channel: Optional[str] = None,
        storage_state: Optional[str] = None,
        confirm_timeout_s: float = 20.0,
    ) -> None:
        if type_delay_ms[0] > type_delay_ms[1] or type_delay_ms[0] < 0:
            raise ValueError("type_delay_ms phải có dạng (min, max) với 0 <= min <= max")
        self.headless = headless
        self.dry_run = dry_run
        self.type_delay_ms = type_delay_ms
        self.timeout_ms = timeout_ms
        self.pause_between_fields = pause_between_fields
        self.channel = channel
        self.storage_state = storage_state
        self.confirm_timeout_s = confirm_timeout_s
        self._pw: Optional[Playwright] = None
        self._browser: Optional[Browser] = None

    # ------------------------------------------------------------------ vòng đời
    async def __aenter__(self) -> "FormFiller":
        self._pw = await async_playwright().start()
        try:
            self._browser = await launch_browser(self._pw, headless=self.headless, channel=self.channel)
        except PlaywrightError as exc:
            await self._pw.stop()
            raise FillError(f"Không mở được trình duyệt: {exc}. Hãy chạy: playwright install chromium") from exc
        return self

    async def __aexit__(self, *exc) -> None:
        try:
            if self._browser:
                await self._browser.close()
        finally:
            if self._pw:
                await self._pw.stop()

    # ------------------------------------------------------------------ API chính
    async def fill_row(
        self, schema: FormSchema, row: dict[str, str], row_label: str = "row"
    ) -> FillResult:
        if not self._browser:
            raise RuntimeError("FormFiller chưa được khởi tạo (dùng 'async with').")
        started = asyncio.get_running_loop().time()
        context = await new_stealth_context(self._browser, storage_state=self.storage_state)
        context.set_default_timeout(self.timeout_ms)
        page = await context.new_page()
        try:
            await self._goto(page, schema.url)
            result = await self._run_pages(page, schema, row)
            result.duration = asyncio.get_running_loop().time() - started
            return result
        except FormError as exc:
            exc.screenshot = exc.screenshot or await self._screenshot(page, row_label)
            raise
        except PlaywrightTimeoutError as exc:
            shot = await self._screenshot(page, row_label)
            raise TransientError(f"Hết thời gian chờ: {str(exc).splitlines()[0]}", screenshot=shot) from exc
        except PlaywrightError as exc:
            shot = await self._screenshot(page, row_label)
            msg = str(exc).splitlines()[0]
            if re.search(r"net::|ERR_|Target (page|closed)|Timeout|disconnected", str(exc)):
                raise TransientError(f"Lỗi trình duyệt/mạng: {msg}", screenshot=shot) from exc
            raise FillError(f"Lỗi Playwright: {msg}", screenshot=shot) from exc
        finally:
            await context.close()

    # ------------------------------------------------------------------ điều hướng
    async def _goto(self, page: Page, url: str) -> None:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        except (PlaywrightTimeoutError, PlaywrightError) as exc:
            raise TransientError(f"Không tải được form: {str(exc).splitlines()[0]}") from exc
        await self._settle(page)

    async def _settle(self, page: Page, wait_controls: bool = True) -> None:
        try:
            await page.wait_for_load_state("networkidle", timeout=12_000)
        except PlaywrightTimeoutError:
            pass
        if wait_controls:
            try:
                await page.wait_for_selector(CONTROL_SELECTOR, state="attached", timeout=8_000)
            except PlaywrightTimeoutError:
                pass
        await page.wait_for_timeout(random.randint(300, 800))

    async def _run_pages(self, page: Page, schema: FormSchema, row: dict[str, str]) -> FillResult:
        used_keys: set[str] = set()
        total_filled = 0
        skipped: list[str] = []
        last_signature = None

        for page_no in range(MAX_PAGES):
            _, live_fields, nav = await extract_page(page, page_index=page_no)
            assign_keys(live_fields)
            signature = self._signature(page, live_fields)
            if signature == last_signature:
                raise FillError(f"Trang {page_no} không thay đổi sau khi bấm tiếp — form có thể bị kẹt.")
            last_signature = signature

            if not live_fields and not nav:
                raise FillError(f"Không thấy trường hay nút nào ở trang {page_no + 1} (form đổi cấu trúc?).")

            for lf in live_fields:
                value = self._value_for(lf, schema, row, used_keys)
                if value is None or not value.strip():
                    if lf.required:
                        raise FillError(f"Trường bắt buộc '{lf.label or lf.key}' không có dữ liệu.")
                    skipped.append(lf.label or lf.key)
                    continue
                await self._fill_field(page, lf, value.strip())
                total_filled += 1
                await asyncio.sleep(random.uniform(*self.pause_between_fields))

            kinds = {b.kind: b for b in nav}
            if "next" in kinds:
                await self._click_nav(page, kinds["next"])
                await self._wait_page_changed(page, signature)
                continue

            submit = kinds.get("submit") or await self._fallback_submit(page)
            if submit is None:
                raise FillError("Không tìm thấy nút Next hoặc Submit.")

            if self.dry_run:
                shot = await self._screenshot(page, "dryrun", full=True)
                return FillResult("dry_run", "Đã điền xong, KHÔNG bấm Submit (dry-run).",
                                  pages=page_no + 1, filled=total_filled, screenshot=shot, skipped=skipped)

            await self._submit_and_confirm(page, submit)
            return FillResult("success", "Đã gửi và xác nhận thành công.",
                              pages=page_no + 1, filled=total_filled, skipped=skipped)

        raise FillError(f"Vượt quá {MAX_PAGES} trang mà vẫn chưa gặp nút Submit.")

    @staticmethod
    def _signature(page: Page, fields: list[FormField]) -> tuple:
        return (page.url, tuple((f.label, f.type.value, len(f.options)) for f in fields))

    # ------------------------------------------------------------------ ghép giá trị
    def _value_for(self, live: FormField, schema: FormSchema, row: dict[str, str], used: set[str]) -> Optional[str]:
        sf = self._match_schema_field(live, schema, used)
        if sf is not None:
            used.add(sf.key)
            entry = schema.mapping.get(sf.key)
            return resolve_value(entry, row) if entry else None
        # trường chỉ xuất hiện ở trang sau: thử ghép trực tiếp với cột dữ liệu
        best_col, best = None, 0.0
        for col in row:
            s = score_field_column(live, col)
            if s > best:
                best_col, best = col, s
        if best_col is not None and best >= EXTRA_FIELD_SCORE:
            return row.get(best_col, "")
        return None

    @staticmethod
    def _match_schema_field(live: FormField, schema: FormSchema, used: set[str]) -> Optional[FormField]:
        free = [sf for sf in schema.fields if sf.key not in used]
        live_norm = normalize(live.label)
        if live_norm:
            for sf in free:
                if sf.type == live.type and slugify(sf.label) == slugify(live.label):
                    return sf
            best, best_s = None, 0.0
            for sf in free:
                if sf.type != live.type or not sf.label:
                    continue
                s = fuzz.WRatio(live_norm, normalize(sf.label))
                if s > best_s:
                    best, best_s = sf, s
            if best is not None and best_s >= 88:
                return best
        if live.page_index == 0:
            for sf in free:
                if sf.selector == live.selector and sf.frame_url == live.frame_url and sf.type == live.type:
                    return sf
        return None

    # ------------------------------------------------------------------ điền từng loại
    async def _fill_field(self, page: Page, f: FormField, value: str) -> None:
        frame = _frame_for(page, f.frame_url)
        label = f.label or f.key
        try:
            t = f.type
            if t in (FieldType.TEXT, FieldType.TEXTAREA, FieldType.EMAIL, FieldType.TEL, FieldType.URL,
                     FieldType.NUMBER):
                text = value.replace(",", ".") if t == FieldType.NUMBER and re.fullmatch(r"-?\d+,\d+", value) else value
                await self._type_text(page, frame.locator(f.selector).first, text, multiline=(t == FieldType.TEXTAREA))
            elif t in (FieldType.DATE, FieldType.TIME, FieldType.DATETIME, FieldType.RANGE):
                await self._set_value(frame.locator(f.selector).first, _format_temporal(value, f))
            elif t == FieldType.RICHTEXT:
                await self._type_richtext(page, frame.locator(f.selector).first, value)
            elif t == FieldType.FILE:
                path = Path(value)
                if not path.exists():
                    raise FillError(f"File tải lên không tồn tại: {value}")
                await frame.locator(f.selector).first.set_input_files(str(path))
            elif t == FieldType.SELECT:
                await self._fill_select(frame, f, value)
            elif t == FieldType.DROPDOWN:
                await self._fill_dropdown(page, frame, f, value)
            elif t == FieldType.RADIO:
                opt = self._need_option(f, value)
                await self._set_checked(frame.locator(opt.selector).first, True)
            elif t == FieldType.CHECKBOX_GROUP:
                for part in split_multi(value):
                    opt, _ = match_option(part, f.options)
                    if opt is None:
                        raise FillError(f"'{part}' không khớp lựa chọn nào của '{label}'.")
                    await self._set_checked(frame.locator(opt.selector).first, True)
                    await asyncio.sleep(random.uniform(0.1, 0.35))
            elif t == FieldType.CHECKBOX:
                want = normalize(value) in {normalize(w) for w in TRUE_WORDS}
                await self._set_checked(frame.locator(f.selector).first, want)
            else:  # pragma: no cover - FieldType đã bao phủ hết
                raise FillError(f"Chưa hỗ trợ loại trường: {t}")
        except PlaywrightTimeoutError as exc:
            raise TransientError(f"Hết thời gian khi điền '{label}': {str(exc).splitlines()[0]}") from exc
        except PlaywrightError as exc:
            raise FillError(f"Không điền được '{label}' ({f.type.value}): {str(exc).splitlines()[0]}") from exc

    @staticmethod
    def _need_option(f: FormField, value: str) -> FieldOption:
        opt, _ = match_option(value, f.options)
        if opt is None:
            choices = ", ".join(o.label for o in f.options[:10])
            raise FillError(f"'{value}' không khớp lựa chọn nào của '{f.label or f.key}' (có: {choices}).")
        return opt

    async def _prepare(self, loc: Locator) -> None:
        await loc.wait_for(state="attached", timeout=self.timeout_ms)
        try:
            await loc.scroll_into_view_if_needed(timeout=5_000)
        except PlaywrightError:
            pass

    async def _safe_click(self, loc: Locator) -> None:
        """Click với 3 lớp dự phòng khi phần tử bị che khuất / bị chặn."""
        await self._prepare(loc)
        try:
            await loc.click(timeout=5_000)
            return
        except PlaywrightError:
            pass
        try:
            await loc.click(timeout=3_000, force=True)
            return
        except PlaywrightError:
            pass
        await loc.evaluate("el => el.click()")

    async def _type_text(self, page: Page, loc: Locator, text: str, multiline: bool = False) -> None:
        await self._prepare(loc)
        await self._safe_click(loc)                      # focus
        await loc.fill("")                               # xóa nội dung cũ (kích hoạt input)
        lo, hi = self.type_delay_ms
        if not multiline:
            text = re.sub(r"\s*[\r\n]+\s*", " ", text)   # Enter trong input đơn sẽ submit form
        for ch in text:
            if ch == "\n":
                await page.keyboard.press("Enter")
            elif ch != "\r":
                await page.keyboard.type(ch)
            await asyncio.sleep(random.uniform(lo, hi) / 1000)
        current = await loc.input_value()
        if current != text.replace("\r", ""):
            await loc.fill(text)                         # React controlled input nuốt phím → fill() dự phòng
        await loc.evaluate(
            "el => { el.dispatchEvent(new Event('input', {bubbles: true})); "
            "el.dispatchEvent(new Event('change', {bubbles: true})); el.blur(); }"
        )

    async def _set_value(self, loc: Locator, value: str) -> None:
        await self._prepare(loc)
        await self._safe_click(loc)
        await loc.fill(value)
        await loc.evaluate(
            "el => { el.dispatchEvent(new Event('input', {bubbles: true})); "
            "el.dispatchEvent(new Event('change', {bubbles: true})); el.blur(); }"
        )

    async def _type_richtext(self, page: Page, loc: Locator, text: str) -> None:
        await self._prepare(loc)
        await self._safe_click(loc)
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
        lo, hi = self.type_delay_ms
        for ch in text:
            if ch == "\n":
                await page.keyboard.press("Shift+Enter")
            elif ch != "\r":
                await page.keyboard.type(ch)
            await asyncio.sleep(random.uniform(lo, hi) / 1000)
        await loc.evaluate("el => { el.dispatchEvent(new Event('change', {bubbles: true})); el.blur(); }")

    async def _fill_select(self, frame: Frame, f: FormField, value: str) -> None:
        loc = frame.locator(f.selector).first
        await self._prepare(loc)
        if f.multiple:
            labels = []
            for part in split_multi(value):
                labels.append(self._need_option(FormField(**{**f.model_dump(), "options": f.options}), part).label)
            await loc.select_option(label=labels)
        else:
            opt = self._need_option(f, value)
            try:
                await loc.select_option(label=opt.label, timeout=5_000)
            except PlaywrightError:
                await loc.select_option(value=opt.value, timeout=5_000)
        await loc.evaluate("el => el.dispatchEvent(new Event('change', {bubbles: true}))")

    async def _fill_dropdown(self, page: Page, frame: Frame, f: FormField, value: str) -> None:
        loc = frame.locator(f.selector).first
        await self._prepare(loc)
        is_input = await loc.evaluate("el => el.tagName === 'INPUT'")
        await self._safe_click(loc)
        target = value
        if f.options:
            opt, _ = match_option(value, f.options)
            if opt is not None:
                target = opt.label
        if is_input:                                      # combobox có ô tìm kiếm
            await page.keyboard.type(target, delay=random.randint(*self.type_delay_ms))
        options = frame.locator('[role="option"]:visible')
        try:
            await options.first.wait_for(state="visible", timeout=4_000)
        except PlaywrightTimeoutError:
            if is_input:
                await page.keyboard.press("Enter")
                return
            raise FillError(f"Menu của '{f.label or f.key}' không hiển thị danh sách lựa chọn.")
        # Menu có hiệu ứng chuyển động: danh sách có thể hiện dần → đọc lại đến khi khớp (tối đa ~4s)
        opt, texts, datavals = None, [], []
        for _attempt in range(14):
            texts = [t.strip() for t in await options.all_inner_texts()]
            datavals = await options.evaluate_all("els => els.map(e => e.getAttribute('data-value') || '')")
            live_opts = [FieldOption(label=t, value=d) for t, d in zip(texts, datavals) if t]
            opt, _ = match_option(target, live_opts)
            if opt is not None:
                break
            await page.wait_for_timeout(300)
        if opt is None:
            await page.keyboard.press("Escape")
            raise FillError(f"'{value}' không có trong menu của '{f.label or f.key}' (có: {', '.join(texts[:10])}).")
        idx = next(i for i, (t, d) in enumerate(zip(texts, datavals)) if t == opt.label and d == opt.value)
        await self._safe_click(options.nth(idx))
        await page.wait_for_timeout(250)

    async def _is_checked(self, loc: Locator) -> bool:
        return bool(await loc.evaluate(
            "el => el.tagName === 'INPUT' ? el.checked : el.getAttribute('aria-checked') === 'true'"))

    async def _set_checked(self, loc: Locator, want: bool) -> None:
        await self._prepare(loc)
        if await self._is_checked(loc) == want:
            return
        await self._safe_click(loc)
        if await self._is_checked(loc) == want:
            return
        # input ẩn: click vào <label> bao quanh
        label = loc.locator("xpath=ancestor::label[1]")
        if await label.count():
            await label.first.click(force=True)
            if await self._is_checked(loc) == want:
                return
        await loc.evaluate("el => el.click()")
        if await self._is_checked(loc) != want:
            raise FillError("Không thể đặt trạng thái chọn cho phần tử (bị chặn hoặc bị vô hiệu hóa).")

    # ------------------------------------------------------------------ điều hướng / gửi
    async def _click_nav(self, page: Page, btn: NavButton) -> None:
        await self._safe_click(_frame_for(page, btn.frame_url).locator(btn.selector).first)

    async def _fallback_submit(self, page: Page) -> Optional[NavButton]:
        loc = page.locator('button[type="submit"], input[type="submit"]').first
        if await loc.count():
            return NavButton(kind="submit", text="(submit)", selector='button[type="submit"], input[type="submit"]')
        return None

    async def _validation_errors(self, page: Page) -> list[str]:
        msgs: list[str] = []
        for fr in page.frames:
            try:
                got = await fr.evaluate(
                    """() => {
                      const out = [];
                      document.querySelectorAll('[role="alert"], [aria-invalid="true"]').forEach(e => {
                        const t = (e.innerText || '').trim(); if (t) out.push(t.slice(0, 120)); });
                      const bad = document.querySelectorAll('input:invalid, select:invalid, textarea:invalid').length;
                      if (bad) out.push(bad + ' trường không hợp lệ theo trình duyệt');
                      return out.slice(0, 5); }"""
                )
                msgs.extend(got)
            except PlaywrightError:
                continue
        return msgs

    async def _wait_page_changed(self, page: Page, old_signature: tuple) -> None:
        deadline = asyncio.get_running_loop().time() + 12
        while asyncio.get_running_loop().time() < deadline:
            await page.wait_for_timeout(500)
            try:
                _, fields, _ = await extract_page(page)
            except PlaywrightError:
                continue
            assign_keys(fields)
            if self._signature(page, fields) != old_signature:
                await self._settle(page, wait_controls=False)
                return
        errs = await self._validation_errors(page)
        detail = f" Lỗi hiển thị: {'; '.join(errs)}" if errs else ""
        raise FillError("Bấm Next nhưng trang không chuyển (thiếu trường bắt buộc?)." + detail)

    async def _page_state(self, page: Page) -> tuple[str, int]:
        texts, controls = [], 0
        for fr in page.frames:
            try:
                texts.append(await fr.evaluate("() => document.body ? document.body.innerText : ''"))
                controls += await fr.evaluate(
                    """sel => Array.from(document.querySelectorAll(sel)).filter(e => {
                         const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }).length""",
                    CONTROL_SELECTOR,
                )
            except PlaywrightError:
                continue
        return "\n".join(texts), controls

    async def _submit_and_confirm(self, page: Page, btn: NavButton) -> None:
        url_before = page.url
        text_before, controls_before = await self._page_state(page)
        pre_match = bool(SUCCESS_RE.search(text_before))
        try:
            await self._click_nav(page, btn)
        except PlaywrightTimeoutError as exc:
            raise TransientError(f"Không bấm được nút Submit: {str(exc).splitlines()[0]}") from exc
        except PlaywrightError as exc:
            raise FillError(f"Không bấm được nút Submit: {str(exc).splitlines()[0]}") from exc

        # TỪ ĐÂY form có thể đã được gửi → mọi lỗi đều mang submitted=True (không retry)
        deadline = asyncio.get_running_loop().time() + self.confirm_timeout_s
        while asyncio.get_running_loop().time() < deadline:
            await page.wait_for_timeout(700)
            try:
                if page.url != url_before:
                    return
                text, controls = await self._page_state(page)
            except PlaywrightError:
                return        # trang đã điều hướng giữa chừng → coi là chuyển hướng sau khi gửi
            if controls == 0 and controls_before > 0:
                return
            if not pre_match and SUCCESS_RE.search(text):
                return
        errs = await self._validation_errors(page)
        detail = f" Lỗi hiển thị: {'; '.join(errs)}" if errs else ""
        raise SubmitUnconfirmed(
            "Đã bấm Submit nhưng không xác nhận được gửi thành công." + detail, submitted=True)

    async def _screenshot(self, page: Page, prefix: str, full: bool = True) -> Optional[str]:
        try:
            SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^\w\-]+", "_", prefix)
            path = SCREENSHOT_DIR / f"{safe}_{datetime.now():%Y%m%d_%H%M%S}.png"
            await page.screenshot(path=str(path), full_page=full)
            return str(path)
        except Exception:  # noqa: BLE001 - ảnh chụp không được che lỗi gốc
            return None
