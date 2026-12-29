"""Smart Data Mapper.

* Đọc dữ liệu .csv / .json / .xlsx và kiểm tra bằng pydantic.
* Tự động ghép cột dữ liệu ↔ trường form bằng rapidfuzz + từ đồng nghĩa (vi/en)
  + đối chiếu giá trị mẫu với danh sách option.
* Cho phép chỉnh/xác nhận ánh xạ ngay trên Terminal (rich), rồi lưu vào schema.
* Hook LLM tùy chọn cho các form phức tạp.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Callable, Optional

import pandas as pd
from pydantic import BaseModel, field_validator, model_validator
from rapidfuzz import fuzz
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

from models import FieldOption, FieldType, FormField, FormSchema, MappingEntry

console = Console()

OPTION_MATCH_THRESHOLD = 80.0
DEFAULT_THRESHOLD = 60.0
MULTI_SPLIT = re.compile(r"\s*[;|\n]\s*|\s*,\s*(?=\S)")


class DataLoadError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# 1. Đọc & kiểm tra dữ liệu
# --------------------------------------------------------------------------- #
class DataTable(BaseModel):
    columns: list[str]
    rows: list[dict[str, str]]
    source: str = ""

    @field_validator("columns")
    @classmethod
    def _columns_ok(cls, cols: list[str]) -> list[str]:
        if not cols:
            raise ValueError("File dữ liệu không có cột nào")
        if any(not c.strip() for c in cols):
            raise ValueError("Có cột không có tên (header trống)")
        dup = {c for c in cols if cols.count(c) > 1}
        if dup:
            raise ValueError(f"Tên cột bị trùng: {sorted(dup)}")
        return cols

    @model_validator(mode="after")
    def _rows_ok(self) -> "DataTable":
        if not self.rows:
            raise ValueError("File dữ liệu không có dòng nào")
        return self


def _read_csv(path: Path) -> pd.DataFrame:
    last: Optional[Exception] = None
    for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1258", "cp1252", "latin-1"):
        try:
            return pd.read_csv(path, dtype=str, keep_default_na=False, encoding=enc, sep=None, engine="python")
        except (UnicodeError, pd.errors.ParserError) as exc:
            last = exc
    raise DataLoadError(f"Không đọc được CSV {path}: {last}")


def _read_json(path: Path) -> pd.DataFrame:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise DataLoadError(f"JSON không hợp lệ ({path}): {exc}") from exc
    if isinstance(raw, dict):
        for k in ("rows", "data", "records", "items"):
            if isinstance(raw.get(k), list):
                raw = raw[k]
                break
        else:
            # dạng {"cột": [giá trị...]} hoặc một bản ghi đơn
            raw = raw if all(isinstance(v, list) for v in raw.values()) else [raw]
    if not isinstance(raw, (list, dict)):
        raise DataLoadError("JSON phải là danh sách bản ghi hoặc object chứa 'data'/'rows'")
    df = pd.json_normalize(raw) if isinstance(raw, list) else pd.DataFrame(raw)
    return df.astype(object).where(df.notna(), "").astype(str)


def _read_xlsx(path: Path, sheet: Optional[str]) -> pd.DataFrame:
    try:
        df = pd.read_excel(path, sheet_name=sheet or 0, dtype=str, keep_default_na=False, engine="openpyxl")
    except ValueError as exc:
        raise DataLoadError(f"Không đọc được sheet '{sheet}' trong {path}: {exc}") from exc
    return df


def load_data(path: str | Path, sheet: Optional[str] = None) -> DataTable:
    p = Path(path)
    if not p.exists():
        raise DataLoadError(f"Không tìm thấy file dữ liệu: {p}")
    ext = p.suffix.lower()
    if ext in (".csv", ".tsv", ".txt"):
        df = _read_csv(p)
    elif ext == ".json":
        df = _read_json(p)
    elif ext in (".xlsx", ".xlsm", ".xls"):
        df = _read_xlsx(p, sheet)
    else:
        raise DataLoadError(f"Định dạng không hỗ trợ: {ext} (dùng .csv, .json hoặc .xlsx)")

    df.columns = [str(c).strip() for c in df.columns]
    # bỏ cột rác "Unnamed: n" hoàn toàn rỗng và cột trạng thái do chính tool ghi
    keep = []
    for c in df.columns:
        if c.startswith("_autoform"):
            continue
        if c.lower().startswith("unnamed:") and (df[c].astype(str).str.strip() == "").all():
            continue
        keep.append(c)
    df = df[keep]
    df = df.apply(lambda col: col.astype(str).str.strip())
    df = df[~(df == "").all(axis=1)]                      # bỏ dòng trống hoàn toàn
    try:
        return DataTable(columns=list(df.columns), rows=df.to_dict(orient="records"), source=str(p))
    except ValueError as exc:
        raise DataLoadError(f"Dữ liệu không hợp lệ: {exc}") from exc


# --------------------------------------------------------------------------- #
# 2. Chuẩn hóa chuỗi & từ đồng nghĩa
# --------------------------------------------------------------------------- #
def normalize(text: str) -> str:
    text = (text or "").replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-zA-Z0-9]+", " ", text).lower()
    return re.sub(r"\s+", " ", text).strip()


# Cụm 1 từ chỉ khớp khi TOÀN BỘ chuỗi bằng cụm đó (tránh "ten cong ty" ≠ "ho ten").
_SYNONYMS: dict[str, list[str]] = {
    "fullname": ["ho ten", "ho va ten", "full name", "fullname", "your name", "ten day du", "name", "ten", "hoten", "nguoi dang ky"],
    "firstname": ["first name", "firstname", "given name", "ten goi"],
    "lastname": ["last name", "lastname", "surname", "family name", "ho dem", "ho"],
    "email": ["email", "e mail", "mail", "dia chi email", "thu dien tu", "gmail"],
    "phone": ["so dien thoai", "dien thoai", "sdt", "sodienthoai", "phone", "phone number", "mobile", "tel", "telephone", "so di dong", "zalo"],
    "address": ["dia chi", "address", "noi o", "dia chi thuong tru", "dia chi lien he"],
    "dob": ["ngay sinh", "dob", "birthday", "date of birth", "birth date", "ngay thang nam sinh", "sinh nhat"],
    "gender": ["gioi tinh", "gender", "sex", "phai"],
    "age": ["tuoi", "age", "do tuoi"],
    "city": ["thanh pho", "city", "tinh thanh pho", "tinh thanh"],
    "province": ["tinh", "province", "state"],
    "district": ["quan huyen", "quan", "huyen", "district"],
    "ward": ["phuong xa", "phuong", "xa", "ward"],
    "country": ["quoc gia", "country", "quoc tich", "nationality"],
    "company": ["cong ty", "company", "organization", "organisation", "don vi", "to chuc", "ten cong ty"],
    "job": ["nghe nghiep", "job", "occupation", "chuc vu", "position", "job title", "cong viec"],
    "idcard": ["cmnd", "cccd", "can cuoc cong dan", "so can cuoc", "chung minh nhan dan", "id card", "passport", "ho chieu"],
    "school": ["truong", "school", "university", "truong dai hoc", "dai hoc"],
    "student_id": ["mssv", "msv", "ma so sinh vien", "ma sinh vien", "student id", "student code"],
    "class": ["lop", "class"],
    "note": ["ghi chu", "note", "notes", "y kien", "feedback", "comment", "comments", "loi nhan", "message", "gop y", "nhan xet"],
    "zipcode": ["ma buu dien", "zip", "zipcode", "postal code", "zip code"],
    "website": ["website", "web", "trang web", "url", "link"],
    "facebook": ["facebook", "fb", "link facebook"],
}


def _build_synonym_index() -> list[tuple[str, tuple[str, ...]]]:
    out: list[tuple[str, tuple[str, ...]]] = []
    for tag, phrases in _SYNONYMS.items():
        for ph in phrases:
            out.append((tag, tuple(normalize(ph).split())))
    return out


_SYN_INDEX = _build_synonym_index()


def _contains_seq(tokens: list[str], seq: tuple[str, ...]) -> bool:
    n = len(seq)
    return any(tuple(tokens[i : i + n]) == seq for i in range(len(tokens) - n + 1))


def semantic_tags(text: str) -> set[str]:
    norm = normalize(text)
    tokens = norm.split()
    tags: set[str] = set()
    for tag, seq in _SYN_INDEX:
        if len(seq) == 1:
            if tokens == list(seq):
                tags.add(tag)
        elif _contains_seq(tokens, seq):
            tags.add(tag)
    # "ten cong ty" -> company, không phải fullname
    if "company" in tags and "fullname" in tags:
        tags.discard("fullname")
    if "firstname" in tags or "lastname" in tags:
        tags.discard("fullname")
    return tags


_TYPE_TAGS = {FieldType.EMAIL: "email", FieldType.TEL: "phone"}


# --------------------------------------------------------------------------- #
# 3. So khớp option (dùng chung với filler.py)
# --------------------------------------------------------------------------- #
def match_option(value: str, options: list[FieldOption], threshold: float = OPTION_MATCH_THRESHOLD) -> tuple[Optional[FieldOption], float]:
    """Tìm option khớp nhất với `value` (khớp chính xác → chứa → fuzzy)."""
    v = normalize(value)
    if not v or not options:
        return None, 0.0
    best: tuple[Optional[FieldOption], float] = (None, 0.0)
    for opt in options:
        for cand in (opt.label, opt.value):
            c = normalize(cand)
            if not c:
                continue
            if c == v:
                return opt, 100.0
            score = max(fuzz.WRatio(v, c), fuzz.token_set_ratio(v, c) * 0.95)
            if len(v) >= 3 and (re.search(rf"\b{re.escape(v)}\b", c) or re.search(rf"\b{re.escape(c)}\b", v)):
                score = max(score, 88.0)
            if score > best[1]:
                best = (opt, score)
    return (best[0], best[1]) if best[1] >= threshold else (None, best[1])


def split_multi(value: str) -> list[str]:
    return [p.strip() for p in MULTI_SPLIT.split(value or "") if p.strip()]


# --------------------------------------------------------------------------- #
# 4. Ánh xạ tự động
# --------------------------------------------------------------------------- #
def _text_score(field: FormField, column: str) -> float:
    col_norm = normalize(column)
    if not col_norm:
        return 0.0
    col_tags = semantic_tags(column)
    best = 0.0
    for cand, weight in field.match_candidates():
        cn = normalize(cand)
        if not cn:
            continue
        base = max(
            fuzz.WRatio(cn, col_norm),
            fuzz.token_set_ratio(cn, col_norm),
            fuzz.token_sort_ratio(cn, col_norm),
        )
        f_tags = semantic_tags(cand)
        if field.type in _TYPE_TAGS:
            f_tags = f_tags | {_TYPE_TAGS[field.type]}
        if f_tags & col_tags:
            base = max(base, 95.0)
        elif f_tags and col_tags:
            base = min(base, 50.0)           # xung đột ngữ nghĩa (email ≠ điện thoại)
        best = max(best, base * weight)
    return best


score_field_column = _text_score   # API công khai cho filler.py


def _value_bonus(field: FormField, samples: list[str]) -> float:
    """+điểm nếu phần lớn giá trị mẫu của cột khớp với option của trường."""
    if not field.has_options() or len(field.options) < 2:
        return 0.0
    vals = [s for s in samples if s]
    if not vals:
        return 0.0
    hits = 0
    for s in vals:
        parts = split_multi(s) if field.type == FieldType.CHECKBOX_GROUP else [s]
        if parts and all(match_option(p, field.options)[0] for p in parts):
            hits += 1
    ratio = hits / len(vals)
    return 25.0 * ratio if ratio >= 0.8 else 0.0


def auto_map(
    schema: FormSchema,
    table: DataTable,
    threshold: float = DEFAULT_THRESHOLD,
) -> dict[str, MappingEntry]:
    """Ghép tham lam theo điểm giảm dần, mỗi cột chỉ gán cho một trường."""
    samples = {c: [r.get(c, "") for r in table.rows[:50]] for c in table.columns}
    scored: list[tuple[float, int, str]] = []
    best_any: dict[str, tuple[float, str]] = {}
    for fi, f in enumerate(schema.fields):
        for col in table.columns:
            s = min(100.0, _text_score(f, col) + _value_bonus(f, samples[col]))
            scored.append((s, fi, col))
            if s > best_any.get(f.key, (-1.0, ""))[0]:
                best_any[f.key] = (s, col)

    scored.sort(key=lambda t: (-t[0], t[1]))
    taken_cols: set[str] = set()
    result: dict[str, MappingEntry] = {}
    for s, fi, col in scored:
        key = schema.fields[fi].key
        if key in result or col in taken_cols or s < threshold:
            continue
        result[key] = MappingEntry(column=col, score=round(s, 1), source="auto")
        taken_cols.add(col)

    for f in schema.fields:
        if f.key not in result:
            sc, col = best_any.get(f.key, (0.0, None))
            result[f.key] = MappingEntry(column=None, score=round(max(sc, 0.0), 1),
                                         suggestion=col if sc >= 30 else None, source="none")
    return result


# --------------------------------------------------------------------------- #
# 5. Hook LLM (tùy chọn)
# --------------------------------------------------------------------------- #
# hook(fields_info, columns, sample_row) -> {field_key: column | None}
LLMHook = Callable[[list[dict], list[str], dict[str, str]], dict[str, Optional[str]]]


class AnthropicLLMHook:
    """Gọi Claude để ghép các trường còn lại. Cần `pip install anthropic` + ANTHROPIC_API_KEY.

    Mặc định KHÔNG gửi giá trị dữ liệu thật (chỉ tên cột). Bật `send_samples=True` để gửi dòng mẫu.
    """

    def __init__(self, model: str = "claude-haiku-5-5", send_samples: bool = False) -> None:
        self.model = model
        self.send_samples = send_samples

    def __call__(self, fields: list[dict], columns: list[str], sample_row: dict[str, str]) -> dict[str, Optional[str]]:
        try:
            import anthropic  # type: ignore
        except ImportError as exc:
            raise RuntimeError("Thiếu thư viện: pip install anthropic") from exc
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("Chưa đặt biến môi trường ANTHROPIC_API_KEY")
        payload = {"form_fields": fields, "data_columns": columns}
        if self.send_samples:
            payload["sample_row"] = sample_row
        prompt = (
            "Ghép mỗi trường form với đúng MỘT cột dữ liệu phù hợp nhất (hoặc null nếu không có). "
            "Mỗi cột chỉ dùng tối đa một lần. Chỉ trả về JSON dạng {\"field_key\": \"ten_cot\"|null}.\n\n"
            + json.dumps(payload, ensure_ascii=False)
        )
        client = anthropic.Anthropic()
        msg = client.messages.create(model=self.model, max_tokens=1024, messages=[{"role": "user", "content": prompt}])
        raw = "".join(getattr(b, "text", "") for b in msg.content)
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            raise RuntimeError(f"LLM trả về dữ liệu không phải JSON: {raw[:200]}")
        data = json.loads(m.group(0))
        return {k: (v if isinstance(v, str) else None) for k, v in data.items()}


def apply_llm_hook(
    schema: FormSchema,
    table: DataTable,
    mapping: dict[str, MappingEntry],
    hook: LLMHook,
) -> int:
    """Chạy hook cho các trường chưa ghép được. Trả về số trường được bổ sung."""
    unresolved = [f for f in schema.fields if mapping[f.key].column is None and mapping[f.key].constant is None]
    if not unresolved:
        return 0
    free_cols = [c for c in table.columns if c not in {e.column for e in mapping.values() if e.column}]
    infos = [{"key": f.key, "label": f.label, "type": f.type.value, "placeholder": f.placeholder,
              "options": [o.label for o in f.options[:20]]} for f in unresolved]
    try:
        answer = hook(infos, free_cols, table.rows[0])
    except Exception as exc:  # noqa: BLE001 - hook do người dùng cung cấp
        console.print(f"[yellow]⚠ Hook LLM lỗi, bỏ qua: {exc}[/]")
        return 0
    added = 0
    for key, col in answer.items():
        if key in mapping and col in free_cols and mapping[key].column is None:
            mapping[key] = MappingEntry(column=col, score=mapping[key].score, source="llm")
            free_cols.remove(col)
            added += 1
    return added


# --------------------------------------------------------------------------- #
# 6. Kiểm tra dữ liệu theo ánh xạ
# --------------------------------------------------------------------------- #
class Issue(BaseModel):
    severity: str            # "error" | "warning"
    row: int                 # 0 = cấu hình chung, >=1 = số dòng dữ liệu
    field_key: str
    message: str


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def resolve_value(entry: MappingEntry, row: dict[str, str]) -> str:
    if entry.constant is not None:
        return entry.constant
    if entry.column:
        return row.get(entry.column, "")
    return ""


def resolve_row(schema: FormSchema, row: dict[str, str]) -> dict[str, str]:
    """{field_key: giá trị} cho một dòng dữ liệu (filler.py dùng hàm này)."""
    return {f.key: resolve_value(schema.mapping.get(f.key, MappingEntry()), row) for f in schema.fields}


def validate_mapping(schema: FormSchema, table: DataTable, max_issues: int = 200) -> list[Issue]:
    issues: list[Issue] = []

    def add(sev: str, row: int, key: str, msg: str) -> None:
        if len(issues) < max_issues:
            issues.append(Issue(severity=sev, row=row, field_key=key, message=msg))

    for f in schema.fields:
        entry = schema.mapping.get(f.key, MappingEntry())
        mapped = entry.column is not None or entry.constant is not None
        if not mapped:
            if f.required:
                add("error", 0, f.key, f"Trường bắt buộc '{f.label}' chưa có cột/giá trị")
            continue
        for i, row in enumerate(table.rows, start=1):
            v = resolve_value(entry, row).strip()
            if not v:
                if f.required:
                    add("error", i, f.key, f"'{f.label}' bắt buộc nhưng dữ liệu rỗng")
                continue
            t = f.type
            if t == FieldType.EMAIL and not _EMAIL_RE.match(v):
                add("warning", i, f.key, f"Email có vẻ sai: {v!r}")
            elif t == FieldType.TEL and not 8 <= len(re.sub(r"\D", "", v)) <= 15:
                add("warning", i, f.key, f"Số điện thoại có vẻ sai: {v!r}")
            elif t == FieldType.NUMBER:
                try:
                    float(v.replace(",", "."))
                except ValueError:
                    add("warning", i, f.key, f"Không phải số: {v!r}")
            elif t in (FieldType.DATE, FieldType.DATETIME):
                if pd.isna(pd.to_datetime(v, errors="coerce", dayfirst=True)):
                    add("warning", i, f.key, f"Không đọc được ngày: {v!r}")
            elif t in (FieldType.SELECT, FieldType.DROPDOWN, FieldType.RADIO) and f.options:
                if not match_option(v, f.options)[0]:
                    add("warning", i, f.key, f"{v!r} không khớp lựa chọn nào của '{f.label}'")
            elif t == FieldType.CHECKBOX_GROUP and f.options:
                bad = [p for p in split_multi(v) if not match_option(p, f.options)[0]]
                if bad:
                    add("warning", i, f.key, f"Không khớp lựa chọn: {bad}")
    return issues


# --------------------------------------------------------------------------- #
# 7. Giao diện Terminal
# --------------------------------------------------------------------------- #
def _mapping_table(schema: FormSchema, table: DataTable) -> Table:
    t = Table(title=f"Ánh xạ: {len(schema.fields)} trường ↔ {len(table.columns)} cột", show_lines=False)
    t.add_column("#", justify="right")
    t.add_column("Trường form (nhãn)", overflow="fold")
    t.add_column("Loại")
    t.add_column("BB", justify="center")
    t.add_column("Cột / giá trị", overflow="fold")
    t.add_column("Điểm", justify="right")
    t.add_column("Mẫu (dòng 1)", overflow="fold")
    for i, f in enumerate(schema.fields, start=1):
        e = schema.mapping.get(f.key, MappingEntry())
        if e.constant is not None:
            target, color = f"= {e.constant}", "cyan"
        elif e.column:
            target = e.column
            color = "green" if e.score >= 80 or e.source == "manual" else "yellow"
        else:
            target = f"[dim](chưa ghép; gợi ý: {e.suggestion})[/]" if e.suggestion else "[dim](chưa ghép)[/]"
            color = "red" if f.required else "dim"
        sample = resolve_value(e, table.rows[0])[:30] if (e.column or e.constant is not None) else ""
        t.add_row(str(i), f.label or f.key, f.type.value, "[red]*[/]" if f.required else "",
                  f"[{color}]{target}[/]", f"{e.score:.0f}" if e.column else "", sample)
    return t


def _issues_table(issues: list[Issue], schema: FormSchema) -> Table:
    t = Table(title=f"Kiểm tra dữ liệu: {sum(i.severity == 'error' for i in issues)} lỗi, "
                    f"{sum(i.severity == 'warning' for i in issues)} cảnh báo")
    t.add_column("Mức"); t.add_column("Dòng", justify="right"); t.add_column("Trường"); t.add_column("Nội dung", overflow="fold")
    for i in issues[:40]:
        color = "red" if i.severity == "error" else "yellow"
        t.add_row(f"[{color}]{i.severity}[/]", str(i.row) if i.row else "-", i.field_key, i.message)
    if len(issues) > 40:
        t.add_row("", "", "", f"… và {len(issues) - 40} mục khác")
    return t


def _edit_one(schema: FormSchema, table: DataTable, index: int) -> None:
    f = schema.fields[index]
    e = schema.mapping.get(f.key, MappingEntry())
    cols = Table(title=f"Chọn nguồn dữ liệu cho: {f.label or f.key}")
    cols.add_column("#", justify="right"); cols.add_column("Cột"); cols.add_column("Mẫu", overflow="fold")
    for n, c in enumerate(table.columns, start=1):
        cols.add_row(str(n), c, table.rows[0].get(c, "")[:40])
    console.print(cols)
    if f.options:
        console.print("[dim]Tùy chọn của trường: " + " | ".join(o.label for o in f.options[:12]) + "[/]")
    ans = Prompt.ask("Số cột | [bold]0[/]=bỏ ghép | [bold]=giá trị[/] (hằng số) | Enter=hủy", default="", show_default=False).strip()
    if not ans:
        return
    if ans.startswith("="):
        schema.mapping[f.key] = MappingEntry(constant=ans[1:].strip(), score=100, source="manual")
    elif ans == "0":
        schema.mapping[f.key] = MappingEntry(source="none")
    elif ans.isdigit() and 1 <= int(ans) <= len(table.columns):
        col = table.columns[int(ans) - 1]
        for k, other in schema.mapping.items():          # mỗi cột chỉ gán một trường
            if k != f.key and other.column == col:
                schema.mapping[k] = MappingEntry(source="none")
        schema.mapping[f.key] = MappingEntry(column=col, score=100, source="manual")
    else:
        console.print("[red]Lựa chọn không hợp lệ.[/]")
    _ = e


def interactive_edit(schema: FormSchema, table: DataTable, threshold: float, llm_hook: Optional[LLMHook]) -> bool:
    """Vòng lặp chỉnh ánh xạ. Trả về True nếu người dùng chọn lưu."""
    while True:
        console.print(_mapping_table(schema, table))
        console.print(Panel(
            "[bold]<số>[/] sửa trường · [bold]a[/] tự ghép lại · [bold]l[/] nhờ LLM ghép phần còn thiếu · "
            "[bold]v[/] kiểm tra dữ liệu · [bold]s[/] lưu & thoát · [bold]q[/] thoát không lưu",
            border_style="blue"))
        cmd = Prompt.ask("Lệnh", default="s").strip().lower()
        if cmd == "s":
            missing = [f for f in schema.fields if f.required and schema.mapping[f.key].column is None
                       and schema.mapping[f.key].constant is None]
            if missing:
                names = ", ".join(f.label or f.key for f in missing)
                if Prompt.ask(f"[red]Còn {len(missing)} trường bắt buộc chưa ghép ({names}). Vẫn lưu?[/]",
                              choices=["y", "n"], default="n") != "y":
                    continue
            return True
        if cmd == "q":
            return False
        if cmd == "a":
            schema.mapping = auto_map(schema, table, threshold)
        elif cmd == "l":
            if llm_hook is None:
                console.print("[yellow]Chưa cấu hình hook LLM (chạy với --llm).[/]")
            else:
                n = apply_llm_hook(schema, table, schema.mapping, llm_hook)
                console.print(f"[green]LLM đã ghép thêm {n} trường.[/]")
        elif cmd == "v":
            issues = validate_mapping(schema, table)
            console.print(_issues_table(issues, schema) if issues else "[green]✔ Không phát hiện vấn đề.[/]")
        elif cmd.isdigit() and 1 <= int(cmd) <= len(schema.fields):
            _edit_one(schema, table, int(cmd) - 1)
        else:
            console.print("[red]Lệnh không hợp lệ.[/]")


def run_mapping(
    schema_path: str | Path,
    data_path: str | Path,
    sheet: Optional[str] = None,
    threshold: float = DEFAULT_THRESHOLD,
    interactive: bool = True,
    llm_hook: Optional[LLMHook] = None,
) -> FormSchema:
    """Đọc schema + dữ liệu, tự ghép, (tùy chọn) cho chỉnh tay, rồi ghi mapping vào schema."""
    schema = FormSchema.load(schema_path)
    table = load_data(data_path, sheet)
    console.print(f"[dim]Dữ liệu: {len(table.rows)} dòng, cột: {', '.join(table.columns)}[/]")

    # giữ lại ánh xạ thủ công cũ nếu cột vẫn còn trong dữ liệu
    previous = {k: e for k, e in schema.mapping.items()
                if (e.constant is not None or (e.column in table.columns)) and e.source == "manual"}
    schema.mapping = auto_map(schema, table, threshold)
    for k, e in previous.items():
        if schema.field_by_key(k):
            schema.mapping[k] = e
    if llm_hook:
        n = apply_llm_hook(schema, table, schema.mapping, llm_hook)
        console.print(f"[dim]LLM bổ sung {n} trường.[/]")

    if interactive:
        if not interactive_edit(schema, table, threshold, llm_hook):
            console.print("[yellow]Đã thoát, không lưu thay đổi.[/]")
            return schema
    else:
        console.print(_mapping_table(schema, table))
        issues = validate_mapping(schema, table)
        if issues:
            console.print(_issues_table(issues, schema))

    schema.save(schema_path)
    console.print(f"[green]✔ Đã lưu ánh xạ vào {schema_path}[/]")
    return schema


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Ghép cột dữ liệu với trường form")
    ap.add_argument("--schema", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--sheet", default=None)
    ap.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    ap.add_argument("--yes", action="store_true", help="không hỏi, nhận kết quả tự ghép")
    ap.add_argument("--llm", action="store_true", help="dùng hook Claude để ghép trường còn thiếu")
    a = ap.parse_args(argv)
    try:
        run_mapping(a.schema, a.data, a.sheet, a.threshold, interactive=not a.yes,
                    llm_hook=AnthropicLLMHook() if a.llm else None)
    except (DataLoadError, FileNotFoundError, ValueError) as exc:
        console.print(f"[red]✖ {exc}[/]")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
