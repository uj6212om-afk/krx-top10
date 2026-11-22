# -*- coding: utf-8 -*-
"""KRX TOP10 자동 추천: 수집 -> 조건 검사 -> A+B+C(85점) 순위 -> 솔라피 문자.

기존 ChatGPT 작업(krx_top10_daily.py, update_flows.py, send_top10_sms.py, retry_top10.py)을
한 파일로 합친 것. 조건과 점수 계산식은 기존 그대로다.

사용법
  python krx_top10.py                 # 순위만 계산하고 문자 미리보기 (발송 안 함)
  python krx_top10.py --send          # 조건이 맞으면 문자 발송
  python krx_top10.py --send --wait 60  # 오늘 데이터가 아직 없으면 15분 간격으로 최대 60분 재시도
  python krx_top10.py --offline --date 2026-11-18  # 캐시만으로 과거 날짜 시험
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import requests

KST = dt.timezone(dt.timedelta(hours=9))
ROOT = Path(os.getenv("KRX_HOME", Path(__file__).resolve().parent))
CACHE = ROOT / "cache"
OUT = ROOT / "results"
SENT = ROOT / "sent_records"
FLOW_FILE = ROOT / "data" / "foreign_flows.csv"

KRX_URLS = {
    "KOSPI": "https://data-dbg.krx.co.kr/svc/apis/sto/stk_bydd_trd",
    "KOSDAQ": "https://data-dbg.krx.co.kr/svc/apis/sto/ksq_bydd_trd",
}
FLOW_URL = os.getenv(
    "FLOW_CSV_URL",
    "https://raw.githubusercontent.com/james-brand/korea-market-data/main/data/foreign-flows-aggregates.csv",
)
FLOW_FIELDS = ("f_1d_sh", "f_5d_sh", "f_20d_sh", "i_1d_sh", "i_5d_sh", "i_20d_sh")
LOOKBACK_DAYS = 290  # 달력일. 120거래일 평균 + 20일 급증 기준선에 충분
TOP_N = 10


def log(*a):
    print(dt.datetime.now(KST).strftime("%H:%M:%S"), *a, flush=True)


def num(x):
    try:
        return float(str(x).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def avg(v):
    return sum(v) / len(v) if v else None


def pct(a, b):
    return round((a / b - 1) * 100, 2) if a is not None and b and b > 0 else None


# ───────────────────────── 1. KRX 가격 수집 ─────────────────────────
def fetch_day(session, market, d, key, offline):
    p = CACHE / f"{market}_{d:%Y%m%d}.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data
        except ValueError:
            pass
    if offline:
        return []  # 캐시에 없는 날은 휴장일로 간주
    if not key:
        raise RuntimeError(f"{d} {market} 캐시 없음. KRX_AUTH_KEY 를 설정하세요.")
    for retry in range(3):
        try:
            r = session.get(KRX_URLS[market], params={"basDd": d.strftime("%Y%m%d")},
                            headers={"AUTH_KEY": key, "Accept": "application/json"}, timeout=30)
            if r.status_code in (401, 403):
                raise RuntimeError("KRX API 인증/권한 오류 (401/403). 키와 서비스 신청 상태를 확인하세요.")
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict) or not isinstance(data.get("OutBlock_1"), list):
                raise RuntimeError("KRX 응답 형식 변경")
            rows = data["OutBlock_1"]
            if rows:  # 빈 응답(휴장일·미발표)은 캐시하지 않는다
                CACHE.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            return rows
        except requests.RequestException as e:
            if retry == 2:
                raise RuntimeError(f"{d} {market} 통신 실패: {e}")
            time.sleep(2 * (retry + 1))
    return []


def load_prices(end: dt.date, offline: bool):
    key = os.getenv("KRX_AUTH_KEY", "").strip()
    start = end - dt.timedelta(days=LOOKBACK_DAYS)
    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    days = [d for d in days if d.weekday() < 5]
    session = requests.Session()
    prices = defaultdict(dict)
    for d in days:
        for market in KRX_URLS:
            for r in fetch_day(session, market, d, key, offline):
                code = str(r.get("ISU_CD", "")).strip()
                if len(code) == 6 and code.isdigit():
                    prices[code][d] = {**r, "_market": market}
    if not prices:
        raise RuntimeError("가격 자료가 없습니다. 인증키/캐시를 확인하세요.")
    latest = max(max(v.keys()) for v in prices.values())
    return prices, latest


# ───────────────────────── 2. 외국인·기관 수급 CSV ─────────────────────────
def update_flows() -> dt.date:
    """제3자 공개 CSV를 받아 검증 후 저장. 기준일을 돌려준다."""
    r = requests.get(FLOW_URL, timeout=60)
    r.raise_for_status()
    text = r.content.decode("utf-8-sig")
    lines = text.splitlines()
    m = re.search(r"as of (\d{4}-\d{2}-\d{2})", lines[0] if lines else "")
    if not m:
        raise ValueError("수급 CSV 기준일 표기 없음")
    reader = csv.DictReader(io.StringIO("\n".join(lines[1:])))
    if not set(("ticker",) + FLOW_FIELDS).issubset(reader.fieldnames or []):
        raise ValueError("수급 CSV 필수 열 누락")
    n = sum(1 for _ in reader)
    if not 2000 <= n <= 5000:
        raise ValueError(f"수급 CSV 행수 비정상: {n}")
    FLOW_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FLOW_FILE.with_suffix(".tmp")
    tmp.write_bytes(r.content)
    os.replace(tmp, FLOW_FILE)
    return dt.date.fromisoformat(m.group(1))


def load_flows(latest: dt.date, expected: dt.date | None = None):
    """기준일이 가격 기준일(장중 모드는 직전 거래일)과 같을 때만 사용."""
    expected = expected or latest
    if not FLOW_FILE.is_file():
        return {}, "수급 CSV 없음"
    with FLOW_FILE.open("r", encoding="utf-8-sig", newline="") as f:
        first = f.readline()
        m = re.search(r"as of (\d{4}-\d{2}-\d{2})", first)
        if not m:
            return {}, "수급 CSV 기준일 표기 없음"
        flow_date = dt.date.fromisoformat(m.group(1))
        if flow_date != expected:
            return {}, f"수급 기준일 {flow_date} / 필요 기준일 {expected} 불일치"
        result = {}
        for r in csv.DictReader(f):
            code = (r.get("ticker") or "").strip().zfill(6)
            try:
                result[code] = {k: int((r.get(k) or "").replace(",", "").strip()) for k in FLOW_FIELDS}
            except ValueError:
                continue  # 값 누락 종목은 제외
    if len(result) < 2000:
        return {}, f"수급 CSV 유효 종목 부족: {len(result)}"
    return result, f"{flow_date} 기준 {len(result)}종목 (제3자 데이터)"


def flow_score(flow) -> int:
    """B/30: 외국인·기관 각각 1일 순매수>0 3점, 5일>0 6점, 20일>0 6점."""
    return sum(w for p in ("f", "i") for period, w in ((1, 3), (5, 6), (20, 6))
               if flow[f"{p}_{period}d_sh"] > 0)


# ───────────────────────── 3. 조건 검사 (A, C 점수) ─────────────────────────
def analyze(code, records, latest):
    rr = sorted((d, r) for d, r in records.items()
                if num(r.get("TDD_CLSPRC")) and num(r.get("TDD_CLSPRC")) > 0)
    if not rr or rr[-1][0] != latest:
        return None
    closes = [num(r["TDD_CLSPRC"]) for _, r in rr]
    if len(closes) < 121:
        return None
    dates = [d for d, _ in rr]
    m20, m60, m120 = avg(closes[-20:]), avg(closes[-60:]), avg(closes[-120:])
    m60prev = avg(closes[-65:-5])
    # 조건1: 월간(20거래일) 수익률 0% 이상 3% 미만
    month = pct(closes[-1], closes[-21])
    if month is None or not (0 <= month < 3):
        return None
    # 조건2: 최근 20거래일 중 거래량이 직전 20일 평균의 3배 이상인 날
    events = []
    for i in range(max(20, len(rr) - 20), len(rr)):
        vol = num(rr[i][1].get("ACC_TRDVOL"))
        prev = [num(x[1].get("ACC_TRDVOL")) for x in rr[i - 20:i]]
        if vol is None or any(v is None for v in prev):
            continue
        base = avg(prev)
        if base and base > 0 and vol / base >= 3:
            events.append((vol / base, i))
    if not events:
        return None
    ratio, i = max(events)
    post = pct(closes[-1], closes[i])
    amount = num(rr[i][1].get("ACC_TRDVAL"))
    price = closes[-1]
    a = ((8 if price >= m20 else 0) + (7 if price >= m60 else 0) + (5 if price >= m120 else 0)
         + (5 if m60 > m60prev else 0))
    c = ((12 if post >= 3 else 8 if post >= 0 else 3 if post >= -3 else 0)
         + (10 if ratio >= 5 else 6)
         + (8 if amount and amount >= 10_000_000_000 else 5 if amount and amount >= 1_000_000_000 else 0))
    return dict(code=code, name=str(rr[-1][1].get("ISU_NM", "")), market=rr[-1][1].get("_market", ""),
                month=month, ratio=round(ratio, 2), spike=dates[i], post=post, postdays=len(rr) - i - 1,
                close=price, amount=amount, A=a, C=c, partial=a + c)


def is_common_stock(name: str, code: str) -> bool:
    """ETF·ETN·스팩·우선주 등 제외 (기존엔 '별도 확인 필요'였던 부분)."""
    if code[-1] != "0":
        return False
    bad = ("스팩", "ETN", "KODEX", "TIGER", "KBSTAR", "RISE", "ACE ", "SOL ", "HANARO", "ARIRANG",
           "KOSEF", "PLUS ", "리츠", "인프라")
    return not any(b in name for b in bad)


BAD_SECTIONS = ("관리종목", "투자주의환기", "SPAC")  # 코스닥 소속부 표기


def is_excluded_section(rec) -> bool:
    return any(b in str(rec.get("SECT_TP_NM", "")) for b in BAD_SECTIONS)


def rank(prices, latest, flow_expected=None):
    cands = [x for code, r in prices.items()
             if not is_excluded_section(r.get(latest, {}))
             and (x := analyze(code, r, latest)) and is_common_stock(x["name"], code)]
    flows, status = load_flows(latest, flow_expected)
    if not flows:
        return cands, [], status, False
    missing = [x for x in cands if x["code"] not in flows]
    rows = [x for x in cands if x["code"] in flows]
    for x in rows:
        x["flow"] = flows[x["code"]]
        x["B"] = flow_score(x["flow"])
        x["score"] = x["partial"] + x["B"]
    rows.sort(key=lambda x: (-x["score"], -x["ratio"], -(x["amount"] or 0), x["code"]))
    status += f" / 조건충족 {len(cands)}종목 중 수급확인 {len(rows)}종목"
    return rows, missing, status, True


# ───────────────────────── 4. 결과 저장 · 문자 ─────────────────────────
def save_report(rows, latest, status):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"KRX_TOP10_{latest:%Y%m%d}.csv"
    cols = ["순위", "종목코드", "종목명", "시장", "점수(85)", "A(25)", "B(30)", "C(30)", "월간수익률%",
            "거래량배율", "급증일", "급증후수익률%", "급증일거래대금(억)", "외국인5일(주)", "기관5일(주)"]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([f"# {latest} 기준 / {status}"])
        w.writerow(cols)
        for j, x in enumerate(rows, 1):
            fl = x.get("flow", {})
            w.writerow([j, x["code"], x["name"], x["market"], x.get("score"), x["A"], x.get("B"), x["C"],
                        x["month"], x["ratio"], x["spike"].isoformat(), x["post"],
                        round((x["amount"] or 0) / 1e8), fl.get("f_5d_sh"), fl.get("i_5d_sh")])
    return path


def industry_lookup():
    """업종 표시는 선택 기능. FinanceDataReader 가 없거나 실패하면 생략."""
    try:
        import FinanceDataReader as fdr
        info = fdr.StockListing("KRX-DESC")
        info["Code"] = info["Code"].astype(str).str.zfill(6)
        info = info.drop_duplicates("Code").set_index("Code")
        return lambda code: str(info.loc[code].get("Sector") or "")[:12] if code in info.index else ""
    except Exception:
        return lambda code: ""


def build_message(rows, latest, intraday=False):
    ind = industry_lookup()
    when = f"{latest:%m/%d} {dt.datetime.now(KST):%H:%M} 장중" if intraday else f"{latest:%m/%d} 장마감"
    lines = [f"[KRX TOP{min(TOP_N, len(rows))}] {when} 기준", "A+B+C 85점 만점", ""]
    for j, x in enumerate(rows[:TOP_N], 1):
        sector = ind(x["code"])
        lines.append(f"{j}. {x['name']} {x['score']}점 ({x['market']})")
        lines.append(f"  거래량{x['ratio']:.1f}배 월{x['month']:+.1f}%" + (f" {sector}" if sector else ""))
    lines += ["", "※ 탐색용 잠정순위, 투자 판단은 본인 책임"]
    return "\n".join(lines)


def send_sms(text, latest, force=False, tag="TOP10"):
    SENT.mkdir(parents=True, exist_ok=True)
    record = SENT / f"{tag}_{latest:%Y%m%d}.txt"
    if record.exists() and not force:
        log("이미 발송한 날짜라 건너뜀:", latest)
        return
    required = ["SOLAPI_API_KEY", "SOLAPI_API_SECRET", "SOLAPI_FROM", "SOLAPI_TO"]
    if missing := [k for k in required if not os.getenv(k)]:
        raise RuntimeError(f"문자 설정값 없음: {', '.join(missing)}")
    from solapi import SolapiMessageService
    from solapi.model import RequestMessage

    service = SolapiMessageService(api_key=os.environ["SOLAPI_API_KEY"],
                                   api_secret=os.environ["SOLAPI_API_SECRET"])
    ids = []
    for to in os.environ["SOLAPI_TO"].split(","):  # 여러 번호는 쉼표로
        res = service.send(RequestMessage(from_=os.environ["SOLAPI_FROM"].replace("-", ""),
                                          to=to.strip().replace("-", ""), text=text, subject="KRX TOP10"))
        ids.append(str(res.group_info.group_id))
    record.write_text("\n".join(ids), encoding="utf-8")
    log("문자 발송 완료:", ", ".join(ids))


# ───────────────────────── 5. 실행 ─────────────────────────
def target_session(now: dt.datetime) -> dt.date | None:
    """오늘이 거래일이면 오늘, 아니면 None. (exchange_calendars 없으면 평일로 판단)"""
    today = now.date()
    try:
        import exchange_calendars as xc
        return today if xc.get_calendar("XKRX").is_session(today.isoformat()) else None
    except ImportError:
        return today if today.weekday() < 5 else None


def previous_session(day: dt.date) -> dt.date:
    try:
        import exchange_calendars as xc
        return xc.get_calendar("XKRX").date_to_session(day.isoformat(), direction="previous").date()
    except ImportError:
        while day.weekday() >= 5:
            day -= dt.timedelta(days=1)
        return day


def run_once(end, offline, require_date):
    flow_note = ""
    if not offline:
        try:
            flow_note = f"수급 CSV {update_flows()} 기준 받음"
        except Exception as e:
            flow_note = f"수급 CSV 갱신 실패: {e}"
    log(flow_note or "오프라인: 저장된 수급 CSV 사용")
    prices, latest = load_prices(end, offline)
    log(f"가격 최신일 {latest}, 종목 {len(prices)}개")
    if require_date and latest != require_date:
        return None, f"KRX 가격이 아직 {require_date} 자료가 아님 (최신 {latest})"
    rows, missing, status, has_b = rank(prices, latest)
    if not has_b:
        return None, f"수급 미일치로 85점 순위 불가: {status}"
    return (rows, latest, status), None


# ───────────────────────── 장중 모드 (한국투자증권 Open API) ─────────────────────────
KIS_URL = "https://openapi.koreainvestment.com:9443"


def kis_quotes(codes, calls_per_sec=None, budget_sec=None, extra_rank=None, allowed=None):
    """종목별 현재가·누적거래량·거래대금·종목상태. {code: dict}

    먼저 삼성전자로 한 번 시험해서 키·권한 문제면 바로 이유를 보여주고 멈춘다.
    초당 호출 초과(EGW00201)만 재시도하고, 연속 실패가 많거나 시간 예산을 넘기면 중단한다.
    """
    calls_per_sec = calls_per_sec or float(os.getenv("KIS_RPS", "15"))
    budget_sec = budget_sec or float(os.getenv("KIS_BUDGET_SEC", "720"))
    key, secret = os.environ["KIS_APP_KEY"].strip(), os.environ["KIS_APP_SECRET"].strip()
    s = requests.Session()
    r = s.post(f"{KIS_URL}/oauth2/tokenP", timeout=15,
               json={"grant_type": "client_credentials", "appkey": key, "appsecret": secret})
    if not r.ok or "access_token" not in r.text:
        raise RuntimeError(f"한국투자 토큰 발급 실패 {r.status_code}: {r.text[:300]}")
    headers = {"authorization": f"Bearer {r.json()['access_token']}", "appkey": key,
               "appsecret": secret, "tr_id": "FHKST01010100", "custtype": "P"}
    state = {"gap": 1.0 / calls_per_sec, "base": 1.0 / calls_per_sec, "last": 0.0, "throttled": 0}

    def call(code):
        for attempt in range(3):
            wait = state["gap"] - (time.monotonic() - state["last"])
            if wait > 0:
                time.sleep(wait)
            state["last"] = time.monotonic()
            try:
                r = s.get(f"{KIS_URL}/uapi/domestic-stock/v1/quotations/inquire-price", headers=headers,
                          params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code}, timeout=10)
            except requests.RequestException as e:
                last_err = str(e)
                time.sleep(0.5)
                continue
            if "EGW00201" in r.text:  # 초당 호출 초과 → 속도를 낮춘다
                state["throttled"] += 1
                state["ok"] = 0
                state["gap"] = min(state["gap"] * 1.3, 1.0)
                time.sleep(0.2)
                continue
            state["ok"] = state.get("ok", 0) + 1
            if state["ok"] >= 40 and state["gap"] > state["base"]:  # 한동안 괜찮으면 다시 조금 빠르게
                state["gap"] = max(state["base"], state["gap"] / 1.15)
                state["ok"] = 0
            try:
                data = r.json()
            except ValueError:
                return None, f"HTTP {r.status_code}: {r.text[:200]}"
            if data.get("rt_cd") != "0":
                return None, f"{data.get('msg_cd')}: {data.get('msg1')}"
            return data.get("output") or {}, None
        return None, "재시도 초과"

    if extra_rank is not None:
        bands = [("", "2000"), ("2000", "5000"), ("5000", "10000"), ("10000", "30000"),
                 ("30000", "100000"), ("100000", "")]  # 가격대별로 나눠 30개 제한을 넓힌다
        for iscd, (lo, hi) in [(m, b) for m in ("0001", "1001") for b in bands]:  # 코스피, 코스닥
            try:
                rr = s.get(f"{KIS_URL}/uapi/domestic-stock/v1/quotations/volume-rank",
                           headers={**headers, "tr_id": "FHPST01710000"}, timeout=10, params={
                               "FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "20171",
                               "FID_INPUT_ISCD": iscd, "FID_DIV_CLS_CODE": "1", "FID_BLNG_CLS_CODE": "1",
                               "FID_TRGT_CLS_CODE": "111111111", "FID_TRGT_EXLS_CLS_CODE": "0000000000",
                               "FID_INPUT_PRICE_1": lo, "FID_INPUT_PRICE_2": hi, "FID_VOL_CNT": "",
                               "FID_INPUT_DATE_1": ""})
                got = [x.get("mksc_shrn_iscd") for x in (rr.json().get("output") or [])]
                extra_rank.extend(c for c in got if c)
                time.sleep(0.3)
            except Exception as e:
                log("거래증가율 순위 조회 실패(무시):", e)
        extra_rank[:] = list(dict.fromkeys(extra_rank))
        log(f"오늘 거래증가율 상위 {len(extra_rank)}종목 추가 확인")

    t0 = time.monotonic()
    o, err = call("005930")
    log(f"한국투자 시험 호출 {time.monotonic() - t0:.2f}초", err or "성공")
    if err:
        raise RuntimeError(f"한국투자 현재가 조회 실패: {err}")

    if extra_rank:
        ok = allowed if allowed is not None else set(codes)
        codes = list(dict.fromkeys([c for c in extra_rank if c in ok] + list(codes)))
    out, fails, consecutive, last_err = {}, 0, 0, ""
    t0 = time.monotonic()
    for n, code in enumerate(codes, 1):
        o, err = call(code)
        price = num((o or {}).get("stck_prpr"))
        if price and price > 0:
            consecutive = 0
            out[code] = dict(price=price, vol=num(o.get("acml_vol")) or 0,
                             val=num(o.get("acml_tr_pbmn")) or 0, eps=num(o.get("eps")),
                             status=str(o.get("iscd_stat_cls_code") or ""),
                             warn=str(o.get("mrkt_warn_cls_code") or "00"))
        else:
            fails += 1
            consecutive += 1
            last_err = err or "가격 없음"
            if consecutive >= 30:
                raise RuntimeError(f"한국투자 연속 실패 30건, 마지막 오류 {last_err}")
        if n % 250 == 0:
            rate = n / (time.monotonic() - t0)
            log(f"  현재가 {n}/{len(codes)} (초당 {rate:.1f}건, 실패 {fails}, 속도제한 {state['throttled']})")
        if time.monotonic() - t0 > budget_sec:
            log(f"  시간 예산 {budget_sec:.0f}초 초과로 {n}/{len(codes)}에서 중단")
            break
    log(f"현재가 조회 완료 {len(out)}/{len(codes)}, {time.monotonic() - t0:.0f}초, 실패 {fails}"
        + (f" (마지막 오류 {last_err})" if fails else ""))
    return out


def had_recent_spike(records, days=19) -> bool:
    rr = sorted((d, r) for d, r in records.items() if num(r.get("TDD_CLSPRC")))
    if len(rr) < 120:
        return False
    vols = [num(r.get("ACC_TRDVOL")) or 0 for _, r in rr]
    for i in range(max(20, len(vols) - days), len(vols)):
        base = sum(vols[i - 20:i]) / 20
        if base > 0 and vols[i] / base >= 3:
            return True
    return False


def run_intraday(today: dt.date):
    """어제까지 KRX 일봉 + 오늘 장중 현재가로 순위. 수급은 직전 거래일 마감 기준."""
    prev = previous_session(today - dt.timedelta(days=1))
    try:
        log(f"수급 CSV {update_flows()} 기준 받음")
    except Exception as e:
        log(f"수급 CSV 갱신 실패: {e}")
    prices, latest = load_prices(prev, offline=False)
    if latest != prev:
        return None, f"KRX 가격이 {prev} 까지 없음 (최신 {latest})"
    all_codes = [c for c, r in prices.items() if prev in r and not is_excluded_section(r[prev])]
    # 조회 수를 줄이려고 최근 19거래일 안에 거래량 3배 급증이 있었던 종목만 먼저 고른다.
    # 오늘 처음 급증한 종목은 한국투자 '거래증가율 순위'로 보충한다.
    codes = [c for c in all_codes if had_recent_spike(prices[c])]
    extra = []
    log(f"직전 거래일 {prev}, 전체 {len(all_codes)}종목 중 최근 급증 {len(codes)}종목 현재가 조회")
    quotes = kis_quotes(codes, extra_rank=extra, allowed=set(all_codes))
    if len(quotes) < len(codes) * 0.9:
        return None, f"현재가 조회 실패가 많음 ({len(quotes)}/{len(codes)})"
    # 관리종목(51)·투자위험(52)·투자경고(53)·거래정지(58), 시장경고 제외 (EXCLUDE_LOSS=1 이면 적자도)
    drop_loss = os.getenv("EXCLUDE_LOSS", "0") == "1"
    dropped = 0
    for code, q in quotes.items():
        if (q["status"] in ("51", "52", "53", "58") or q["warn"] not in ("", "00")
                or (drop_loss and (q["eps"] is None or q["eps"] <= 0))):
            dropped += 1
            continue
        y = prices[code][prev]
        prices[code][today] = {**y, "TDD_CLSPRC": q["price"], "ACC_TRDVOL": q["vol"], "ACC_TRDVAL": q["val"]}
    log(f"관리·경고·적자 등으로 {dropped}종목 제외")
    rows, missing, status, has_b = rank(prices, today, flow_expected=prev)
    if not has_b:
        return None, f"수급 미일치로 85점 순위 불가: {status}"
    return (rows, today, status + f" / 가격은 {dt.datetime.now(KST):%H:%M} 장중값"), None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true", help="문자 발송")
    ap.add_argument("--force", action="store_true", help="이미 보낸 날짜도 다시 발송")
    ap.add_argument("--wait", type=int, default=0, help="데이터 대기 최대 분 (15분 간격 재시도)")
    ap.add_argument("--offline", action="store_true", help="캐시와 저장된 CSV만 사용")
    ap.add_argument("--date", help="기준일 YYYY-MM-DD (기본: 오늘)")
    ap.add_argument("--intraday", action="store_true", help="장중 현재가로 계산 (한국투자 API 필요)")
    ap.add_argument("--start-at", help="HH:MM (KST)까지 기다렸다가 시작")
    args = ap.parse_args()

    if args.start_at:
        h, m = map(int, args.start_at.split(":"))
        start = dt.datetime.now(KST).replace(hour=h, minute=m, second=0, microsecond=0)
        if (secs := (start - dt.datetime.now(KST)).total_seconds()) > 0:
            log(f"{args.start_at} 까지 {secs / 60:.0f}분 대기")
            time.sleep(secs)
    now = dt.datetime.now(KST)
    if args.date:
        end = require = dt.date.fromisoformat(args.date)
    else:
        require = target_session(now)
        if require is None:
            if args.send:
                log("오늘은 휴장일이라 종료합니다.")
                return
            require = previous_session(now.date())
            log(f"오늘은 휴장일이라 직전 거래일 {require} 기준으로 미리보기합니다.")
        end = require

    deadline = time.monotonic() + args.wait * 60
    while True:
        if args.intraday:
            result, why = run_intraday(require)
        else:
            result, why = run_once(end, args.offline, require)
        if result or time.monotonic() + 15 * 60 > deadline:
            break
        log("대기:", why, "→ 15분 뒤 재시도")
        time.sleep(15 * 60)

    if not result:
        log("발송 중단:", why)  # 오래된 데이터로 대신 보내지 않는다 (기존 원칙)
        sys.exit(2 if args.send else 0)

    rows, latest, status = result
    if len(rows) < 1:
        log("수급까지 통과한 후보가 없습니다.")
        return
    path = save_report(rows, latest, status)
    msg = build_message(rows, latest, args.intraday)
    log(status)
    log("결과 파일:", path)
    print("\n===== 문자 내용 =====\n" + msg + "\n====================")
    if args.send and args.intraday and dt.datetime.now(KST).strftime("%H:%M") > "15:20":
        log("15:20이 지나 장중 매수에 늦어 발송하지 않습니다.")
        sys.exit(2)
    if args.send:
        send_sms(msg, latest, args.force, "INTRA" if args.intraday else "TOP10")
    else:
        log("미리보기만 했습니다. 실제 발송은 --send")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("실행 실패:", e, file=sys.stderr)
        sys.exit(1)
