#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""update.py가 만든 out/cockpit.json을 사이트가 읽는 data/cockpit.json으로 옮긴다.

계산 코드 사본(meta의 type=code 항목)은 저장소에 이미 있으므로 빼고 저장한다.
실행: python -I scripts/export_site_data.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "out", "cockpit.json")
DST = os.path.join(HERE, os.pardir, "data", "cockpit.json")

with open(SRC, encoding="utf-8") as f:
    d = json.load(f)
rows = d.get("rows") or []
if len(rows) < 300:
    sys.exit(f"행이 {len(rows)}개뿐이라 사이트 데이터를 바꾸지 않았어요.")
d["meta"] = [m for m in d.get("meta", []) if m.get("type") != "code"]
os.makedirs(os.path.dirname(DST), exist_ok=True)
with open(DST, "w", encoding="utf-8") as f:
    json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
print("wrote", os.path.normpath(DST), os.path.getsize(DST), "bytes,", len(rows), "rows")
