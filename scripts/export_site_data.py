#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""update.py가 만든 out/cockpit.json을 사이트가 읽는 data/cockpit.json으로 옮긴다.

- 계산 코드 사본(meta의 type=code 항목)은 저장소에 이미 있으므로 빼고 저장한다.
- FRED를 못 받은 날은 거시 지표(macro)와 국면(quad) 행을 지난번 사이트 데이터의 값으로 채우고,
  수집 오류 문구를 한 줄로 줄인다. 채운 행은 메모 끝에 그 사실을 적는다.
실행: python -I scripts/export_site_data.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "out", "cockpit.json")
DST = os.path.join(HERE, os.pardir, "data", "cockpit.json")
OLD_NOTE = "지난번 값"

with open(SRC, encoding="utf-8") as f:
    d = json.load(f)
rows = d.get("rows") or []
if len(rows) < 300:
    sys.exit(f"행이 {len(rows)}개뿐이라 사이트 데이터를 바꾸지 않았어요.")

try:
    with open(DST, encoding="utf-8") as f:
        prev = {r["id"]: r for r in json.load(f).get("rows", [])}
except (FileNotFoundError, ValueError):
    prev = {}


def carried(r):
    r = dict(r)
    note = r.get("note") or ""
    if OLD_NOTE not in note:
        r["note"] = f"{note} ({OLD_NOTE})" if note else OLD_NOTE
    return r


kept = []
for i, r in enumerate(rows):
    old = prev.get(r["id"])
    if r.get("kind") == "macro" and r.get("status") == "error" and old and old.get("status") != "error":
        rows[i] = carried(old)
        kept.append(r["id"])
if not any(r.get("kind") == "quad" for r in rows) and prev.get("quad"):
    rows.append(carried(prev["quad"]))
    kept.append("quad")

meta = [m for m in d.get("meta", []) if m.get("type") != "code"]
for m in meta:
    if m.get("label") == "수집 오류" and m.get("value") not in (None, "", "없음"):
        errs = [e for e in m["value"].split("; ") if e]
        macro = [e for e in errs if e.startswith(("거시 ", "FRED "))]
        names = [e.split(":", 1)[0].split(" ", 1)[1] for e in macro]
        errs = [e for e in errs if e not in macro and not (e.startswith("국면:") and "quad" in kept)]
        if names:
            errs.insert(0, "거시 지표 " + ", ".join(names) + (" (지난번 값으로 표시)" if kept else ""))
        m["value"] = "; ".join(errs) or "없음"

d["rows"] = rows
d["meta"] = meta
os.makedirs(os.path.dirname(DST), exist_ok=True)
with open(DST, "w", encoding="utf-8") as f:
    json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
print("wrote", os.path.normpath(DST), os.path.getsize(DST), "bytes,", len(rows), "rows",
      f"(지난번 값으로 채운 행: {', '.join(kept)})" if kept else "")
