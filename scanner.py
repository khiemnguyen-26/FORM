"""Universal DOM Scanner & Field Extractor.

Quét toàn bộ DOM (kể cả iframe) của một trang form và trích xuất:
  * control chuẩn: input / textarea / select
  * control tùy biến ARIA: role=radio|checkbox|listbox|combobox|textbox, contenteditable
  * ngữ cảnh: label, placeholder, name, id, aria-label, required, danh sách option
  * nút điều hướng: Next / Submit / Back

Hàm `extract_page()` được thiết kế để `filler.py` dùng lại khi gặp form nhiều trang.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from playwright.async_api import (
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)
from rich.console import Console
from rich.table import Table

from models import FieldOption, FieldType, FormField, FormSchema, NavButton
from stealth import launch_browser, new_stealth_context

console = Console()

SCREENSHOT_DIR = Path("screenshots")

CONTROL_SELECTOR = (
    "input:not([type=hidden]), textarea, select, [role=radio], [role=checkbox], "
    "[role=listbox], [role=combobox], [role=textbox], [contenteditable='true'], [contenteditable='']"
)

IGNORED_FRAME_HINTS = ("recaptcha", "doubleclick", "googletagmanager", "googlesyndication", "facebook.com/tr")


class ScannerError(RuntimeError):
    """Lỗi khi quét form (không tải được trang, không thấy trường nào...)."""


# --------------------------------------------------------------------------- #
# JavaScript chạy trong trang. Trả về {title, fields, buttons}.
# --------------------------------------------------------------------------- #
EXTRACT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const text = el => (el ? clean(el.innerText || el.textContent || '') : '');
  const norm = s => clean(s).normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/đ/gi, 'd').toLowerCase();
  const esc = v => (window.CSS && CSS.escape) ? CSS.escape(v) : String(v).replace(/[^a-zA-Z0-9_-]/g, '\\$&');
  const qsa = (sel, root) => { try { return Array.from((root || document).querySelectorAll(sel)); } catch (e) { return []; } };
  const countMatches = sel => { try { return document.querySelectorAll(sel).length; } catch (e) { return 0; } };
  const stableId = id => !!id && !/^(:|«|radix-|react-|ember|mui-|headlessui|rc_)/i.test(id) && !/\d{5,}/.test(id);

  const isVisible = el => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && (r.width > 0 || r.height > 0);
  };

  // ---- selector ổn định --------------------------------------------------
  const cssPath = el => {
    if (stableId(el.id)) { const s = '#' + esc(el.id); if (countMatches(s) === 1) return s; }
    const tag = el.tagName.toLowerCase();
    const name = el.getAttribute('name');
    if (name) {
      const s = tag + '[name="' + name.replace(/"/g, '\\"') + '"]';
      if (countMatches(s) === 1) return s;
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.documentElement) {
      if (cur !== el && stableId(cur.id) && countMatches('#' + esc(cur.id)) === 1) {
        parts.unshift('#' + esc(cur.id));
        break;
      }
      let part = cur.tagName.toLowerCase();
      const parent = cur.parentElement;
      if (parent) {
        const sibs = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
        if (sibs.length > 1) part += ':nth-of-type(' + (sibs.indexOf(cur) + 1) + ')';
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(' > ');
  };

  // ---- tìm nhãn / tiêu đề câu hỏi ---------------------------------------
  const HEADING_SEL = '[role="heading"], legend, h1, h2, h3, h4, h5, h6, [class*="title" i]';

  const byIds = idsStr => (idsStr || '').split(/\s+/).map(id => text(document.getElementById(id))).filter(Boolean).join(' ');

  const headingFor = el => {
    let a = el.parentElement;
    for (let depth = 0; a && depth < 6 && a !== document.body; depth++, a = a.parentElement) {
      const cands = qsa(HEADING_SEL, a).filter(h =>
        !h.contains(el) && (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) && text(h));
      if (cands.length) return text(cands[cands.length - 1]);
    }
    return '';
  };

  const prevText = el => {
    let cur = el;
    for (let i = 0; i < 3 && cur; i++) {
      let p = cur.previousElementSibling;
      while (p) {
        const t = text(p);
        if (t && t.length < 150 && !p.querySelector('input,textarea,select')) return t;
        p = p.previousElementSibling;
      }
      cur = cur.parentElement;
    }
    return '';
  };

  const labelFor = el => {
    let t = byIds(el.getAttribute('aria-labelledby'));
    if (t) return t;
    if (el.labels && el.labels.length) {
      t = clean(Array.from(el.labels).map(text).join(' '));
      if (t) return t;
    }
    t = clean(el.getAttribute('aria-label') || '');
    if (t) return t;
    return headingFor(el) || prevText(el) || '';
  };

  const groupLabel = (container, first) => {
    if (container) {
      let t = byIds(container.getAttribute('aria-labelledby'));
      if (t) return t;
      t = clean(container.getAttribute('aria-label') || '');
      if (t) return t;
      const lg = container.querySelector('legend');
      if (lg && text(lg)) return text(lg);
    }
    return headingFor(first) || prevText(first) || '';
  };

  const describedBy = el => byIds(el.getAttribute('aria-describedby'));

  const isRequired = (el, label, container) => {
    if (el.required || el.getAttribute('aria-required') === 'true') return true;
    if (container && container.getAttribute && container.getAttribute('aria-required') === 'true') return true;
    if (/\*\s*$/.test(label || '')) return true;
    const q = el.closest('[role="listitem"]');
    return !!(q && q.querySelector('[aria-label="Required question"], [aria-label="Câu hỏi bắt buộc"]'));
  };

  // ---- nhãn của từng option ---------------------------------------------
  const nativeOptLabel = el => {
    let t = '';
    if (el.labels && el.labels.length) t = clean(Array.from(el.labels).map(text).join(' '));
    if (!t) t = clean(el.getAttribute('aria-label') || '');
    if (!t) t = byIds(el.getAttribute('aria-labelledby'));
    if (!t && el.nextSibling && el.nextSibling.nodeType === 3) t = clean(el.nextSibling.textContent);
    if (!t && el.nextElementSibling) t = text(el.nextElementSibling);
    if (!t) t = clean(el.value || '');
    return t;
  };
  const customOptLabel = el =>
    clean(el.getAttribute('aria-label') || '') || clean(el.getAttribute('data-answer-value') || '') ||
    clean(el.getAttribute('data-value') || '') || text(el) || text(el.closest('label'));

  // ---- gom nhóm radio / checkbox ----------------------------------------
  const ids = new Map();
  const idOf = n => { if (!ids.has(n)) ids.set(n, ids.size); return ids.get(n); };
  const BROAD = 'input:not([type=radio]):not([type=checkbox]):not([type=hidden]), textarea, select, [role=listbox], [role=radiogroup], [role=group]';
  const tooBroad = c => qsa(BROAD, c).length > 0;
  const groupContainer = el => {
    const cands = [
      el.closest('[role="radiogroup"], [role="group"], fieldset'),
      el.closest('[role="list"]'),
      el.closest('[role="listitem"]'),
      el.parentElement,
    ];
    for (const c of cands) { if (c && !tooBroad(c)) return c; }
    return el.parentElement;
  };

  const fields = [];
  const captured = new Set();
  const addField = (el, f) => { f._el = el; fields.push(f); captured.add(el); };

  const TYPE_MAP = {
    text: 'text', password: 'text', color: 'text', email: 'email', tel: 'tel', url: 'url',
    number: 'number', date: 'date', month: 'date', week: 'date', time: 'time',
    'datetime-local': 'datetime', file: 'file', range: 'range',
  };

  const groups = new Map();   // key -> {kind, els, container, custom, name}
  const others = [];          // ô nhập kèm lựa chọn "Khác"

  // ===== 1. Control chuẩn =================================================
  for (const el of qsa('input, textarea, select')) {
    if (el.disabled) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : tag)).toLowerCase();
    if (tag === 'input' && ['hidden', 'submit', 'button', 'image', 'reset'].includes(type)) continue;
    if (type === 'search' || el.closest('[role="search"]')) continue;
    if (/recaptcha/i.test(el.name || '') || /recaptcha/i.test(String(el.className || ''))) continue;
    if (el.closest('[role="listbox"]')) continue;
    if (el.closest('[data-value="__other_option__"]')) { others.push(el); continue; }

    const bypassVisible = (type === 'radio' || type === 'checkbox' || type === 'file');
    // radio/checkbox/file thường bị ẩn bằng CSS nhưng nhãn/khung cha vẫn hiện → vẫn nhận
    const shown = isVisible(el) || (bypassVisible && (
      (el.labels && Array.from(el.labels).some(isVisible)) || isVisible(el.closest('label')) || isVisible(el.parentElement)));
    if (!shown) continue;                               // loại honeypot / input ở trang ẩn

    if (type === 'radio' || type === 'checkbox') {
      const container = groupContainer(el);
      const formIdx = el.form ? Array.from(document.forms).indexOf(el.form) : -1;
      const key = type + '|' + (el.name ? 'n:' + el.name + '|' + formIdx : 'c:' + idOf(container));
      if (!groups.has(key)) groups.set(key, { kind: type, els: [], container, custom: false, name: el.name || '' });
      groups.get(key).els.push(el);
      continue;
    }

    const label = labelFor(el);
    let ftype;
    let options = [];
    if (tag === 'select') {
      ftype = 'select';
      options = Array.from(el.options).map((o, i) => ({
        label: clean(o.textContent), value: o.value, selector: '', checked: o.selected, is_other: false,
        _ph: (o.value === '' && (o.disabled || i === 0)),
      })).filter(o => !o._ph).map(o => { delete o._ph; return o; });
    } else if (tag === 'textarea') {
      ftype = 'textarea';
    } else if ((el.getAttribute('role') || '') === 'combobox') {
      ftype = 'dropdown';
    } else {
      ftype = TYPE_MAP[type] || 'text';
    }
    addField(el, {
      type: ftype, input_type: (el.getAttribute('role') === 'combobox') ? 'combobox' : type,
      label, selector: cssPath(el), name: el.getAttribute('name') || '', id: el.id || '',
      placeholder: el.getAttribute('placeholder') || '', aria_label: el.getAttribute('aria-label') || '',
      description: describedBy(el), required: isRequired(el, label, null),
      multiple: !!el.multiple, options, visible: isVisible(el),
    });
  }

  // ===== 2. radio / checkbox tùy biến (ARIA) ================================
  for (const el of qsa('[role="radio"], [role="checkbox"]')) {
    if (el.tagName === 'INPUT') continue;
    if (el.getAttribute('aria-disabled') === 'true') continue;
    if (!(isVisible(el) || isVisible(el.closest('label')) || isVisible(el.parentElement))) continue;
    const kind = el.getAttribute('role');
    const container = groupContainer(el);
    const key = kind + '|c:' + idOf(container);
    if (!groups.has(key)) groups.set(key, { kind, els: [], container, custom: true, name: '' });
    groups.get(key).els.push(el);
  }

  for (const g of groups.values()) {
    const first = g.els[0];
    const optionOf = e => {
      const lab = g.custom ? customOptLabel(e) : nativeOptLabel(e);
      const val = g.custom ? (e.getAttribute('data-value') || lab) : (e.value || lab);
      const other = e.getAttribute('data-value') === '__other_option__' || !!e.closest('[data-value="__other_option__"]') ||
        /^(other|khác|khac)\b/i.test(norm(lab)) && others.length > 0;
      const checked = g.custom ? e.getAttribute('aria-checked') === 'true' : !!e.checked;
      return { label: lab, value: val, selector: cssPath(e), checked, is_other: !!other };
    };
    const opts = g.els.map(optionOf);

    if (g.kind === 'radio') {
      const label = groupLabel(g.container && (g.container.matches('[role="radiogroup"], [role="group"], fieldset') ? g.container : null), first);
      const sel = (!g.custom && g.name) ? 'input[type="radio"][name="' + g.name.replace(/"/g, '\\"') + '"]'
        : (g.container ? cssPath(g.container) : cssPath(first));
      addField(first, {
        type: 'radio', input_type: 'radio', label, selector: sel, name: g.name, id: '',
        placeholder: '', aria_label: (g.container && g.container.getAttribute('aria-label')) || '',
        description: '', required: g.els.some(e => isRequired(e, label, g.container)),
        multiple: false, options: opts, visible: g.els.some(isVisible) || g.custom,
      });
    } else if (g.els.length > 1) {
      const label = groupLabel(g.container && (g.container.matches('[role="group"], fieldset, [role="list"]') ? g.container : null), first);
      const sel = (!g.custom && g.name) ? 'input[type="checkbox"][name="' + g.name.replace(/"/g, '\\"') + '"]'
        : (g.container ? cssPath(g.container) : cssPath(first));
      addField(first, {
        type: 'checkbox_group', input_type: 'checkbox', label, selector: sel, name: g.name, id: '',
        placeholder: '', aria_label: (g.container && g.container.getAttribute('aria-label')) || '',
        description: '', required: g.els.some(e => isRequired(e, label, g.container)),
        multiple: true, options: opts, visible: g.els.some(isVisible) || g.custom,
      });
    } else {
      const label = (g.custom ? customOptLabel(first) : nativeOptLabel(first)) || groupLabel(null, first);
      addField(first, {
        type: 'checkbox', input_type: 'checkbox', label, selector: cssPath(first), name: g.name,
        id: first.id || '', placeholder: '', aria_label: first.getAttribute('aria-label') || '',
        description: describedBy(first), required: isRequired(first, label, null),
        multiple: false, options: [], visible: isVisible(first) || g.custom,
      });
    }
  }

  // ===== 3. Dropdown tùy biến: listbox / combobox không phải input ===========
  const popupIds = new Set();
  const combos = qsa('[role="combobox"]');
  for (const c of combos) {
    for (const attr of ['aria-controls', 'aria-owns']) {
      (c.getAttribute(attr) || '').split(/\s+/).filter(Boolean).forEach(i => popupIds.add(i));
    }
  }
  const collectOptions = (box, scope) => {
    const out = [];
    const seen = new Set();
    for (const o of qsa('[role="option"]', scope)) {
      const lab = customOptLabel(o);
      const val = o.getAttribute('data-value');
      if (val === '' || !lab || seen.has(lab)) continue;
      seen.add(lab);
      out.push({ label: lab, value: val || lab, selector: cssPath(o), checked: o.getAttribute('aria-selected') === 'true', is_other: false });
    }
    return out;
  };

  for (const lb of qsa('[role="listbox"]')) {
    if (lb.id && popupIds.has(lb.id)) continue;
    if (!isVisible(lb)) continue;                       // popup đang đóng / trang đã ẩn
    if (lb.closest('[role="combobox"]') && lb.closest('[role="combobox"]') !== lb) continue;
    const q = lb.closest('[role="listitem"]');
    const scope = (q && !tooBroad(q) ? q : (lb.parentElement || lb));
    let options = collectOptions(lb, lb);
    if (!options.length) options = collectOptions(lb, scope);
    const label = labelFor(lb);
    addField(lb, {
      type: 'dropdown', input_type: 'listbox', label, selector: cssPath(lb), name: '', id: lb.id || '',
      placeholder: '', aria_label: lb.getAttribute('aria-label') || '', description: describedBy(lb),
      required: isRequired(lb, label, null), multiple: lb.getAttribute('aria-multiselectable') === 'true',
      options, visible: isVisible(lb),
    });
  }

  for (const cb of combos) {
    if (cb.tagName === 'INPUT' || captured.has(cb)) continue;      // input[role=combobox] đã xử lý ở bước 1
    if (cb.querySelector('input, textarea') && Array.from(captured).some(c => cb.contains(c))) continue;
    if (!isVisible(cb)) continue;
    let options = [];
    for (const attr of ['aria-controls', 'aria-owns']) {
      for (const i of (cb.getAttribute(attr) || '').split(/\s+/).filter(Boolean)) {
        const pop = document.getElementById(i);
        if (pop) options = options.concat(collectOptions(pop, pop));
      }
    }
    const label = labelFor(cb);
    addField(cb, {
      type: 'dropdown', input_type: 'combobox', label, selector: cssPath(cb), name: '', id: cb.id || '',
      placeholder: '', aria_label: cb.getAttribute('aria-label') || '', description: describedBy(cb),
      required: isRequired(cb, label, null), multiple: false, options, visible: true,
    });
  }

  // ===== 4. contenteditable / role=textbox ==================================
  for (const el of qsa('[contenteditable="true"], [contenteditable=""], [role="textbox"]')) {
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') continue;
    if (Array.from(captured).some(c => c !== el && (c.contains(el) || el.contains(c)))) continue;
    if (el.closest('[role="search"]') || !isVisible(el)) continue;
    const label = labelFor(el);
    addField(el, {
      type: 'richtext', input_type: 'contenteditable', label, selector: cssPath(el), name: el.getAttribute('name') || '',
      id: el.id || '', placeholder: el.getAttribute('data-placeholder') || el.getAttribute('aria-placeholder') || '',
      aria_label: el.getAttribute('aria-label') || '', description: describedBy(el),
      required: isRequired(el, label, null), multiple: false, options: [], visible: true,
    });
  }

  fields.sort((a, b) => {
    const p = a._el.compareDocumentPosition(b._el);
    if (p & Node.DOCUMENT_POSITION_FOLLOWING) return -1;
    if (p & Node.DOCUMENT_POSITION_PRECEDING) return 1;
    return 0;
  });
  fields.forEach(f => { delete f._el; });

  // ===== 5. Nút điều hướng ================================================
  const RE_BACK = /^(back|previous|prev|quay lai|tro lai|truoc)\b/;
  const RE_NEXT = /^(next|continue|proceed|tiep theo|tiep tuc|tiep|ke tiep|siguiente|weiter|suivant)\b/;
  const RE_SUBMIT = /^(submit|send|gui|nop|hoan tat|hoan thanh|finish|complete|done|dang ky|register|sign up|apply|ket thuc|xac nhan|confirm)\b|submit/;
  const buttons = [];
  const seenBtn = new Set();
  for (const b of qsa('button, input[type="submit"], input[type="button"], [role="button"]')) {
    if (!isVisible(b) || b.disabled || b.getAttribute('aria-disabled') === 'true') continue;
    const t = clean(b.innerText || b.value || b.getAttribute('aria-label') || b.textContent || '');
    if (!t || t.length > 40) continue;
    const n = norm(t);
    let kind = null;
    if (RE_BACK.test(n)) kind = 'back';
    else if (RE_NEXT.test(n)) kind = 'next';
    else if (RE_SUBMIT.test(n)) kind = 'submit';
    else if ((b.getAttribute('type') || '').toLowerCase() === 'submit' && !/xoa|clear|reset|cancel|huy/.test(n)) kind = 'submit';
    if (!kind) continue;
    const sel = cssPath(b);
    if (seenBtn.has(sel)) continue;
    seenBtn.add(sel);
    buttons.push({ kind, text: t, selector: sel });
  }

  return { title: document.title || '', url: location.href, fields, buttons };
}
"""


# --------------------------------------------------------------------------- #
# Tiện ích phía Python
# --------------------------------------------------------------------------- #
def slugify(text: str, max_len: int = 48) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    return text[:max_len].strip("_")


_TRAILING_REQUIRED = re.compile(
    r"\s*(?:[\*＊]|required question|câu hỏi bắt buộc|bắt buộc|\(required\)|\(bắt buộc\))\s*$",
    re.IGNORECASE,
)


def clean_label(label: str) -> str:
    prev = None
    label = (label or "").strip()
    while prev != label:           # có thể có nhiều hậu tố: "Họ tên * Required question"
        prev = label
        label = _TRAILING_REQUIRED.sub("", label).strip()
    return label


def detect_platform(url: str) -> str:
    u = urlparse(url)
    host, path = u.netloc.lower(), u.path.lower()
    if host == "forms.gle" or (host.endswith("google.com") and "/forms" in path):
        return "google_forms"
    if host.endswith("typeform.com"):
        return "typeform"
    if host.endswith("forms.office.com") or host.endswith("forms.microsoft.com") or host.endswith("forms.cloud.microsoft"):
        return "ms_forms"
    return "generic"


def assign_keys(fields: list[FormField], used: Optional[set[str]] = None) -> None:
    """Gán `key` duy nhất (slug của label → name → id → field_N)."""
    used = used if used is not None else set()
    for idx, f in enumerate(fields, start=1):
        base = slugify(f.label) or slugify(f.aria_label) or slugify(f.placeholder) \
            or slugify(f.name) or slugify(f.id) or f"field_{idx}"
        key, n = base, 2
        while key in used:
            key = f"{base}_{n}"
            n += 1
        used.add(key)
        f.key = key


def _frame_ignored(url: str) -> bool:
    return (not url) or url == "about:blank" or any(h in url for h in IGNORED_FRAME_HINTS)


async def _evaluate_with_retry(frame, retries: int = 3):
    """Chạy EXTRACT_JS; thử lại nếu trang đang điều hướng (context bị hủy)."""
    last: Optional[Exception] = None
    for _ in range(retries):
        try:
            return await frame.evaluate(EXTRACT_JS)
        except PlaywrightError as exc:
            last = exc
            msg = str(exc)
            if "Execution context was destroyed" in msg or "navigation" in msg.lower():
                await asyncio.sleep(0.6)
                continue
            raise
    raise ScannerError(f"Không thể quét frame (trang liên tục điều hướng): {last}")


async def extract_page(page: Page, page_index: int = 0) -> tuple[str, list[FormField], list[NavButton]]:
    """Quét trang hiện tại (frame chính + iframe). Trả về (title, fields, nav_buttons).

    `FormField.key` ở đây chỉ là tạm — gọi `assign_keys()` sau khi gộp.
    """
    title = ""
    fields: list[FormField] = []
    nav: list[NavButton] = []
    main = page.main_frame

    for frame in page.frames:
        is_main = frame == main
        if not is_main and _frame_ignored(frame.url):
            continue
        try:
            data = await _evaluate_with_retry(frame)
        except PlaywrightError as exc:
            console.print(f"[yellow]⚠ Bỏ qua frame {frame.url[:70]}: {exc}[/]")
            continue
        frame_url = "" if is_main else frame.url
        if is_main:
            title = data.get("title", "")
        for raw in data.get("fields", []):
            try:
                options = [FieldOption(**o) for o in raw.pop("options", [])]
                raw["label"] = clean_label(raw.get("label", ""))
                ff = FormField(key="", options=options, frame_url=frame_url, page_index=page_index, **raw)
            except (ValueError, TypeError) as exc:
                console.print(f"[yellow]⚠ Bỏ qua trường lỗi định dạng: {exc}[/]")
                continue
            fields.append(ff)
        for b in data.get("buttons", []):
            nav.append(NavButton(frame_url=frame_url, **b))
    return title, fields, nav


class FormScanner:
    """Mở URL bằng Playwright, đợi mạng ổn định, quét DOM và dựng `FormSchema`."""

    def __init__(
        self,
        headless: bool = True,
        timeout_ms: int = 45_000,
        settle_ms: int = 1_500,
        channel: Optional[str] = None,
        locale: str = "vi-VN",
        timezone_id: str = "Asia/Ho_Chi_Minh",
        storage_state: Optional[str] = None,
    ) -> None:
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.settle_ms = settle_ms
        self.channel = channel
        self.locale = locale
        self.timezone_id = timezone_id
        self.storage_state = storage_state

    async def scan(self, url: str, out_path: Optional[str | Path] = None) -> FormSchema:
        url = url.strip()
        if not re.match(r"^(https?|file)://", url, re.IGNORECASE):
            raise ScannerError(f"URL không hợp lệ (cần bắt đầu bằng http/https): {url}")

        async with async_playwright() as pw:
            try:
                browser = await launch_browser(pw, headless=self.headless, channel=self.channel)
            except PlaywrightError as exc:
                raise ScannerError(
                    f"Không mở được trình duyệt: {exc}\nHãy chạy: playwright install chromium"
                ) from exc
            context = await new_stealth_context(
                browser, locale=self.locale, timezone_id=self.timezone_id, storage_state=self.storage_state
            )
            page = await context.new_page()
            try:
                await self._open(page, url)
                schema = await self.scan_page(page)
            except Exception:
                await self._screenshot(page, "scan_error")
                raise
            finally:
                await context.close()
                await browser.close()

        if out_path:
            schema.save(out_path)
        return schema

    async def scan_page(self, page: Page) -> FormSchema:
        """Quét trang đang mở thành FormSchema (không điều hướng)."""
        title, fields, nav = await extract_page(page)
        if not fields:
            raise ScannerError(
                "Không tìm thấy trường nhập liệu nào. Có thể form cần đăng nhập, "
                "nằm sau một bước xác minh, hoặc chưa kịp render (thử tăng --settle-ms)."
            )
        assign_keys(fields)

        seen: set[tuple[str, str]] = set()
        unique_nav: list[NavButton] = []
        for b in nav:
            k = (b.kind, b.selector)
            if k not in seen:
                seen.add(k)
                unique_nav.append(b)

        kinds = {b.kind for b in unique_nav}
        hint = "multi-page" if "next" in kinds else ("single-page" if "submit" in kinds else "unknown")
        platform = detect_platform(page.url)
        if platform == "typeform":
            hint = "one-question-per-page"
        return FormSchema(
            url=page.url,
            title=title,
            platform=platform,
            page_count_hint=hint,
            fields=fields,
            navigation=unique_nav,
        )

    # -- nội bộ ---------------------------------------------------------------
    async def _open(self, page: Page, url: str) -> None:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        except PlaywrightTimeoutError as exc:
            raise ScannerError(f"Hết thời gian chờ khi tải {url}") from exc
        except PlaywrightError as exc:
            raise ScannerError(f"Không truy cập được {url}: {exc}") from exc

        try:
            await page.wait_for_load_state("networkidle", timeout=min(self.timeout_ms, 20_000))
        except PlaywrightTimeoutError:
            console.print("[yellow]⚠ Mạng chưa 'networkidle' (trang có polling/analytics) — vẫn tiếp tục quét.[/]")

        try:
            await page.wait_for_selector(CONTROL_SELECTOR, state="attached", timeout=10_000)
        except PlaywrightTimeoutError:
            pass  # có thể control nằm trong iframe; extract_page sẽ quét tất cả frame
        await page.wait_for_timeout(self.settle_ms)

    async def _screenshot(self, page: Page, prefix: str) -> None:
        try:
            SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
            path = SCREENSHOT_DIR / f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}.png"
            await page.screenshot(path=str(path), full_page=True)
            console.print(f"[dim]Đã chụp ảnh lỗi: {path}[/]")
        except Exception:  # noqa: BLE001 - chụp ảnh không được làm mất lỗi gốc
            pass


def render_schema_table(schema: FormSchema) -> Table:
    table = Table(title=f"{schema.title or schema.url}  [{schema.platform}, {schema.page_count_hint}]", show_lines=False)
    for col in ("#", "key", "loại", "nhãn", "bắt buộc", "tùy chọn"):
        table.add_column(col, overflow="fold")
    for i, f in enumerate(schema.fields, start=1):
        opts = ", ".join(o.label for o in f.options[:6]) + (" …" if len(f.options) > 6 else "")
        table.add_row(str(i), f.key, f.type.value, f.label or "[dim](không nhãn)[/]",
                      "[red]*[/]" if f.required else "", opts)
    return table


async def _cli(args: argparse.Namespace) -> int:
    scanner = FormScanner(headless=not args.headed, settle_ms=args.settle_ms, channel=args.channel)
    try:
        schema = await scanner.scan(args.url, args.out)
    except ScannerError as exc:
        console.print(f"[red]✖ {exc}[/]")
        return 1
    console.print(render_schema_table(schema))
    nav = ", ".join(f"{b.kind}:'{b.text}'" for b in schema.navigation) or "(không thấy)"
    console.print(f"Nút điều hướng: {nav}")
    console.print(f"[green]✔ Đã lưu {len(schema.fields)} trường vào {args.out}[/]")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Quét form và xuất form_schema.json")
    ap.add_argument("--url", required=True)
    ap.add_argument("--out", default="form_schema.json")
    ap.add_argument("--headed", action="store_true", help="hiện cửa sổ trình duyệt")
    ap.add_argument("--settle-ms", type=int, default=1500)
    ap.add_argument("--channel", default=None, help="vd: chrome để dùng Google Chrome cài sẵn")
    return asyncio.run(_cli(ap.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
