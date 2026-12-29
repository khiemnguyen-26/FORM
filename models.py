"""Mô hình dữ liệu dùng chung (pydantic) cho AutoFormCLI.

`FormSchema` là nội dung file `form_schema.json`: kết quả quét (fields, navigation)
và kết quả ánh xạ dữ liệu (mapping) do `mapper.py` ghi thêm vào.
"""
from __future__ import annotations

import json
import re
import sys

# Terminal Windows mặc định (cp1252) không in được tiếng Việt → ép UTF-8.
# models.py được mọi module import nên chạy ở đây là đủ.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1


class FieldType(str, Enum):
    TEXT = "text"
    TEXTAREA = "textarea"
    EMAIL = "email"
    TEL = "tel"
    URL = "url"
    NUMBER = "number"
    DATE = "date"
    TIME = "time"
    DATETIME = "datetime"
    FILE = "file"
    RANGE = "range"
    RICHTEXT = "richtext"          # contenteditable / role=textbox
    SELECT = "select"              # <select> chuẩn
    DROPDOWN = "dropdown"          # listbox / combobox tùy biến (ARIA)
    RADIO = "radio"
    CHECKBOX = "checkbox"          # một checkbox đơn (đồng ý điều khoản...)
    CHECKBOX_GROUP = "checkbox_group"


OPTION_TYPES = {
    FieldType.SELECT,
    FieldType.DROPDOWN,
    FieldType.RADIO,
    FieldType.CHECKBOX_GROUP,
}


class FieldOption(BaseModel):
    label: str
    value: str = ""
    selector: str = ""
    checked: bool = False
    is_other: bool = False          # lựa chọn "Khác..." (có ô nhập kèm)


class FormField(BaseModel):
    key: str                        # định danh duy nhất trong schema (slug của label)
    type: FieldType
    label: str
    selector: str                   # CSS selector (tương đối theo frame)
    input_type: str = ""            # giá trị thuộc tính type gốc / "combobox"...
    name: str = ""
    id: str = ""
    placeholder: str = ""
    aria_label: str = ""
    description: str = ""
    required: bool = False
    multiple: bool = False
    options: list[FieldOption] = Field(default_factory=list)
    frame_url: str = ""             # "" = frame chính
    page_index: int = 0             # trang thứ mấy của form nhiều trang
    visible: bool = True

    def has_options(self) -> bool:
        return self.type in OPTION_TYPES

    def match_candidates(self) -> list[tuple[str, float]]:
        """Các chuỗi dùng để so khớp với tên cột, kèm trọng số."""
        out: list[tuple[str, float]] = []
        if self.label:
            out.append((self.label, 1.0))
        if self.aria_label and self.aria_label != self.label:
            out.append((self.aria_label, 0.98))
        if self.placeholder:
            out.append((self.placeholder, 0.9))
        for raw, w in ((self.name, 0.85), (self.id, 0.8)):
            if raw and _meaningful_identifier(raw):
                out.append((raw, w))
        return out


_NOISE_ID = re.compile(
    r"^(entry[\.\-_]?\d+.*|input[\-_]?\d*|field[\-_]?\d+|[a-f0-9\-]{8,}|:r.*|i\d+|\d+)$",
    re.IGNORECASE,
)


def _meaningful_identifier(s: str) -> bool:
    return bool(re.search(r"[A-Za-z]{3,}", s)) and not _NOISE_ID.match(s)


class NavButton(BaseModel):
    kind: Literal["next", "submit", "back"]
    text: str
    selector: str
    frame_url: str = ""


class MappingEntry(BaseModel):
    """Ánh xạ cho một trường: lấy từ cột dữ liệu HOẶC dùng giá trị hằng số."""

    column: Optional[str] = None
    constant: Optional[str] = None
    score: float = 0.0
    suggestion: Optional[str] = None      # cột gần nhất khi chưa đạt ngưỡng
    source: Literal["auto", "llm", "manual", "none"] = "none"


class FormSchema(BaseModel):
    version: int = SCHEMA_VERSION
    url: str
    title: str = ""
    platform: str = "generic"       # generic | google_forms | typeform | ms_forms
    scanned_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    page_count_hint: str = ""       # ví dụ: "multi-page" khi thấy nút Next
    fields: list[FormField] = Field(default_factory=list)
    navigation: list[NavButton] = Field(default_factory=list)
    mapping: dict[str, MappingEntry] = Field(default_factory=dict)

    def field_by_key(self, key: str) -> Optional[FormField]:
        return next((f for f in self.fields if f.key == key), None)

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(self.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return p

    @classmethod
    def load(cls, path: str | Path) -> "FormSchema":
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Không tìm thấy file schema: {p}")
        try:
            return cls.model_validate_json(p.read_text(encoding="utf-8"))
        except ValueError as exc:  # pydantic.ValidationError kế thừa ValueError
            raise ValueError(f"File schema không hợp lệ ({p}): {exc}") from exc
