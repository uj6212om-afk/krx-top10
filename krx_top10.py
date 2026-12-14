# -*- coding: utf-8 -*-
"""KRX TOP10 자동 추천: 수집 -> 조건 검사 -> V1+B(70점) 순위 -> 솔라피 문자.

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
PICKS_FILE = ROOT / "records" / "picks.csv"  # 보낸 추천 기록 (저장소에 커밋해 보존)
COST = 0.0025  # 왕복 비용 가정: 수수료+세금+체결 차이
LAST_PRICES: dict = {}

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
MIN_VALUE_TODAY = float(os.getenv("TOP10_MIN_VALUE", "10")) * 1e8  # 당일 거래대금 하한(억). 체결 어려운 종목 제외
MKT_WEAK = float(os.getenv("MKT_WEAK", "-1.5"))  # 보통주 평균 등락률이 이 % 이하면 '시장 약세' 경고
BUY_RULE = "※ 하루 최대 3종목, 종목마다 같은 금액"
MARKET = {}  # 이번 실행의 시장 평균 등락률 (문자 경고용)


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
        ok_dates = expected if isinstance(expected, (set, tuple, list)) else {expected}
        if flow_date not in ok_dates:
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
    since = len(rr) - i - 1
    fluc = pct(price, closes[-2]) or 0.0                                   # 당일 등락률
    cap_prev = num(rr[-2][1].get("MKTCAP")) or num(rr[-1][1].get("MKTCAP")) or 0
    cap = cap_prev * price / closes[-2] if closes[-2] else cap_prev        # 장중에도 맞게 환산
    v1 = score_v1(since, post, ratio, amount or 0, cap, fluc)
    return dict(code=code, name=str(rr[-1][1].get("ISU_NM", "")), market=rr[-1][1].get("_market", ""),
                val_today=num(rr[-1][1].get("ACC_TRDVAL")) or 0, month=month, ratio=round(ratio, 2), spike=dates[i], post=post, postdays=since,
                close=price, amount=amount, cap=cap, fluc=fluc, A=a, C=c, V1=v1, partial=v1)


def score_v1(since, post, ratio, amount, cap, fluc) -> int:
    """V1(40점): 2024~2026 2년 과거 시험에서 두 기간 모두 방향이 같았던 특징만 사용.
    (기존 A·C 점수는 과거 시험에서 시장보다 못해 순위에서 뺐고, 결과 파일에만 참고로 남긴다)"""
    s = 10 if since <= 2 else 5 if since <= 9 else 0                       # 거래량 급증이 최근일수록
    s += 8 if 0 <= post < 3 else 4 if -3 <= post < 0 else 2 if 3 <= post < 10 else 0  # 급증 후 과열 X
    s += 6 if ratio < 5 else 2                                             # 지나친 급증은 덜 줌
    s += 4 if amount < 10_000_000_000 else 0                               # 급증일 거래대금 100억 미만
    s += 6 if cap >= 1e12 else 2 if cap >= 2e11 else 0                     # 시가총액
    s += 6 if fluc >= 3 else 0                                             # 당일 강세
    return s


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
             and (x := analyze(code, r, latest)) and is_common_stock(x["name"], code)
             and x["val_today"] >= MIN_VALUE_TODAY]
    flows, status = load_flows(latest, flow_expected)
    if not flows:
        return cands, [], status, False
    missing = [x for x in cands if x["code"] not in flows]
    rows = [x for x in cands if x["code"] in flows]
    for x in rows:
        x["flow"] = flows[x["code"]]
        x["B"] = flow_score(x["flow"])
        x["score"] = x["partial"] + x["B"]
    rows.sort(key=lambda x: (-x["score"], -x["cap"], x["code"]))
    status += f" / 조건충족 {len(cands)}종목 중 수급확인 {len(rows)}종목"
    return rows, missing, status, True


# ───────────────────────── 4. 결과 저장 · 문자 ─────────────────────────
def save_report(rows, latest, status):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"KRX_TOP10_{latest:%Y%m%d}.csv"
    cols = ["순위", "종목코드", "종목명", "시장", "점수(70)", "V1(40)", "B(30)", "구A(25)", "구C(30)", "월간수익률%",
            "거래량배율", "급증일", "급증후수익률%", "급증일거래대금(억)", "외국인5일(주)", "기관5일(주)"]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([f"# {latest} 기준 / {status}"])
        w.writerow(cols)
        for j, x in enumerate(rows, 1):
            fl = x.get("flow", {})
            w.writerow([j, x["code"], x["name"], x["market"], x.get("score"), x["V1"], x.get("B"), x["A"], x["C"],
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


def market_change(prices, day):
    """보통주 평균 등락률(%): 종목마다 day 와 그 직전 거래일 종가 비교. 장중이면 day 값이 현재가."""
    v = []
    for code, r in prices.items():
        if day not in r:
            continue
        prev = [d for d in r if d < day]
        if not prev or not is_common_stock(str(r[day].get("ISU_NM", "")), code):
            continue
        a, b = num(r[day].get("TDD_CLSPRC")), num(r[max(prev)].get("TDD_CLSPRC"))
        if a and b and abs(a / b - 1) < 0.35:
            v.append((a / b - 1) * 100)
    return sum(v) / len(v) if v else None


def market_line(chg):
    """시장 약세 경고 줄 (없으면 빈 목록). 과거 시험: 시장 하락일 신호는 승률이 6~10%p 낮았음."""
    if chg is None or chg > MKT_WEAK:
        return []
    return [f"⚠ 시장 약세(보통주 평균 {chg:+.1f}%): 오늘은 신규 매수 쉬거나 비중 절반"]


def build_message(rows, latest, intraday=False):
    ind = industry_lookup()
    when = f"{latest:%m/%d} {dt.datetime.now(KST):%H:%M} 장중" if intraday else f"{latest:%m/%d} 장마감"
    lines = [f"[KRX TOP{min(TOP_N, len(rows))}] {when} 기준", "관찰용 목록. 매수는 ★TOP3만, 5일 보유",
             *market_line(MARKET.get("chg")), ""]
    for j, x in enumerate(rows[:TOP_N], 1):
        sector = ind(x["code"])
        lines.append(f"{'★' if j <= 3 else ''}{j}. {x['name']} {x['score']}점 ({x['market']})")
        lines.append(f"  거래량{x['ratio']:.1f}배 월{x['month']:+.1f}% 대금{x['val_today'] / 1e8:,.0f}억"
                     + (f" {sector}" if sector else ""))
    lines += ["", BUY_RULE, "※ 탐색용 잠정순위, 투자 판단은 본인 책임"]
    return "\n".join(lines)


class VultrTunnel:
    """솔라피는 허용 IP(Vultr 서버)에서 온 요청만 받는다. GitHub 실행 서버는 IP가 매번 바뀌므로
    VULTR_HOST 가 설정돼 있으면 Vultr로 SSH SOCKS 터널을 열어 솔라피 요청만 그쪽으로 보낸다."""

    def __init__(self):
        self.proc = None

    def __enter__(self):
        host = os.getenv("VULTR_HOST", "").strip()
        if not host:
            return self
        import socket
        import subprocess
        key = os.getenv("VULTR_SSH_KEY_FILE", str(Path.home() / ".ssh" / "vultr_key"))
        port = int(os.getenv("VULTR_SOCKS_PORT", "1080"))
        self.proc = subprocess.Popen(
            ["ssh", "-N", "-D", f"127.0.0.1:{port}", "-i", key, "-o", "BatchMode=yes",
             "-o", "StrictHostKeyChecking=accept-new", "-o", "ExitOnForwardFailure=yes",
             "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15",
             f"{os.getenv('VULTR_USER', 'root').strip()}@{host}"],
            stderr=subprocess.PIPE, text=True)
        for _ in range(60):  # 최대 30초
            if self.proc.poll() is not None:
                raise RuntimeError(f"Vultr 터널 실패: {(self.proc.stderr.read() or '').strip()[:300]}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise RuntimeError("Vultr 터널이 30초 안에 열리지 않음")
        import httpx
        orig = httpx.HTTPTransport
        proxy = f"socks5://127.0.0.1:{port}"
        httpx.HTTPTransport = lambda *a, **kw: orig(*a, **{"proxy": proxy, **kw})  # 솔라피 SDK가 쓰는 전송
        self._restore = (httpx, orig)
        log("솔라피 요청을 Vultr 경유로 보냄")
        return self

    def __exit__(self, *exc):
        if self.proc:
            httpx, orig = self._restore
            httpx.HTTPTransport = orig
            self.proc.terminate()


def send_sms(text, latest, force=False, tag="TOP10", subject="KRX TOP10"):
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
    with VultrTunnel():
        for to in os.environ["SOLAPI_TO"].split(","):  # 여러 번호는 쉼표로
            res = service.send(RequestMessage(from_=os.environ["SOLAPI_FROM"].replace("-", ""),
                                              to=to.strip().replace("-", ""), text=text, subject=subject))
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
    MARKET["chg"] = market_change(prices, latest)
    rows, missing, status, has_b = rank(prices, latest)
    if not has_b:
        return None, f"수급 미일치로 순위 불가: {status}"
    return (rows, latest, status), None


# ───────────────────────── 장중 모드 (한국투자증권 Open API) ─────────────────────────
KIS_URL = "https://openapi.koreainvestment.com:9443"


class Kis:
    """한국투자증권 Open API. 초당 호출 제한에 걸리면 속도를 낮췄다가 회복한다."""

    def __init__(self):
        self.key = os.environ["KIS_APP_KEY"].strip()
        self.secret = os.environ["KIS_APP_SECRET"].strip()
        self.s = requests.Session()
        # 토큰은 1분에 1번만 발급된다. 여러 작업이 같은 시각(14:35 Vultr 신호)에 시작하면 겹치므로 기다렸다 다시 시도.
        for attempt in range(6):
            r = self.s.post(f"{KIS_URL}/oauth2/tokenP", timeout=15, json={
                "grant_type": "client_credentials", "appkey": self.key, "appsecret": self.secret})
            if r.ok and "access_token" in r.text or "EGW00133" not in r.text:
                break
            log(f"한국투자 토큰 1분 제한, 65초 뒤 다시 시도 ({attempt + 1}/6)")
            time.sleep(65)
        if not r.ok or "access_token" not in r.text:
            raise RuntimeError(f"한국투자 토큰 발급 실패 {r.status_code}: {r.text[:300]}")
        self.token = r.json()["access_token"]
        self.base = 1.0 / float(os.getenv("KIS_RPS", "15"))
        self.gap, self.last, self.ok, self.throttled = self.base, 0.0, 0, 0

    def get(self, path, tr_id, params):
        """(output, 오류문구) 를 돌려준다."""
        for _ in range(6):
            wait = self.gap - (time.monotonic() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            try:
                r = self.s.get(f"{KIS_URL}{path}", params=params, timeout=10, headers={
                    "authorization": f"Bearer {self.token}", "appkey": self.key,
                    "appsecret": self.secret, "tr_id": tr_id, "custtype": "P"})
            except requests.RequestException:
                time.sleep(0.5)
                continue
            if "EGW00201" in r.text:  # 초당 호출 초과
                self.throttled += 1
                self.ok = 0
                self.gap = min(self.gap * 1.3, 1.0)
                time.sleep(0.2)
                continue
            self.ok += 1
            if self.ok >= 20 and self.gap > self.base:
                self.gap, self.ok = max(self.base, self.gap / 1.15), 0
            try:
                data = r.json()
            except ValueError:
                return None, f"HTTP {r.status_code}: {r.text[:200]}"
            if data.get("rt_cd") != "0":
                return None, f"{data.get('msg_cd')}: {data.get('msg1')}"
            return data.get("output"), None
        return None, "재시도 초과"

    def multi_price(self, codes):
        """관심종목 멀티 시세: 한 번에 30종목. {code: dict(price, vol, val)}"""
        out, fails = {}, []
        t0 = time.monotonic()
        for i in range(0, len(codes), 30):
            chunk = codes[i:i + 30]
            params = {}
            for j, c in enumerate(chunk, 1):
                params[f"FID_COND_MRKT_DIV_CODE_{j}"] = "J"
                params[f"FID_INPUT_ISCD_{j}"] = c
            rows, err = self.get("/uapi/domestic-stock/v1/quotations/intstock-multprice",
                                 "FHKST11300006", params)
            if err:
                fails.append(err)
                if len(fails) >= 5 and not out:
                    raise RuntimeError(f"멀티 시세 조회 실패: {err}")
                continue
            if i == 0 and rows:
                log("  멀티 시세 응답 항목:", ", ".join(sorted(rows[0].keys()))[:400])
            for o in rows or []:
                code = str(o.get("inter_shrn_iscd") or "").strip()
                price = num(o.get("inter2_prpr"))
                vol = num(o.get("acml_vol")) or 0
                if code and price and price > 0:
                    val = num(o.get("acml_tr_pbmn")) or price * vol
                    out[code] = dict(price=price, vol=vol, val=val, high=num(o.get("inter2_hgpr")),
                                     low=num(o.get("inter2_lwpr")), open=num(o.get("inter2_oprc")))
        log(f"멀티 시세 {len(out)}/{len(codes)}종목, {time.monotonic() - t0:.0f}초, "
            f"실패 묶음 {len(fails)}, 속도제한 {self.throttled}")
        return out

    def status(self, code):
        """종목 상태(관리·경고·정지)와 EPS. 실패하면 None."""
        o, err = self.get("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100",
                          {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
        if err or not o:
            return None
        return dict(status=str(o.get("iscd_stat_cls_code") or ""),
                    warn=str(o.get("mrkt_warn_cls_code") or "00"), eps=num(o.get("eps")),
                    price=num(o.get("stck_prpr")), vol=num(o.get("acml_vol")),
                    val=num(o.get("acml_tr_pbmn")))


def bad_status(q, drop_loss) -> bool:
    # 관리종목(51)·투자위험(52)·투자경고(53)·거래정지(58), 시장경고, (선택) 적자
    return (q["status"] in ("51", "52", "53", "58") or q["warn"] not in ("", "00")
            or (drop_loss and (q["eps"] is None or q["eps"] <= 0)))


def run_intraday(today: dt.date, kis=None, preview=False):
    """어제까지 KRX 일봉 + 오늘 장중 현재가로 순위. 수급은 직전 거래일 마감 기준."""
    prev = previous_session(today - dt.timedelta(days=1))
    try:
        log(f"수급 CSV {update_flows()} 기준 받음")
    except Exception as e:
        log(f"수급 CSV 갱신 실패: {e}")
    prices, latest = load_prices(prev, offline=False)
    LAST_PRICES.clear()
    LAST_PRICES.update({c: dict(r) for c, r in prices.items()})  # 성적표용 (장마감 값만)
    if latest != prev:
        return None, f"KRX 가격이 {prev} 까지 없음 (최신 {latest})"
    codes = [c for c, r in prices.items() if prev in r and not is_excluded_section(r[prev])]
    log(f"직전 거래일 {prev}, {len(codes)}종목 현재가 조회")
    kis = kis or Kis()
    quotes = kis.multi_price(codes)
    if len(quotes) < len(codes) * 0.9:
        return None, f"현재가 조회 실패가 많음 ({len(quotes)}/{len(codes)})"
    for code, q in quotes.items():
        y = prices[code][prev]
        prices[code][today] = {**y, "TDD_CLSPRC": q["price"], "ACC_TRDVOL": q["vol"], "ACC_TRDVAL": q["val"]}
    MARKET["chg"] = market_change(prices, today)
    log(f"시장 평균 등락률(보통주, 장중): {MARKET['chg']:+.2f}%" if MARKET["chg"] is not None else "시장 평균 계산 불가")

    # 미리보기(발송 안 함)에서는 휴장일 시험을 위해 당일 수급도 허용
    rows, missing, status, has_b = rank(prices, today, flow_expected={prev, today} if preview else prev)
    if not has_b:
        return None, f"수급 미일치로 순위 불가: {status}"
    # 순위 후보만 종목 상태를 확인해 관리·경고·정지 종목을 뺀다 (상위 10개가 찰 때까지)
    drop_loss = os.getenv("EXCLUDE_LOSS", "0") == "1"
    kept, dropped = [], []
    for x in rows:
        if len(kept) >= TOP_N:
            break
        q = kis.status(x["code"])
        if q and bad_status(q, drop_loss):
            dropped.append(x["name"])
            continue
        kept.append(x)
    if dropped:
        log("관리·경고·정지 등으로 제외:", ", ".join(dropped))
    return (kept, today, status + f" / 가격은 {dt.datetime.now(KST):%H:%M} 장중값"), None


# ───────────────────────── 성적표 ─────────────────────────
def record_picks(rows, day, mode):
    PICKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    old = []
    if PICKS_FILE.is_file():
        with PICKS_FILE.open(encoding="utf-8-sig", newline="") as f:
            old = [r for r in csv.DictReader(f) if r["date"] != day.isoformat()]  # 같은 날은 덮어씀
    with PICKS_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "mode", "rank", "code", "name", "score", "entry"])
        w.writeheader()
        w.writerows(old)
        for j, x in enumerate(rows[:TOP_N], 1):
            w.writerow(dict(date=day.isoformat(), mode=mode, rank=j, code=x["code"], name=x["name"],
                            score=x.get("score"), entry=x["close"]))
    log(f"추천 기록 저장: {PICKS_FILE}")


def pick_returns(prices):
    """기록된 추천마다 다음 거래일·5거래일 뒤 종가 수익률 (확정된 장마감 값만 사용)."""
    if not PICKS_FILE.is_file():
        return []
    with PICKS_FILE.open(encoding="utf-8-sig", newline="") as f:
        picks = list(csv.DictReader(f))
    out = []
    for p in picks:
        d = dt.date.fromisoformat(p["date"])
        series = sorted((day, num(r.get("TDD_CLSPRC"))) for day, r in prices.get(p["code"], {}).items() if day > d)
        entry = num(p["entry"])
        r1 = series[0][1] / entry - 1 if series and entry else None
        r5 = series[4][1] / entry - 1 if len(series) >= 5 and entry else None
        out.append({**p, "d": d, "r1": r1, "r5": r5})
    return out


def scorecard_text(prices, today):
    res = pick_returns(prices)
    if not res:
        return None

    def line(label, xs, key):
        v = [x[key] for x in xs if x[key] is not None]
        if not v:
            return f"{label}: 아직 결과 없음"
        a = sum(v) / len(v)
        return (f"{label}: 평균 {a * 100:+.2f}% (비용후 {(a - COST) * 100:+.2f}%), "
                f"오른 비율 {sum(x > 0 for x in v) / len(v) * 100:.0f}% ({len(v)}건)")

    week = [x for x in res if (today - x["d"]).days <= 7]
    top3 = [x for x in res if int(x["rank"]) <= 3]
    lines = [f"[TOP10 성적표] {today:%m/%d}",
             line("이번주 다음날", week, "r1"),
             line("누적 다음날", res, "r1"),
             line("누적 5일 보유", res, "r5"),
             line("누적 TOP3 다음날", top3, "r1")]
    best = sorted((x for x in week if x["r1"] is not None), key=lambda x: -x["r1"])
    if best:
        lines.append(f"이번주 최고 {best[0]['name']} {best[0]['r1'] * 100:+.1f}%, "
                     f"최저 {best[-1]['name']} {best[-1]['r1'] * 100:+.1f}%")
    lines.append("※ 15:02 가격에 사서 종가에 판 것으로 계산")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true", help="문자 발송")
    ap.add_argument("--force", action="store_true", help="이미 보낸 날짜도 다시 발송")
    ap.add_argument("--wait", type=int, default=0, help="데이터 대기 최대 분 (15분 간격 재시도)")
    ap.add_argument("--offline", action="store_true", help="캐시와 저장된 CSV만 사용")
    ap.add_argument("--date", help="기준일 YYYY-MM-DD (기본: 오늘)")
    ap.add_argument("--intraday", action="store_true", help="장중 현재가로 계산 (한국투자 API 필요)")
    ap.add_argument("--start-at", help="HH:MM (KST)까지 기다렸다가 시작")
    ap.add_argument("--late", action="store_true", help="15:20이 지나도 발송 (놓친 날 늦게 보내기, 성적 기록 안 남김)")
    args = ap.parse_args()

    if args.start_at:
        # GitHub 예약이 몇 시간씩 늦게 시작되는 경우가 있어, 13:00~15:15 밖이면 아무것도 하지 않는다.
        hm = dt.datetime.now(KST).strftime("%H:%M")
        if not ("13:00" <= hm <= "15:15"):
            log(f"예약 실행이 {hm}에 늦게 시작돼 건너뜁니다.")
            return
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

    if args.send and args.intraday and not args.force and (SENT / f"INTRA_{require:%Y%m%d}.txt").exists():
        log(f"{require} 장중 문자는 이미 보냈습니다. (예약 실행 중복) 종료합니다.")
        return

    deadline = time.monotonic() + args.wait * 60
    while True:
        if args.intraday:
            result, why = run_intraday(require, preview=not args.send)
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
    late = args.intraday and dt.datetime.now(KST).strftime("%H:%M") > "15:20"
    if args.send and late and not args.late:
        log("15:20이 지나 장중 매수에 늦어 발송하지 않습니다. (늦게라도 보내려면 --late)")
        sys.exit(2)
    if late:
        when = "장 마감 후 가격" if dt.datetime.now(KST).strftime("%H:%M") >= "15:30" else "15:20 이후 가격"
        msg = msg.replace("\n\n※ 탐색용", f"\n\n※ 정시 발송 누락분, {when} 기준 늦은 발송\n※ 탐색용")
        print("\n===== 늦은 발송 문자 =====\n" + msg + "\n====================")
    card = scorecard_text(LAST_PRICES, latest) if args.intraday else None
    if card:
        print("\n===== 성적표 =====\n" + card + "\n==================")
    if args.send:
        send_sms(msg, latest, args.force, "INTRA" if args.intraday else "TOP10")
        if args.intraday and not late:  # 늦은 발송은 15:02 가격 성적표에 넣지 않음
            record_picks(rows, latest, "intraday")
            # 주간 성적표는 금요일 종가까지 넣어 토요일에 weekly_card.py 가 보냄
    else:
        log("미리보기만 했습니다. 실제 발송은 --send")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("실행 실패:", e, file=sys.stderr)
        sys.exit(1)
