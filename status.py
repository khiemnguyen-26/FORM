"""Xem nhanh trạng thái các dòng từ file state: python status.py [state.json]"""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

path = Path(sys.argv[1] if len(sys.argv) > 1 else "state.json")
if not path.exists():
    print(f"Chưa có file trạng thái: {path} (chưa chạy lần nào).")
    sys.exit(0)

data = json.loads(path.read_text(encoding="utf-8"))
rows = data.get("rows", {})
counts = {"SUCCESS": 0, "FAILED": 0, "PENDING": 0}
for r in rows.values():
    counts[r.get("status", "PENDING")] = counts.get(r.get("status", "PENDING"), 0) + 1

print(f"File: {path}")
print(f"Form: {data.get('meta', {}).get('url', '?')}")
print(f"Thành công: {counts['SUCCESS']}   Thất bại: {counts['FAILED']}   Chờ: {counts['PENDING']}")
for idx in sorted(rows, key=int):
    r = rows[idx]
    if r.get("status") == "FAILED":
        print(f"  Dòng {idx}: {r.get('error', '')}  [{r.get('screenshot', '')}]")
