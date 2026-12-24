#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 거품 경고등: 공개 데이터로 경고등 10개, 단계, 급락 확률, 거시 지표를 계산해 cockpit.json을 만든다.

실행: python -I update.py
  이 파일이 있는 폴더의 settings.json(수동 값), state.json(기록), out/cockpit.json(결과)을 쓴다.
입력: Yahoo Finance 일별 종가, SEC XBRL(엔비디아), Vast.ai H100 임대료(매일 기록),
      OpenRouter 주간 토큰, 대만 MOPS 월매출(TSMC, 홍하이).
      거시 지표는 원래 발표 기관의 공개 파일(미 재무부, Cboe, 시카고 연은, 연준 H.10, 노동부,
      노동통계국, 경제분석국, 애틀랜타 연은)에서 받고, 하이일드 스프레드만 FRED에서 받는다.
출력: {"rows": [...], "meta": [...]} 한 파일. 행마다 kind(light, macro, quad, summary, hazard,
      param, group, hist, log)가 있다.
투자 자문이 아닌 참고용 계산이다.
"""
import collections
import concurrent.futures as cf
import csv
import datetime as dt
import html
import io
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state.json")
SETTINGS = os.path.join(HERE, "settings.json")
OUT = os.path.join(HERE, "out", "cockpit.json")

UA_WEB = {"User-Agent": "Mozilla/5.0"}
UA_SEC = {"User-Agent": "RiskDashboard research script"}
TODAY = dt.date.today()
T0 = time.time()


def log(msg):
    print(f"[{time.time() - T0:6.1f}s] {msg}", file=sys.stderr, flush=True)
KST = dt.timezone(dt.timedelta(hours=9))

COMPLEX = ["CRM", "NOW", "ADBE", "MSFT", "META", "NBIS", "GOOGL", "AMZN", "ORCL", "CRWV",
           "NVDA", "AMD", "MRVL", "ANET", "AVGO", "SMCI", "TSM", "MU", "000660.KS", "ASX",
           "ASML", "AMAT", "LRCX", "ETN", "VRT", "EQIX", "DLR", "CEG", "VST", "GEV",
           "ARCC", "9984.T", "OWL", "APO", "BX"]
CASH4 = ["MSFT", "GOOGL", "AMZN", "META"]
NEO = ["CRWV", "NBIS", "IREN"]
BDC = ["ARCC", "OBDC", "FSK", "BXSL"]
EXTRA = ["SPY", "HYG", "^N225", "IREN", "OBDC", "FSK", "BXSL"]
GROUPS = [
    ("grp_cash4", "현금 여력 4사", CASH4),
    ("grp_orcl", "오라클", ["ORCL"]),
    ("grp_neo", "네오클라우드", NEO),
    ("grp_mem", "메모리", ["MU", "000660.KS"]),
    ("grp_power", "전력·설비", ["CEG", "VST", "GEV", "ETN", "VRT"]),
    ("grp_silicon", "반도체", ["NVDA", "AMD", "AVGO", "MRVL", "TSM", "ASML", "AMAT", "LRCX"]),
    ("grp_complex", "AI 관련 35종목", COMPLEX),
]
NAMES_KO = {"AMZN": "아마존", "GOOGL": "구글", "META": "메타", "ORCL": "오라클", "CRWV": "코어위브",
            "NVDA": "엔비디아", "MSFT": "마이크로소프트", "NBIS": "네비우스", "IREN": "아이렌"}

TIERS = {"plumbing": ("자금 배관", 0.15), "unit": ("단위 경제", 0.20), "market": ("시장", 0.25)}
LIGHTS = [("T1", "plumbing", "AI 기업 신용 압박", "대체 지표"),
          ("T2", "plumbing", "사모신용 압박", "대체 지표"),
          ("T3", "plumbing", "AI 연구소 자금줄 압박", "대체 지표"),
          ("T4", "plumbing", "엔비디아 매출채권", "원본 방식"),
          ("U6", "unit", "GPU 임대료", "대체 지표"),
          ("U7", "unit", "GPU 선물 곡선", "원본도 대기"),
          ("U8", "unit", "AI 토큰 지출", "대체 지표"),
          ("U9", "unit", "아시아 AI 하드웨어", "일부 원본"),
          ("M10", "market", "우량·고위험 격차", "원본 방식"),
          ("M12", "market", "추세 붕괴 확산", "대체 지표")]
STATUS_KO = {"firing": "점등", "watch": "주의", "quiet": "정상", "pending": "대기", "error": "오류"}
STAGES = [(0, "잠복", "점등된 경고등 없음 (주의는 있을 수 있음)"),
          (1, "균열", "한 영역에서 점등"),
          (2, "확산", "두 영역 이상에서 3개 이상 점등"),
          (3, "전이", "세 영역 모두에서 점등"),
          (4, "붕괴", "추세 붕괴(M12)와 우량·고위험 격차(M10)가 함께 점등")]
HORIZONS = [("trade", "3주", 15, 0.5, 1.5), ("trend", "3개월", 63, 1.0, 1.0), ("tail", "12개월", 252, 1.5, 0.5)]
SIM_MONTHS = range(1, 13)       # 확률 시뮬레이터: 기간 1~12개월(한 달 = 21거래일)
SIM_DROPS = range(10, 51)       # 확률 시뮬레이터: 하락 폭 10~50%
DROP = 0.35          # 급락 기준: 이번 주 종가 대비 35% 하락
HIST_DAYS = 252      # 과거 재계산 구간(거래일)

COLS = ["id", "kind", "tier", "code", "name", "status", "status_ko", "value", "unit", "value2", "value3",
        "threshold", "note", "method", "asof", "date", "stage", "n_firing", "n_watch", "haz_trend", "haz_tail", "sort",
        "score"] + [f"m{m}" for m in SIM_MONTHS]


def row(**kw):
    r = {c: None for c in COLS}
    r.update(kw)
    if r.get("status") and not r.get("status_ko"):
        r["status_ko"] = STATUS_KO[r["status"]]
    return r


def r1(x, nd=1):
    return None if x is None else round(x, nd)


def pct_h(p):
    v = p * 100
    return round(v, 2) if v < 1 else round(v, 1)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def http_get(url, headers=UA_WEB, timeout=45, tries=3, data=None):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=headers, data=data)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (k + 1))
    raise last


# ---------- 가격 ----------
def yahoo_daily(sym, rng="3y", period1=None):
    s = urllib.parse.quote(sym, safe="")
    q = (f"period1={period1}&period2={int(time.time())}&interval=1d" if period1 is not None
         else f"range={rng}&interval=1d")
    last = None
    for host in ("query1", "query2"):
        try:
            d = json.loads(http_get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{s}?{q}"))
            res = d["chart"]["result"][0]
            ts = res.get("timestamp") or []
            close = res["indicators"]["quote"][0]["close"]
            adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose")
            if adj and len(adj) == len(ts):
                # 장이 끝나고 몇 시간(미국 시간 자정 무렵까지)은 마지막 날의 수정주가가 비어 있다.
                # 마지막 날의 수정주가는 그날 종가와 같으므로, 끝쪽의 빈 칸만 종가로 채운다.
                vals = list(adj)
                k = len(vals)
                while k > 0 and (vals[k - 1] is None or not math.isfinite(vals[k - 1])):
                    k -= 1
                for i in range(k, len(vals)):
                    vals[i] = close[i] if i < len(close) else None
            else:
                vals = close
            meta = res.get("meta", {})
            off = meta.get("gmtoffset", 0) or 0
            reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
            now = time.time()
            has_reg = bool(reg.get("start") and reg.get("end"))
            in_session = has_reg and reg["start"] <= now < reg["end"]
            if ts and in_session and ts[-1] >= reg["start"]:
                ts, vals = ts[:-1], vals[:-1]          # 장중의 미완성 봉은 버린다
            out = {}
            for t, c in zip(ts, vals):
                if c is None or not math.isfinite(c):
                    continue
                out[dt.datetime.fromtimestamp(t + off, dt.timezone.utc).date()] = float(c)
            # 일봉에 아직 안 들어온 마지막 거래일은 meta의 정규장 종가로 채운다 (장이 닫혀 있을 때만)
            mt, mp = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
            if (out and has_reg and not in_session and isinstance(mt, (int, float))
                    and isinstance(mp, (int, float)) and math.isfinite(mp) and mp > 0):
                md = dt.datetime.fromtimestamp(mt + off, dt.timezone.utc).date()
                if md > max(out):
                    out[md] = float(mp)
            if out:
                return out
            last = RuntimeError("빈 응답")
        except Exception as e:  # noqa: BLE001
            last = e
    raise last


def ffill(series, cal):
    ds = sorted(series)
    out, j, last = [], -1, None
    for d in cal:
        while j + 1 < len(ds) and ds[j + 1] <= d:
            j += 1
            last = series[ds[j]]
        out.append(last)
    return out


def rel_z(members, bench, n=21, win=252, gap=21):
    """바스켓(동일가중) n일 수익률 - 기준 n일 수익률, 그리고 그것을 직전 1년 분포의 표준편차로 나눈 값."""
    L = len(bench)
    rel = [None] * L
    for i in range(n, L):
        b0, b1 = bench[i - n], bench[i]
        if not b0 or not b1:
            continue
        rs = [p[i] / p[i - n] - 1 for p in members if p[i] and p[i - n]]
        if rs:
            rel[i] = sum(rs) / len(rs) - (b1 / b0 - 1)
    z = [None] * L
    for i in range(L):
        if rel[i] is None or i - gap - win < 0:
            continue
        w = [x for x in rel[i - gap - win: i - gap] if x is not None]
        if len(w) >= 0.8 * win:
            sd = statistics.pstdev(w)
            if sd > 0:
                z[i] = rel[i] / sd
    return rel, z


def z_status(z):
    if z is None:
        return None
    return "firing" if z <= -2 else "watch" if z <= -1 else "quiet"


def debounce(seq, k=3):
    runs = []
    for s in seq:
        if runs and runs[-1][0] == s:
            runs[-1][1] += 1
        else:
            runs.append([s, 1])
    out, prev = [], None
    for idx, (s, n) in enumerate(runs):
        if n < k and idx != len(runs) - 1 and prev is not None:
            s = prev
        out += [s] * n
        prev = s
    return out


def recent_fire(raw, look=20):
    """지금은 꺼졌어도 최근 20거래일 안에 점등됐으면 주의."""
    out = list(raw)
    for i, s in enumerate(raw):
        if s == "quiet" and any(raw[j] == "firing" for j in range(max(0, i - look), i)):
            out[i] = "watch"
    return out


# ---------- 공시·외부 데이터 ----------
def nvda_quarters():
    def facts(tag):
        url = f"https://data.sec.gov/api/xbrl/companyconcept/CIK0001045810/us-gaap/{tag}.json"
        return json.loads(http_get(url, headers=UA_SEC))["units"]["USD"]

    def keep(dst, key, val):
        if key not in dst or val[-1] < dst[key][-1]:
            dst[key] = val                     # 같은 기간이면 가장 먼저 공시된 값

    q, fy, ar = {}, {}, {}
    for e in facts("Revenues"):
        if "start" not in e:
            continue
        n = (dt.date.fromisoformat(e["end"]) - dt.date.fromisoformat(e["start"])).days
        if 80 <= n <= 100:
            keep(q, e["end"], (e["val"], e["start"], e["filed"]))
        elif 350 <= n <= 380:
            keep(fy, e["end"], (e["val"], e["start"], e["filed"]))
    for end, (val, start, filed) in fy.items():   # 4분기 = 연간 - 1~3분기
        if end in q:
            continue
        inside = [v for e2, v in q.items() if v[1] and v[1] >= start and e2 < end]
        if len(inside) == 3:
            q[end] = (val - sum(v[0] for v in inside), None, filed)
    for e in facts("AccountsReceivableNetCurrent"):
        keep(ar, e["end"], (e["val"], e["filed"]))
    out = []
    for end in sorted(q):
        if end in ar and end >= "2023-01-01":
            a, filed = ar[end]
            out.append({"end": end, "ratio": a / q[end][0] * 100, "ar": a, "rev": q[end][0],
                        "known": max(filed, q[end][2])})
    return out


def vast_snapshot():
    q = json.dumps({"gpu_name": {"eq": "H100 SXM"}, "rentable": {"eq": True}, "type": "on-demand"})
    r = subprocess.run(["curl", "-s", "-m", "40", "-G", "https://console.vast.ai/api/v0/bundles/",
                        "--data-urlencode", "q=" + q], capture_output=True, timeout=70)
    if r.returncode != 0:
        raise RuntimeError(f"curl 종료 코드 {r.returncode}")
    offers = json.loads(r.stdout.decode("utf-8")).get("offers", [])
    per = [o["dph_total"] / max(1, o.get("num_gpus") or 1) for o in offers if o.get("dph_total")]
    if len(per) < 3:
        raise RuntimeError(f"매물이 {len(per)}개뿐")
    return round(statistics.median(per), 3), len(per)


def openrouter_weeks():
    base = "https://openrouter.ai/api/frontend/v1/public/stats/rankings/"
    share = json.loads(http_get(base + "market-share"))["data"]
    models = json.loads(http_get(base + "models"))["data"]
    catalog = json.loads(http_get("https://openrouter.ai/api/v1/models"))["data"]
    price = {}
    for m in catalog:
        p = m.get("pricing") or {}
        try:
            pp, pc = float(p.get("prompt") or 0), float(p.get("completion") or 0)
        except (TypeError, ValueError):
            continue
        if pp < 0 or pc < 0:
            continue
        for key in (m.get("id"), m.get("canonical_slug")):
            if key:
                price[key] = (pp, pc)
    num, den = {}, {}
    through = max(dt.date.fromisoformat(r["date"][:10]) for r in models)
    for r in models:
        slug = r.get("model_permaslug") or ""
        prov = slug.split("/")[0]
        pt, ct = float(r.get("total_prompt_tokens") or 0), float(r.get("total_completion_tokens") or 0)
        pr = (0.0, 0.0) if r.get("variant") == "free" else (price.get(slug) or price.get(re.sub(r"-\d{8}$", "", slug)))
        if pr is None:
            continue
        num[prov] = num.get(prov, 0) + pt * pr[0] + ct * pr[1]
        den[prov] = den.get(prov, 0) + pt + ct
    avg_all = sum(num.values()) / sum(den.values())
    pprice = {k: num[k] / den[k] for k in den if den[k] > 0}
    weeks = []
    for w in share:
        ws = dt.date.fromisoformat(w["x"][:10])
        if ws + dt.timedelta(days=6) > through:      # 아직 안 끝난 주
            continue
        toks = sum(w["ys"].values())
        spend = sum(v * pprice.get(k, avg_all) for k, v in w["ys"].items())
        weeks.append({"ws": ws, "tokens": toks, "spend": spend})
    return weeks, avg_all


def mops_month(y, m):
    url = f"https://mopsov.twse.com.tw/nas/t21/sii/t21sc03_{y - 1911}_{m}_0.html"
    t = http_get(url, timeout=60).decode("big5", errors="replace")
    out = {}
    for code in ("2330", "2317"):
        mm = re.search(r"<td[^>]*>\s*" + code + r"\s*</td>(.*?)</tr>", t, re.S)
        if not mm:
            return None
        cells = [re.sub(r"<[^>]+>|&nbsp;", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", mm.group(1), re.S)]
        out[code] = [float(c.replace(",", "")) for c in cells[1:4]]   # 당월, 전월, 전년 동월
    return out


def mops_try(y, m):
    try:
        return mops_month(y, m)
    except Exception:  # noqa: BLE001
        return None


# ---------- 거시 지표 ----------
# 원래 발표 기관이 공개하는 파일을 먼저 쓴다. FRED에만 있는 자료(하이일드 스프레드)는
# FRED에 한 번만 요청한다. FRED는 2026-12-19부터 자동 요청을 자주 막는데(403), 막히면
# 다시 두드리거나 우회하지 않고, 사이트는 지난번 값을 보여 준다(export_site_data.py).
UA_DATA = {"User-Agent": "Mozilla/5.0 (compatible; data bot)", "Accept": "*/*"}
MONTHS = {m: k for k, m in enumerate(
    ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}


def csv_rows(raw):
    return list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))


def num(x):
    x = (x or "").replace(",", "").replace("\xa0", "").strip().strip('"')
    if x in ("", ".", "-", "N/A", "ND"):
        return None
    v = float(x)
    return v if math.isfinite(v) else None


def mdy(s):
    return dt.datetime.strptime(s.strip(), "%m/%d/%Y").date()


def treasury_par():
    """미 재무부 일별 국채 수익률(파 수익률 곡선). FRED의 DGS2, DGS10과 같은 값이고, T10Y2Y는 그 차이다."""
    two, ten = {}, {}
    for y in (TODAY.year - 1, TODAY.year):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve"
               f"&field_tdr_date_value={y}&page&_format=csv")
        rows = csv_rows(http_get(url, headers=UA_DATA, timeout=40))
        if not rows:
            continue
        i2, i10 = rows[0].index("2 Yr"), rows[0].index("10 Yr")
        for r in rows[1:]:
            if len(r) <= max(i2, i10):
                continue
            d, a, b = mdy(r[0]), num(r[i2]), num(r[i10])
            if a is not None:
                two[d] = a
            if b is not None:
                ten[d] = b
    curve = {d: round(ten[d] - two[d], 2) for d in two if d in ten}
    return {"DGS2": sorted(two.items()), "DGS10": sorted(ten.items()), "T10Y2Y": sorted(curve.items())}


def cboe_close(name):
    """Cboe 지수 일별 종가 (VIX, VIX3M). FRED의 VIXCLS, VXVCLS와 같은 값."""
    rows = csv_rows(http_get(f"https://cdn.cboe.com/api/global/us_indices/daily_prices/{name}_History.csv",
                             headers=UA_DATA, timeout=40))
    i = rows[0].index("CLOSE")
    cut = TODAY - dt.timedelta(days=800)
    out = [(mdy(r[0]), num(r[i])) for r in rows[1:] if len(r) > i]
    return [(d, v) for d, v in out if v is not None and d >= cut]


def yahoo_pairs(sym):
    return sorted(yahoo_daily(sym, rng="1y").items())


def chicago_nfci():
    """시카고 연은 금융 여건 지수(주간). FRED의 NFCI와 같은 값."""
    rows = csv_rows(http_get("https://www.chicagofed.org/-/media/publications/nfci/nfci-data-series-csv.csv",
                             headers=UA_DATA, timeout=40))
    i = rows[0].index("NFCI")
    out = [(mdy(r[0]), num(r[i])) for r in rows[1:] if len(r) > i]
    return [(d, v) for d, v in out if v is not None]


def fed_broad_dollar():
    """연준 H.10 명목 광의 달러지수(일별, JRXWTFB_N.B). FRED의 DTWEXBGS와 같은 값."""
    s = http_get("https://www.federalreserve.gov/releases/h10/summary/jrxwtfb_nb.htm",
                 headers=UA_DATA, timeout=60).decode("utf-8", "replace")
    out = []
    for d, v in re.findall(r"<t[hd][^>]*>\s*(\d{1,2}-[A-Z]{3}-\d{2})\s*</t[hd]>\s*<td[^>]*>\s*([0-9.]+)\s*</td>", s):
        dd, mm, yy = d.split("-")
        out.append((dt.date(2000 + int(yy), MONTHS[mm], int(dd)), float(v)))
    return sorted(out)


def dol_claims(state):
    """노동부 주간 실업수당 신규 청구(계절조정). FRED의 ICSA와 같은 값.
    전국 확정치(XML)는 3주쯤 늦게 나온다. 그 뒤의 주는 주별 보고 파일의 주·지역 합계를 같은 XML에 실린
    계절 요인으로 나눠, 노동부가 계산하는 방식 그대로 채운다(천 건 단위 반올림)."""
    body = urllib.parse.urlencode({"level": "us", "final_yr": TODAY.year + 1, "strtdate": TODAY.year - 1,
                                   "enddate": TODAY.year, "filetype": "xml"}).encode()
    raw = http_get("https://oui.doleta.gov/unemploy/wkclaims/report.asp", headers=UA_DATA, timeout=60, data=body)
    sa, sf = {}, {}
    for w in ET.fromstring(raw).iter("week"):
        ic = w.find("InitialClaims")
        if ic is None:
            continue
        d = mdy(w.findtext("weekEnded"))
        f, v = num(ic.findtext("SF")), num(ic.findtext("SA"))
        if f:
            sf[d] = f
        if v is not None:
            sa[d] = v
    if not sa:
        raise RuntimeError("확정치가 비어 있음")
    last = max(sa)
    try:
        for d, nsa in dol_state_totals(state):
            if d > last and d in sf:
                sa[d] = round(nsa * 100 / sf[d], -3)
    except Exception as e:  # noqa: BLE001
        log(f"노동부 주별 보고 파일을 못 받아 확정치만 씀: {short_err(e)}")
    return sorted(sa.items())


def dol_state_totals(state):
    """노동부 주별 보고 파일(ETA 539, 약 13MB)에서 최근 주의 전국 신규 청구(계절조정 전) = 주·지역별 c3+c7 합계.
    바뀐 날(한 주에 한 번쯤)에만 받고, 그 밖의 날은 state.json에 둔 합계를 쓴다."""
    url = "https://oui.doleta.gov/unemploy/csv/ar539.csv"
    cache = state.get("dol_weekly") or {}
    headers = dict(UA_DATA)
    if cache.get("modified") and cache.get("totals"):
        headers["If-Modified-Since"] = cache["modified"]
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=180)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return [(dt.date.fromisoformat(d), v) for d, v, _ in cache["totals"]]
        raise
    cut = (TODAY - dt.timedelta(days=120)).isoformat()
    tot, cnt = collections.Counter(), collections.Counter()
    with r:
        modified = r.headers.get("Last-Modified")
        rd = csv.reader(io.TextIOWrapper(r, encoding="utf-8", errors="replace", newline=""))
        head = next(rd)
        i_d, i3, i7 = head.index("rptdate"), head.index("c3"), head.index("c7")
        for x in rd:
            if len(x) > max(i_d, i3, i7) and x[i_d] >= cut:
                tot[x[i_d]] += (num(x[i3]) or 0) + (num(x[i7]) or 0)
                cnt[x[i_d]] += 1
    full = [(d, tot[d], cnt[d]) for d in sorted(tot) if cnt[d] >= 52]   # 53개 주·지역이 거의 다 보고한 주만
    if not full:
        raise RuntimeError("최근 주 합계가 없음")
    state["dol_weekly"] = {"modified": modified, "totals": [[d, v, c] for d, v, c in full]}
    return [(dt.date.fromisoformat(d), v) for d, v, _ in full]


def bls_monthly(ids, years=4):
    """노동통계국(BLS) 공개 API v1(열쇠 없이 쓰는 판). 월별 값을 {시리즈: [(월 1일, 값)]}로."""
    body = json.dumps({"seriesid": ids, "startyear": str(TODAY.year - years + 1),
                       "endyear": str(TODAY.year)}).encode()
    j = json.loads(http_get("https://api.bls.gov/publicAPI/v1/timeseries/data/",
                            headers={**UA_DATA, "Content-Type": "application/json"}, timeout=40, data=body))
    if j.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS {j.get('status')}: {' '.join(j.get('message') or [])[:100]}")
    out = {}
    for s in j["Results"]["series"]:
        pts = [(dt.date(int(p["year"]), int(p["period"][1:]), 1), num(p["value"]))
               for p in s["data"] if re.fullmatch(r"M(0[1-9]|1[0-2])", p["period"])]
        out[s["seriesID"]] = sorted((d, v) for d, v in pts if v is not None)
    return out


def month_shift(d, k):
    t = d.year * 12 + d.month - 1 + k
    return dt.date(t // 12, t % 12 + 1, 1)


def sahm_from_unrate(u):
    """삼의 법칙: 실업률 3개월 평균이 지난 12개월 동안의 3개월 평균 최저치보다 얼마나 높은지.
    (FRED SAHMREALTIME은 그때그때 발표된 실업률로, 여기는 지금 발표된 실업률로 계산한다.)
    발표가 빠진 달(예: 2025년 10월)은 그 달을 빼고 평균한다."""
    m = dict(u)
    avg = {}
    for d in m:
        xs = [m[k] for k in (month_shift(d, -2), month_shift(d, -1), d) if k in m]
        if len(xs) >= 2:
            avg[d] = sum(xs) / len(xs)
    out = []
    for d in sorted(avg):
        prev = [avg[k] for k in (month_shift(d, -j) for j in range(1, 13)) if k in avg]
        if len(prev) >= 10:
            out.append((d, round(avg[d] - min(prev), 2)))
    return out


def bea_real_pce(state):
    """경제분석국(BEA) 월별 국민계정 묶음 파일의 실질 개인소비지출(DPCERX, 표 2.8.6). FRED의 PCEC96과 같은 값.
    파일이 약 37MB라서 바뀐 날(한 달에 한 번쯤)에만 받고, 그 밖의 날은 state.json에 둔 값을 쓴다."""
    url = "https://apps.bea.gov/national/Release/TXT/NipaDataM.txt"
    cache = state.get("bea_pce") or {}
    headers = dict(UA_DATA)
    if cache.get("modified") and cache.get("series"):
        headers["If-Modified-Since"] = cache["modified"]
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=180)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return [(dt.date.fromisoformat(d), v) for d, v in cache["series"]]
        raise
    pts = []
    with r:
        modified = r.headers.get("Last-Modified")
        for line in r:
            if line.startswith(b"DPCERX,"):
                _, per, val = line.decode("utf-8").strip().split(",", 2)
                y, mo = per.split("M")
                v = num(val)
                if v is not None:
                    pts.append((dt.date(int(y), int(mo), 1), v))
    pts.sort()
    if len(pts) < 24:
        raise RuntimeError("DPCERX 행이 부족함")
    pts = pts[-96:]
    state["bea_pce"] = {"modified": modified, "series": [[d.isoformat(), v] for d, v in pts]}
    return pts


def atlanta_gdpnow():
    """애틀랜타 연은 GDPNow 최신 추정치(연율 %)와 갱신일."""
    s = html.unescape(http_get("https://www.atlantafed.org/research-and-data/data/gdpnow",
                               headers=UA_DATA, timeout=60).decode("utf-8", "replace"))
    m = re.search(r'class="data-value">\s*(-?\d+(?:\.\d+)?)\s*%+\s*</p>\s*<p>\s*<strong>[^<]*GDPNow Estimate[^<]*'
                  r'</strong>\s*</p>\s*<p>\s*<strong>\s*Updated:\s*</strong>\s*([A-Z][a-z]+ \d{1,2}, \d{4})', s)
    if m:
        return [(dt.datetime.strptime(m.group(2), "%B %d, %Y").date(), float(m.group(1)))]
    m = re.search(r"On ([A-Z][a-z]+ \d{1,2}), the GDPNow model estimate for real GDP growth in the \w+ quarter of "
                  r"\d{4} is (-?\d+(?:\.\d+)?) percent", s)
    if m:
        d = dt.datetime.strptime(f"{m.group(1)}, {TODAY.year}", "%B %d, %Y").date()
        if d > TODAY:
            d = d.replace(year=d.year - 1)
        return [(d, float(m.group(2)))]
    raise RuntimeError("추정치를 찾지 못함")


def fred(sid, years=3):
    """FRED 그래프 CSV. 막히면(4xx) 그대로 실패로 두고 다시 요청하지 않는다. 시간 초과나 5xx만 한 번 더."""
    start = (TODAY - dt.timedelta(days=365 * years + 40)).isoformat()
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}"
    raw = None
    for k in range(2):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA_DATA), timeout=40) as r:
                raw = r.read()
            break
        except urllib.error.HTTPError as e:
            if e.code < 500 or k:
                raise RuntimeError(f"HTTP {e.code}") from None
        except Exception as e:  # noqa: BLE001
            if k:
                raise RuntimeError(type(e).__name__) from None
        time.sleep(5)
    text = raw.decode("utf-8", "replace")
    if sid not in text.split("\n", 1)[0]:
        raise RuntimeError("CSV가 아닌 응답")
    out = []
    for line in text.strip().splitlines()[1:]:
        parts = line.split(",")
        if len(parts) >= 2 and parts[1] not in (".", ""):
            out.append((dt.date.fromisoformat(parts[0]), float(parts[1])))
    if not out:
        raise RuntimeError("빈 시계열")
    return out


MACRO_LABELS = {"DGS2": "2년물 금리", "DGS10": "10년물 금리", "T10Y2Y": "장단기 금리차",
                "BAMLH0A0HYM2": "하이일드 스프레드", "VIXCLS": "VIX", "VXVCLS": "3개월 VIX",
                "ICSA": "실업수당 청구", "SAHMREALTIME": "실업률(삼의 법칙)", "NFCI": "금융 여건 지수",
                "DTWEXBGS": "광의 달러지수", "PCEC96": "실질 소비", "CPIAUCSL": "소비자물가",
                "GDPNOW": "GDP 나우캐스트"}


def short_err(e):
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}"
    return (str(e) or type(e).__name__)[:80]


# 마지막 관측일이 이보다 오래되면(일) 멈춘 파일로 보고 다음 자료처로 넘어간다.
MACRO_FRESH_DAYS = {"DGS2": 10, "DGS10": 10, "T10Y2Y": 10, "BAMLH0A0HYM2": 10, "VIXCLS": 10, "VXVCLS": 10,
                    "ICSA": 35, "SAHMREALTIME": 120, "NFCI": 21, "DTWEXBGS": 21, "PCEC96": 120,
                    "CPIAUCSL": 120, "GDPNOW": 45}


def macro_series(errors, state):
    """시리즈마다 원래 발표 기관 → (있으면) 대체 → FRED 순서로 한 곳씩 차례로 받는다."""
    memo = {}

    def once(key, fn):
        if key not in memo:
            try:
                memo[key] = (True, fn())
            except Exception as e:  # noqa: BLE001
                memo[key] = (False, e)
        ok, v = memo[key]
        if not ok:
            raise v
        return v

    tr = lambda: once("treasury", treasury_par)                                          # noqa: E731
    bls = lambda: once("bls", lambda: bls_monthly(["CUSR0000SA0", "LNS14000000"]))        # noqa: E731
    chains = {
        "DGS2": [("재무부", lambda: tr()["DGS2"])],
        "DGS10": [("재무부", lambda: tr()["DGS10"])],
        "T10Y2Y": [("재무부", lambda: tr()["T10Y2Y"])],
        "BAMLH0A0HYM2": [],                       # ICE BofA 지수: 공개 사본은 FRED뿐
        "VIXCLS": [("Cboe", lambda: cboe_close("VIX")), ("Yahoo", lambda: yahoo_pairs("^VIX"))],
        "VXVCLS": [("Cboe", lambda: cboe_close("VIX3M")), ("Yahoo", lambda: yahoo_pairs("^VIX3M"))],
        "ICSA": [("노동부", lambda: dol_claims(state))],
        "SAHMREALTIME": [("BLS", lambda: sahm_from_unrate(bls()["LNS14000000"]))],
        "NFCI": [("시카고 연은", chicago_nfci)],
        "DTWEXBGS": [("연준 H.10", fed_broad_dollar)],
        "PCEC96": [("BEA", lambda: bea_real_pce(state))],
        "CPIAUCSL": [("BLS", lambda: bls()["CUSR0000SA0"])],
        "GDPNOW": [("애틀랜타 연은", atlanta_gdpnow)],
    }
    out = {}
    for sid, chain in chains.items():
        why = []
        for name, fn in chain + [("FRED", lambda sid=sid: fred(sid))]:
            try:
                s = fn()
                if not s:
                    raise RuntimeError("빈 시계열")
                if (TODAY - s[-1][0]).days > MACRO_FRESH_DAYS[sid]:
                    raise RuntimeError(f"{s[-1][0].isoformat()}에 멈춘 자료")
                out[sid] = s
                break
            except Exception as e:  # noqa: BLE001
                why.append(f"{name} {short_err(e)}")
        else:
            out[sid] = None
            errors.append(f"거시 {MACRO_LABELS[sid]}: " + ", ".join(why))
    return out


def on_or_before(series, d):
    v = None
    for day, x in series:
        if day > d:
            break
        v = x
    return v


def month_add(y, m, k):
    t = y * 12 + (m - 1) + k
    return t // 12, t % 12 + 1


# ---------- 계산 ----------
def stage_of(st):
    tiers = {t: [c for c, tt, _, _ in LIGHTS if tt == t] for t in TIERS}
    firing = [c for c, s in st.items() if s == "firing"]
    fired_tiers = {t for t, cs in tiers.items() if any(st.get(c) == "firing" for c in cs)}
    if st.get("M12") == "firing" and st.get("M10") == "firing":
        return 4
    if len(fired_tiers) == 3:
        return 3
    if len(firing) >= 3 and len(fired_tiers) >= 2:
        return 2
    if firing:
        return 1
    return 0


def ledger(st):
    s = 0.0
    fired_tiers = set()
    for code, tier, _, _ in LIGHTS:
        w = TIERS[tier][1]
        if st.get(code) == "firing":
            s += w
            fired_tiers.add(tier)
        elif st.get(code) == "watch":
            s += w / 2
    if len(fired_tiers) == 3:
        s += 0.30
    return s


def hazard(base, F, S):
    out = {}
    for key, _, _, lf, ls in HORIZONS:
        mult = math.exp(0.10 * lf * (F - 50) / 10) * math.exp(ls * S)
        out[key] = (1 - (1 - base[key]) ** mult, mult)
    return out


def base_rates(sox, barrier):
    days = sorted(sox)
    closes = [sox[d] for d in days]
    last_of_week = {}
    for i, d in enumerate(days):
        last_of_week[d.isocalendar()[:2]] = i
    starts = sorted(last_of_week.values())
    out = {}
    for key, _, h, _, _ in HORIZONS:
        hit = n = 0
        for i in starts:
            if i + h >= len(closes):
                break
            n += 1
            if min(closes[i + 1:i + 1 + h]) <= closes[i] * (1 - barrier):
                hit += 1
        out[key] = hit / n
    return out, days[0]


def sim_weights(h):
    """HORIZONS 세 기간 사이의 가중치를 거래일 수의 로그로 이어 추정한다."""
    pts = [(hh, lf, ls) for _, _, hh, lf, ls in HORIZONS]
    for (h0, a0, b0), (h1, a1, b1) in zip(pts, pts[1:]):
        if h <= h1:
            k = math.log(h / h0) / math.log(h1 / h0)
            return a0 + (a1 - a0) * k, b0 + (b1 - b0) * k
    return pts[-1][1], pts[-1][2]


def sim_grid(sox):
    """하락 폭과 기간별 평소 확률(%). base_rates와 같은 방식으로 센다."""
    days = sorted(sox)
    closes = [sox[d] for d in days]
    last_of_week = {}
    for i, d in enumerate(days):
        last_of_week[d.isocalendar()[:2]] = i
    worst = {m: [min(closes[i + 1:i + 1 + 21 * m]) / closes[i] for i in sorted(last_of_week.values())
                 if i + 21 * m < len(closes)] for m in SIM_MONTHS}
    return {d: {m: 100 * sum(1 for w in worst[m] if w <= 1 - d / 100) / len(worst[m]) for m in SIM_MONTHS}
            for d in SIM_DROPS}


def main():
    state = load_json(STATE, {})
    settings = {"fragility": 50, "korea_semis_yoy_3m": None, "korea_asof": None}
    settings.update(load_json(SETTINGS, {}))
    F = float(settings.get("fragility") or 50)
    errors = []

    # 1) 가격
    px = {}
    log("가격 받는 중")
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(yahoo_daily, sym): sym for sym in sorted(set(COMPLEX + EXTRA))}
        for fu in cf.as_completed(futs):
            try:
                px[futs[fu]] = fu.result()
            except Exception as e:  # noqa: BLE001
                errors.append(f"가격 {futs[fu]}: {e}")
    log(f"가격 {len(px)}종목")
    if "SPY" not in px:
        raise SystemExit("SPY 가격을 받지 못해 중단")
    cal = sorted(px["SPY"])
    L = len(cal)
    hist_from = max(0, L - HIST_DAYS)

    def ff(sym):
        return ffill(px[sym], cal) if sym in px else [None] * L

    st_series = {}     # code -> 날짜별 상태 리스트
    cur = {}           # code -> 현재 행

    # T1 AI 기업 신용 압박 (대체: SPY 대비 21거래일 상대수익률의 z)
    spy = ff("SPY")
    t1_groups = [("아마존·구글·메타", [ff(s) for s in ("AMZN", "GOOGL", "META")])] + \
                [(NAMES_KO[s], [ff(s)]) for s in ("ORCL", "CRWV", "NVDA")]
    t1 = [(name,) + rel_z(mem, spy) for name, mem in t1_groups]

    def zlight(code, groups):
        raw = []
        for i in range(L):
            zs = [z[i] for _, _, z in groups if z[i] is not None]
            raw.append(z_status(min(zs)) if zs else "pending")
        st_series[code] = recent_fire(raw)
        parts, worst = [], None
        for name, rel, z in groups:
            if z[-1] is None:
                continue
            parts.append(f"{name} {z[-1]:+.1f}")
            if worst is None or z[-1] < worst[2]:
                worst = (name, rel[-1], z[-1])
        return worst, parts

    worst, parts = zlight("T1", t1)
    cur["T1"] = dict(value=r1(worst[1] * 100) if worst else None, unit="%p", value2=r1(worst[2]) if worst else None,
                     threshold="평소 변동폭의 2배 넘게 뒤처지면 점등 (1배는 주의)",
                     note=(f"가장 약한 곳 {worst[0]}: SPY보다 {abs(worst[1]) * 100:.1f}%p {'덜 올랐' if worst[1] < 0 else '더 올랐'}어요. "
                           f"평소 변동폭 대비 배수: " + ", ".join(parts)) if worst else "데이터 부족")

    # T2 사모신용 압박 (대체: BDC 4종 vs HYG)
    rel2, z2 = rel_z([ff(s) for s in BDC], ff("HYG"))
    worst, _ = zlight("T2", [("BDC 4종", rel2, z2)])
    cur["T2"] = dict(value=r1(worst[1] * 100) if worst else None, unit="%p", value2=r1(worst[2]) if worst else None,
                     threshold="평소 변동폭의 2배 넘게 뒤처지면 점등 (1배는 주의)",
                     note=(f"BDC 4종(ARCC·OBDC·FSK·BXSL)이 하이일드 채권(HYG)보다 21거래일 동안 {worst[1] * 100:+.1f}%p, "
                           f"평소 변동폭의 {worst[2]:+.1f}배") if worst else "데이터 부족")

    # T3 AI 연구소 자금줄 압박 (대체: 소프트뱅크 vs 닛케이)
    rel3, z3 = rel_z([ff("9984.T")], ff("^N225"))
    worst, _ = zlight("T3", [("소프트뱅크", rel3, z3)])
    cur["T3"] = dict(value=r1(worst[1] * 100) if worst else None, unit="%p", value2=r1(worst[2]) if worst else None,
                     threshold="평소 변동폭의 2배 넘게 뒤처지면 점등 (1배는 주의)",
                     note=(f"소프트뱅크가 닛케이225보다 21거래일 동안 {worst[1] * 100:+.1f}%p, 평소 변동폭의 {worst[2]:+.1f}배")
                     if worst else "데이터 부족")

    log("T1~T3 끝, SEC 받는 중")
    # T4 엔비디아 매출채권 ÷ 분기 매출
    try:
        qs = nvda_quarters()

        def t4_at(d):
            known = [x for x in qs if dt.date.fromisoformat(x["known"]) <= d]
            if len(known) < 2:
                return "pending"
            a, b = known[-2]["ratio"], known[-1]["ratio"]
            return "firing" if a > 60 and b > 60 else "watch" if b > 60 or (a >= 55 and b >= 55) else "quiet"
        st_series["T4"] = [t4_at(d) for d in cal]
        last, prev = qs[-1], qs[-2]
        cur["T4"] = dict(value=r1(last["ratio"]), unit="%", value2=r1(prev["ratio"]), asof=last["end"],
                         threshold="2분기 연속 60% 넘으면 점등",
                         note=f"{last['end']} 분기: 매출채권 ${last['ar'] / 1e9:.1f}B ÷ 매출 ${last['rev'] / 1e9:.1f}B. "
                              f"직전 분기({prev['end']}) {prev['ratio']:.1f}%")
    except Exception as e:  # noqa: BLE001
        errors.append(f"T4 SEC: {e}")
        st_series["T4"] = ["error"] * L
        cur["T4"] = dict(note=f"SEC 공시를 받지 못했어요 ({e})", threshold="2분기 연속 60% 넘으면 점등")

    log("Vast.ai 받는 중")
    # U6 GPU 임대료 (Vast.ai H100 SXM, 매일 기록)
    gpu = state.setdefault("gpu", {})
    snap_note = ""
    try:
        med, n = vast_snapshot()
        gpu[TODAY.isoformat()] = [med, n]
    except Exception as e:  # noqa: BLE001
        errors.append(f"U6 Vast.ai: {e}")
        snap_note = f" 오늘은 가격을 받지 못했어요 ({e})."
    for k in sorted(gpu)[:-400]:
        del gpu[k]
    recs = sorted((dt.date.fromisoformat(k), v[0]) for k, v in gpu.items())

    def u6_at(d):
        rs = [(day, v) for day, v in recs if day <= d]
        if not rs or (d - rs[0][0]).days < 90:
            return "pending", None
        now = [v for day, v in rs if (d - day).days < 7]
        then = [v for day, v in rs if 90 <= (d - day).days < 97]
        if not now or not then:
            return "pending", None
        chg = statistics.median(now) / statistics.median(then) - 1
        return ("firing" if chg <= -0.25 else "watch" if chg <= -0.125 else "quiet"), chg
    st_series["U6"] = [u6_at(d)[0] for d in cal]
    u6s, u6c = u6_at(TODAY)
    days_rec = (TODAY - recs[0][0]).days + 1 if recs else 0
    cur["U6"] = dict(value=r1(u6c * 100) if u6c is not None else (round(recs[-1][1], 2) if recs else None),
                     unit="%" if u6c is not None else "$/시간", status=u6s,
                     asof=recs[-1][0].isoformat() if recs else None,
                     threshold="90일 사이 25% 넘게 내리면 점등 (12.5%는 주의)",
                     note=(f"H100 SXM 시간당 임대료 중간값(GPU 1장 기준) ${recs[-1][1]:.2f}, 매물 {gpu[max(gpu)][1]}개. "
                           if recs else "") + (f"기록 {days_rec}일째라 90일이 쌓이면 판정해요." if u6c is None else
                                               "90일 전 1주일 중간값과 비교.") + snap_note)

    # U7 GPU 선물 곡선
    st_series["U7"] = ["pending"] * L
    cur["U7"] = dict(threshold="선물 가격이 현물보다 크게 낮아지면 점등",
                     note="H100·B200 선물이 아직 거래되지 않아 원본에서도 계산 대기예요.")

    log("OpenRouter 받는 중")
    # U8 AI 토큰 지출 (OpenRouter)
    try:
        weeks, avg_price = openrouter_weeks()

        def u8_at(d):
            wk = [w for w in weeks if w["ws"] + dt.timedelta(days=7) <= d]
            if len(wk) < 17:
                return "pending", None, wk
            g = statistics.mean(w["spend"] for w in wk[-4:]) / statistics.mean(w["spend"] for w in wk[-17:-13]) - 1
            return ("firing" if g < 0 else "watch" if g < 0.10 else "quiet"), g, wk
        st_series["U8"] = [u8_at(d)[0] for d in cal]
        s8, g8, wk = u8_at(TODAY)
        if g8 is None:
            raise RuntimeError(f"완료된 주가 {len(wk)}주뿐")
        now_sp = statistics.mean(w["spend"] for w in wk[-4:]) / 1e6
        then_sp = statistics.mean(w["spend"] for w in wk[-17:-13]) / 1e6
        now_tok = statistics.mean(w["tokens"] for w in wk[-4:]) / 1e12
        cur["U8"] = dict(value=r1(g8 * 100) if g8 is not None else None, unit="%", status=s8,
                         asof=(wk[-1]["ws"] + dt.timedelta(days=6)).isoformat(),
                         threshold="13주 전보다 줄면 점등 (+10% 미만은 주의)",
                         note=f"최근 4주 평균 주당 토큰 {now_tok:.0f}조 개, 지출 추정 ${now_sp:.0f}M/주. "
                              f"13주 전 4주 평균 ${then_sp:.0f}M/주. 가격은 최근 7일 모델별 단가를 제공사별 가중평균.")
    except Exception as e:  # noqa: BLE001
        errors.append(f"U8 OpenRouter: {e}")
        st_series["U8"] = ["error"] * L
        cur["U8"] = dict(note=f"OpenRouter 데이터를 받지 못했어요 ({e})", threshold="13주 전보다 줄면 점등")

    log("MOPS 받는 중")
    # U9 아시아 AI 하드웨어 (TSMC+홍하이 월매출, 한국 반도체 수출은 수동)
    mops = state.setdefault("mops", {})
    try:
        y, m = month_add(TODAY.year, TODAY.month, -1)
        latest = None
        for _ in range(3):
            key = f"{y:04d}-{m:02d}"
            got = mops.get(key) or mops_try(y, m)
            if got:
                mops[key] = got
                latest = (y, m)
                break
            y, m = month_add(y, m, -1)
        if not latest:
            raise RuntimeError("최근 월매출 페이지가 없어요")
        for k in range(1, 17):
            yy, mm = month_add(latest[0], latest[1], -k)
            key = f"{yy:04d}-{mm:02d}"
            if key not in mops:
                got = mops_try(yy, mm)
                if got:
                    mops[key] = got
                time.sleep(0.5)
        for k in sorted(mops)[:-24]:
            del mops[k]
        months = sorted(mops)
        yoy = [(k, (mops[k]["2330"][0] + mops[k]["2317"][0]) / (mops[k]["2330"][2] + mops[k]["2317"][2]) - 1) for k in months]

        def u9_at(d):
            known = [(k, v) for k, v in yoy if dt.date(*month_add(int(k[:4]), int(k[5:]), 1), 10) <= d]
            if len(known) < 3:
                return "pending", None, None
            avg3 = [statistics.mean(v for _, v in known[j - 2:j + 1]) for j in range(2, len(known))]
            curv, peak = avg3[-1], max(avg3[-12:])
            gap = (peak - curv) * 100
            return ("firing" if gap >= 20 else "watch" if gap >= 10 else "quiet"), curv, peak
        st_series["U9"] = [u9_at(d)[0] for d in cal]
        s9, c9, p9 = u9_at(TODAY)
        ko = settings.get("korea_semis_yoy_3m")
        ko_note = "한국 반도체 수출은 공개 API가 없어 수동 입력이 필요해요(미입력)."
        if ko is not None:
            ks = "firing" if ko < 0 else "watch" if ko < 5 else "quiet"
            ko_note = f"한국 반도체 수출 3개월 평균 전년비 {ko:+.1f}% ({settings.get('korea_asof') or '날짜 미상'}, 수동 입력)."
            order = ["pending", "quiet", "watch", "firing"]
            s9 = max(s9, ks, key=order.index)
        lk = yoy[-1][0]
        cur["U9"] = dict(value=r1(c9 * 100) if c9 is not None else None, unit="%", value2=r1(p9 * 100) if p9 else None,
                         status=s9, asof=lk, threshold="12개월 고점보다 20%p 넘게 낮아지면 점등 (10%p는 주의)",
                         note=(f"TSMC+홍하이 합산 월매출의 3개월 평균 전년비 {c9 * 100:.1f}%, 12개월 고점 {p9 * 100:.1f}% "
                               f"(최근 {lk}). " if c9 is not None else "") + ko_note)
    except Exception as e:  # noqa: BLE001
        errors.append(f"U9 MOPS: {e}")
        st_series["U9"] = ["error"] * L
        cur["U9"] = dict(note=f"대만 월매출을 받지 못했어요 ({e})", threshold="12개월 고점보다 20%p 넘게 낮아지면 점등")

    # M10 우량·고위험 격차
    c4, nt = [ff(s) for s in CASH4], [ff(s) for s in NEO]
    sp10, ra, rb = [None] * L, [None] * L, [None] * L
    for i in range(60, L):
        a = [p[i] / p[i - 60] - 1 for p in c4 if p[i] and p[i - 60]]
        b = [p[i] / p[i - 60] - 1 for p in nt if p[i] and p[i - 60]]
        if len(a) == 4 and b:
            ra[i], rb[i] = statistics.mean(a), statistics.mean(b)
            sp10[i] = (ra[i] - rb[i]) * 100
    st_series["M10"] = recent_fire(["pending" if v is None else "firing" if v > 25 else "watch" if v > 12.5 else "quiet"
                                    for v in sp10])
    cur["M10"] = dict(value=r1(sp10[-1]), unit="%p", threshold="+25%p 넘으면 점등 (+12.5%p는 주의)",
                      note=(f"60거래일 수익률: 현금 여력 4사(MSFT·GOOGL·AMZN·META) {ra[-1] * 100:+.1f}%, "
                            f"네오클라우드 3사(CRWV·NBIS·IREN) {rb[-1] * 100:+.1f}%") if ra[-1] is not None else "데이터 부족")

    # M12 추세 붕괴 확산 (대체: 63거래일 이동평균 아래 비율)
    flags = []
    for s in COMPLEX:
        if s not in px:
            continue
        ds = sorted(px[s])
        cl = [px[s][d] for d in ds]
        # 하락 추세: 종가가 63거래일 평균 아래이고, 그 평균선도 10거래일 전보다 낮을 때
        below, run, smas = {}, sum(cl[:62]) if len(cl) >= 62 else 0, []
        for k in range(62, len(cl)):
            run += cl[k]
            if k >= 63:
                run -= cl[k - 63]
            smas.append(run / 63)
            if len(smas) > 10:
                below[ds[k]] = 1.0 if cl[k] < smas[-1] and smas[-1] < smas[-11] else 0.0
        flags.append(ffill(below, cal))
    sh12 = []
    for i in range(L):
        v = [f[i] for f in flags if f[i] is not None]
        sh12.append(100 * sum(v) / len(v) if len(v) >= 25 else None)
    st_series["M12"] = recent_fire(["pending" if v is None else "firing" if v >= 50 else "watch" if v >= 25 else "quiet"
                                    for v in sh12])
    nb = sum(1 for f in flags if f[-1] == 1.0)
    cur["M12"] = dict(value=r1(sh12[-1]), unit="%", threshold="50% 이상이면 점등 (25%는 주의)",
                      note=f"{len(flags)}종목 중 {nb}종목이 하락 추세예요 (63거래일 평균 아래, 평균선도 하락).")

    log("기준 확률 계산 중")
    # 2) 급락 기준선과 확률
    # 반도체지수(SOX)가 매주 마지막 거래일 종가에서 h거래일 안에 35% 넘게 떨어진 적이 있는 주의 비율
    sox = yahoo_daily("^SOX", period1=0)
    base, sox_from = base_rates(sox, DROP)

    # 3) 날짜별 상태 -> 단계, 점수, 확률
    # 과거 구간은 3거래일도 못 간 깜빡임을 앞 상태로 메운 뒤 계산한다 (마지막 상태는 그대로)
    codes = [c for c, _, _, _ in LIGHTS]
    deb = {c: debounce(st_series[c][hist_from:]) for c in codes}
    hist = []
    for j, i in enumerate(range(hist_from, L)):
        st = {c: deb[c][j] for c in codes}
        S = ledger(st)
        hz = hazard(base, F, S)
        hist.append(dict(date=cal[i], st=st, stage=stage_of(st), S=S, hz=hz))
    now_st = {}
    for c in codes:
        now_st[c] = cur[c].get("status") or st_series[c][-1]
    S = ledger(now_st)
    hz = hazard(base, F, S)
    stage = stage_of(now_st)
    asof = cal[-1]

    rows = []
    for k, (code, tier, name, method) in enumerate(LIGHTS):
        c = dict(cur[code])
        c.pop("status", None)
        c.setdefault("asof", asof.isoformat())
        rows.append(row(id=code, kind="light", tier=tier, code=code, name=name, status=now_st[code],
                        method=method, sort=k, **c))
    firing = [c for c in codes if now_st[c] == "firing"]
    watch = [c for c in codes if now_st[c] == "watch"]
    pending = [c for c in codes if now_st[c] in ("pending", "error")]
    sname, scond = STAGES[stage][1], STAGES[stage][2]
    rows += [
        row(id="sum_stage", kind="summary", name=sname, value=stage, note=scond, asof=asof.isoformat()),
        row(id="sum_firing", kind="summary", name="점등", value=len(firing), note=", ".join(firing) or "없음"),
        row(id="sum_watch", kind="summary", name="주의", value=len(watch), note=", ".join(watch) or "없음"),
        row(id="sum_pending", kind="summary", name="대기·오류", value=len(pending), note=", ".join(pending) or "없음"),
        row(id="sum_score", kind="summary", name="경고 점수", value=round(S, 3)),
        row(id="sum_asof", kind="summary", name="기준일", asof=asof.isoformat(),
            note=dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M KST 계산")),
    ]
    for key, label, h, _, _ in HORIZONS:
        p, mult = hz[key]
        rows.append(row(id=f"haz_{key}", kind="hazard", name=label, value=pct_h(p), unit="%",
                        value2=pct_h(base[key]), value3=round(mult, 2),
                        note=f"반도체지수가 {h}거래일 안에 이번 주 종가보다 35% 넘게 떨어질 확률"))
    rows += [
        row(id="par_F", kind="param", name="취약도(수동 입력)", value=F),
        row(id="par_drop", kind="param", name="급락 기준", value=DROP * 100, unit="%"),
        row(id="par_from", kind="param", name="기준 확률 계산 시작일", asof=sox_from.isoformat()),
    ]

    # 4) 그룹별 고점 대비 하락
    w0 = max(0, L - 252)
    for k, (gid, gname, mem) in enumerate(GROUPS):
        series = [ff(s) for s in mem if s in px]
        idx = []
        for i in range(w0, L):
            v = [p[i] / p[w0] for p in series if p[i] and p[w0]]
            idx.append(statistics.mean(v) if v else None)
        vals = [v for v in idx if v is not None]
        if not vals:
            continue
        dd = idx[-1] / max(vals) - 1
        r1m = idx[-1] / idx[-22] - 1 if len(idx) > 22 and idx[-22] else None
        r3m = idx[-1] / idx[-64] - 1 if len(idx) > 64 and idx[-64] else None
        rows.append(row(id=gid, kind="group", name=gname, value=r1(dd * 100), unit="%",
                        value2=r1(r1m * 100) if r1m is not None else None,
                        value3=r1(r3m * 100) if r3m is not None else None,
                        note=", ".join(mem) if len(mem) <= 8 else f"{len(mem)}종목 동일가중", sort=k))

    # 5) 날짜별 기록과 변화
    for h in hist:
        f = [c for c in codes if h["st"][c] == "firing"]
        rows.append(row(id="h_" + h["date"].isoformat(), kind="hist", date=h["date"].isoformat(), stage=h["stage"],
                        n_firing=len(f), n_watch=sum(1 for c in codes if h["st"][c] == "watch"),
                        haz_trend=pct_h(h["hz"]["trend"][0]), haz_tail=pct_h(h["hz"]["tail"][0]),
                        score=round(h["S"], 4), note=", ".join(f) or "없음"))
    # 확률 시뮬레이터: 하락 폭별 평소 확률 표와 기간별 가중치 계수
    for d, by_m in sim_grid(sox).items():
        rows.append(row(id=f"grid_{d}", kind="grid", name=f"-{d}% 평소 확률", value=d, unit="%",
                        note="1~12개월 안에 이 폭 넘게 떨어진 적이 있는 주의 비율(%)",
                        **{f"m{m}": round(v, 3) for m, v in by_m.items()}))
    for m in SIM_MONTHS:
        lf, ls = sim_weights(21 * m)
        rows.append(row(id=f"wt_{m}", kind="weight", name=f"{m}개월 가중치 계수", value=m,
                        value2=round(lf, 5), value3=round(ls, 5), note="value2는 취약도, value3은 경고 점수에 곱하는 계수"))
    changes = []
    dates = [h["date"].isoformat() for h in hist]
    for code, tier, name, _ in LIGHTS:
        seq = [h["st"][code] for h in hist]
        for j in range(1, len(seq)):
            s0, s1 = seq[j - 1], seq[j]
            if s0 != s1 and "error" not in (s0, s1):
                changes.append(row(id=f"log_{dates[j]}_{code}", kind="log", date=dates[j], code=code, name=name,
                                   tier=tier, status=s1, note=f"{STATUS_KO[s0]} → {STATUS_KO[s1]}"))
    seq = [h["stage"] for h in hist]
    for j in range(1, len(seq)):
        if seq[j] != seq[j - 1]:
            a, b = seq[j - 1], seq[j]
            changes.append(row(id=f"log_{dates[j]}_stage", kind="log", date=dates[j], code="단계", name="위험 단계",
                               stage=b, note=f"{a}단계 {STAGES[a][1]} → {b}단계 {STAGES[b][1]}"))
    changes.sort(key=lambda r: r["date"], reverse=True)
    rows += changes[:40]

    # 6) 거시 지표 (원래 발표 기관, 하이일드 스프레드만 FRED)
    rows += macro_rows(errors, state)

    meta = [
        {"label": "update.py", "value": open(os.path.abspath(__file__), encoding="utf-8").read(), "type": "code", "lang": "python"},
        {"label": "입력", "value": "Yahoo Finance 일별 종가(수정주가), SEC XBRL(엔비디아), Vast.ai H100 SXM 임대료(매일 기록), "
                                  "OpenRouter 주간 토큰과 모델 단가, 대만 MOPS 월매출(TSMC 2330, 홍하이 2317), "
                                  "거시 지표: 미 재무부 국채 수익률, Cboe VIX, 시카고 연은 NFCI, 연준 H.10 광의 달러지수, "
                                  "노동부 실업수당 청구, 노동통계국(BLS) 소비자물가와 실업률, 경제분석국(BEA) 실질 소비, "
                                  "애틀랜타 연은 GDPNow, FRED(하이일드 스프레드), settings.json(수동 값)"},
        {"label": "계산 시각", "value": dt.datetime.now(KST).isoformat(timespec="seconds")},
        {"label": "수집 오류", "value": "; ".join(errors) or "없음"},
    ]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "meta": meta}, f, ensure_ascii=False, separators=(",", ":"))
    state["last_run"] = dt.datetime.now(KST).isoformat(timespec="seconds")
    state["last_status"] = now_st
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    today = [f"{r['code']} {r['note']}" for r in changes if str(r.get("date")) == asof.isoformat()]
    print(json.dumps({"ok": True, "asof": asof.isoformat(), "stage": stage, "stage_name": STAGES[stage][1],
                      "firing": firing, "watch": watch, "changes_today": today,
                      "hazard": {k: pct_h(v[0]) for k, v in hz.items()}, "rows": len(rows), "errors": errors,
                      "out": OUT}, ensure_ascii=False))


def macro_rows(errors, state):
    log("거시 지표 받는 중")
    defs = macro_series(errors, state)
    log("거시 지표 끝")
    out = []

    def add(k, mid, name, fn, threshold):
        try:
            status, value, unit, note, asof = fn()
        except Exception as e:  # noqa: BLE001
            note = "데이터를 받지 못했어요" if isinstance(e, TypeError) else f"데이터를 받지 못했어요 ({e})"
            status, value, unit, asof = "error", None, None, None
        out.append(row(id=mid, kind="macro", name=name, status=status, value=value, unit=unit, note=note,
                       threshold=threshold, asof=asof, sort=k))

    def chg(s, days):
        last_d, last_v = s[-1]
        return last_v - on_or_before(s, last_d - dt.timedelta(days=days)), last_v, last_d

    def m_2y():
        s = defs["DGS2"]
        c, v, d = chg(s, 91)
        hi = max(x for day, x in s if (d - day).days <= 365)
        st = "firing" if v >= hi - 0.02 and c >= 0.40 else "watch" if c >= 0.20 or v >= hi - 0.10 else "quiet"
        return st, round(v, 2), "%", f"3개월 변화 {c * 100:+.0f}bp, 1년 최고 {hi:.2f}%", d.isoformat()

    def m_10y():
        c, v, d = chg(defs["DGS10"], 91)
        return ("firing" if c >= 0.50 else "watch" if c >= 0.25 else "quiet"), round(v, 2), "%", \
            f"3개월 변화 {c * 100:+.0f}bp", d.isoformat()

    def m_curve():
        c, v, d = chg(defs["T10Y2Y"], 91)
        st = "firing" if v <= 0 or c <= -0.50 else "watch" if v <= 0.25 or c <= -0.25 else "quiet"
        return st, round(v, 2), "%p", f"10년물 - 2년물. 3개월 변화 {c * 100:+.0f}bp", d.isoformat()

    def m_hy():
        c, v, d = chg(defs["BAMLH0A0HYM2"], 91)
        st = "firing" if c >= 1.0 or v >= 5.0 else "watch" if c >= 0.5 or v >= 4.5 else "quiet"
        return st, round(v, 2), "%", f"3개월 변화 {c * 100:+.0f}bp", d.isoformat()

    def m_vix():
        v_d, v = defs["VIXCLS"][-1]
        v3 = on_or_before(defs["VXVCLS"], v_d)
        ratio = v / v3
        st = "firing" if v >= 30 or ratio >= 1.0 else "watch" if v >= 22 or ratio >= 0.95 else "quiet"
        return st, round(v, 1), "", f"3개월 VIX {v3:.1f}, 단기÷3개월 {ratio:.2f}", v_d.isoformat()

    def m_claims():
        s = defs["ICSA"]
        ma = [statistics.mean(x for _, x in s[j - 3:j + 1]) for j in range(3, len(s))]
        low = min(ma[-26:])
        rise = ma[-1] / low - 1
        st = "firing" if rise >= 0.15 else "watch" if rise >= 0.075 else "quiet"
        return st, round(rise * 100, 1), "%", f"4주 평균 {ma[-1] / 1000:.0f}천 건, 26주 최저 {low / 1000:.0f}천 건 대비", s[-1][0].isoformat()

    def m_sahm():
        d, v = defs["SAHMREALTIME"][-1]
        return ("firing" if v >= 0.5 else "watch" if v >= 0.3 else "quiet"), round(v, 2), "%p", \
            "실업률 3개월 평균이 지난 12개월 최저보다 얼마나 올랐는지", d.isoformat()

    def m_nfci():
        d, v = defs["NFCI"][-1]
        return ("firing" if v > 0 else "watch" if v > -0.25 else "quiet"), round(v, 2), "", \
            "0보다 크면 평균보다 빡빡한 금융 여건", d.isoformat()

    def m_usd():
        s = defs["DTWEXBGS"]
        d, v = s[-1]
        c = v / on_or_before(s, d - dt.timedelta(days=91)) - 1
        return ("firing" if c >= 0.05 else "watch" if c >= 0.025 else "quiet"), round(c * 100, 1), "%", \
            f"광의 달러지수 {v:.1f}, 3개월 변화", d.isoformat()

    def yoy_series(s):
        # 같은 달끼리 날짜로 맞춘다. 발표가 빠진 달(예: 2025년 10월 물가)이 있어도 한 칸씩 밀리지 않게.
        m = dict(s)
        return [(d, v / m[month_shift(d, -12)] - 1) for d, v in s if month_shift(d, -12) in m]

    def d3m(y):
        # 최근 값과 3개월 전 값의 차이. 3개월 전 달이 비어 있으면 그 전 가장 가까운 달과 비교한다.
        last_d, last_v = y[-1]
        return last_v - on_or_before(y, month_shift(last_d, -3))

    def m_pce():
        y = yoy_series(defs["PCEC96"])
        d3 = d3m(y) * 100
        st = "firing" if d3 <= -0.5 else "watch" if d3 < 0 else "quiet"
        return st, round(y[-1][1] * 100, 1), "%", f"실질 소비 전년비, 3개월 전보다 {d3:+.1f}%p", y[-1][0].strftime("%Y-%m")

    add(0, "mac_2y", "2년물 금리", m_2y, "1년 최고 부근이면서 3개월 +40bp면 점등")
    add(1, "mac_10y", "10년물 금리", m_10y, "3개월 +50bp면 점등 (+25bp 주의)")
    add(2, "mac_curve", "장단기 금리차", m_curve, "역전되거나 3개월 -50bp면 점등")
    add(3, "mac_hy", "하이일드 스프레드", m_hy, "3개월 +100bp 또는 5% 이상이면 점등")
    add(4, "mac_vix", "변동성 지수", m_vix, "30 이상이거나 단기가 3개월보다 높으면 점등")
    add(5, "mac_claims", "실업수당 청구", m_claims, "4주 평균이 26주 최저보다 15% 높으면 점등")
    add(6, "mac_sahm", "삼의 법칙", m_sahm, "0.5%p 이상이면 점등 (0.3 주의)")
    add(7, "mac_nfci", "금융 여건 지수", m_nfci, "0보다 크면 점등 (-0.25 주의)")
    add(8, "mac_usd", "달러 강세", m_usd, "3개월 +5%면 점등 (+2.5% 주의)")
    add(9, "mac_pce", "실질 소비 둔화", m_pce, "전년비가 3개월 새 0.5%p 넘게 꺾이면 점등")

    try:
        g = yoy_series(defs["PCEC96"])
        p = yoy_series(defs["CPIAUCSL"])
        gd = d3m(g)
        idd = d3m(p)
        q = {(True, False): 1, (True, True): 2, (False, True): 3, (False, False): 4}[(gd > 0, idd > 0)]
        label = {1: "성장 가속 · 물가 둔화", 2: "성장 가속 · 물가 가속", 3: "성장 둔화 · 물가 가속", 4: "성장 둔화 · 물가 둔화"}[q]
        gdp = defs["GDPNOW"][-1] if defs["GDPNOW"] else None
        out.append(row(id="quad", kind="quad", name=label, value=q,
                       note=f"실질 소비 전년비 {g[-1][1] * 100:.1f}% (3개월 {gd * 100:+.1f}%p), "
                            f"소비자물가 전년비 {p[-1][1] * 100:.1f}% (3개월 {idd * 100:+.1f}%p)"
                            + (f". 애틀랜타 연은 GDP 나우캐스트 {gdp[1]:.1f}%" if gdp else ""),
                       asof=f"소비 {g[-1][0]:%Y-%m}, 물가 {p[-1][0]:%Y-%m}"))
    except Exception as e:  # noqa: BLE001
        errors.append(f"국면: {e}")
    return out


if __name__ == "__main__":
    main()
