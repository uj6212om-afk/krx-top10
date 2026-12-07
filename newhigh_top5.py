# -*- coding: utf-8 -*-
"""신고가 돌파 TOP5 문자 (krx_top10.py 의 데이터 수집·문자 발송, rebound_top3.py 의 일봉 도구를 그대로 씀).

선정 기준 (모두 만족)
  1. 시가총액 NH_MIN_CAP 억 이상 (기본 1,000억)
  2. 오늘 거래대금 NH_MIN_VALUE 억 이상 (기본 100억)
  3. 오늘 52주(NH_HIGH_DAYS 거래일) 신고가를 넘었고, 오늘이 '첫 상승 캔들'
     - 직전 신고가가 최근 NH_BOX_MIN~NH_BOX_MAX 거래일 안에 나왔다면, 그 뒤 종가가 고점 대비
       NH_BOX_PULLBACK % 이내로 조정·횡보했고 그사이 NH_UP_CANDLE % 이상 오른 양봉이 없어야 함
     - 어제(또는 그 전날) 막 신고가를 낸 연속 상승은 '첫 상승'이 아니라 제외
     (오늘 10% 이상 오르면 고점 3% 이내 횡보 종목은 반드시 신고가를 넘으므로 '돌파'로 통일)
  4. 오늘 거래량이 전일 거래량의 NH_VOL_MULT 배 이상 (기본 3배, 15:06 장중 누적 기준)
  5. 오늘 NH_RISE_MIN % 이상 NH_RISE_MAX % 미만 상승, 고가 대비 NH_PULLBACK_MAX % 넘게 밀리지 않음
  6. 최근 NH_FLOW_DAYS 거래일 중 외국인 또는 기관 순매수일이 NH_FLOW_MIN 일 이상 (한국투자 일별 투자자)
  7. 이평선 10 > 20 > 60 > 120 > 200 정배열 (오늘 현재가 포함)
  8. 같은 업종 동반 상승 (탈락 조건 아님, 점수와 문자에 표시)
  + ETF·ETN·스팩·우선주·리츠·인프라펀드, 관리종목·투자주의환기종목,
    관리·투자위험·투자경고·거래정지·시장경고 종목 제외
점수(100점) 상위 NH_TOP_N 종목을 NH_SEND_AT(기본 15:10)에 문자로 보낸다.

사용법
  python newhigh_top5.py                                # 미리보기 (문자 안 보냄)
  python newhigh_top5.py --send --start-at 15:06        # 15:06 조회, 15:10 발송
  python newhigh_top5.py --offline --date 2026-11-20    # 캐시 일봉만으로 그날 종가 기준 시험
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from collections import Counter

import krx_top10 as k
import rebound_top3 as rb
from krx_top10 import KST, log, num


def _env(name, default):
    v = os.getenv(name, "").strip()
    return type(default)(v) if v else default


CFG = dict(
    MIN_CAP=_env("NH_MIN_CAP", 1000.0),          # 1. 시가총액 (억 원)
    MIN_VALUE=_env("NH_MIN_VALUE", 100.0),       # 2. 오늘 거래대금 (억 원)
    HIGH_DAYS=_env("NH_HIGH_DAYS", 250),         # 3. 신고가 기간 (거래일, 52주)
    BOX_MIN=_env("NH_BOX_MIN", 2),               # 3. 직전 고점 이후 최소 조정일
    BOX_MAX=_env("NH_BOX_MAX", 10),              # 3. 이 기간 안의 고점이면 조정폭 검사
    BOX_PULLBACK=_env("NH_BOX_PULLBACK", 3.0),   # 3. 조정 기간 종가가 고점 대비 이 % 넘게 빠지면 탈락
    UP_CANDLE=_env("NH_UP_CANDLE", 2.0),         # 3. 조정 기간에 이 % 이상 오른 양봉이 있으면 '첫 상승' 아님
    VOL_MULT=_env("NH_VOL_MULT", 3.0),           # 4. 오늘 거래량 / 전일 거래량
    RISE_MIN=_env("NH_RISE_MIN", 10.0),          # 5. 오늘 상승률 하한 % (이상)
    RISE_MAX=_env("NH_RISE_MAX", 20.0),          # 5. 오늘 상승률 상한 % (미만)
    PULLBACK_MAX=_env("NH_PULLBACK_MAX", 2.0),   # 5. 고가 대비 현재가 하락 허용 %
    FLOW_DAYS=_env("NH_FLOW_DAYS", 20),          # 6. 수급 확인 기간 (거래일)
    FLOW_MIN=_env("NH_FLOW_MIN", 3),             # 6. 외국인 또는 기관 순매수일 최소
    MAS=_env("NH_MAS", "10,20,60,120,200"),      # 7. 정배열 이평선
    PEER_RISE=_env("NH_PEER_RISE", 3.0),         # 8. 같은 업종에서 이 % 이상 오르면 '동반 상승'
    TOP_N=_env("NH_TOP_N", 5),
    SEND_AT=_env("NH_SEND_AT", "15:11"),         # 첫 양봉 TOP5(1순위, 15:10) 다음에 발송
    SEND_EMPTY=_env("NH_SEND_EMPTY", 0),         # 1이면 해당 종목이 없을 때도 '없음' 문자 (첫 양봉이 1순위라 기본 끔)
    SECTOR_MAX_AGE=_env("NH_SECTOR_MAX_AGE", 7),  # 업종표 새로 받는 주기 (일)
)
MAS = [int(x) for x in CFG["MAS"].split(",")]
TAG = "NEWHIGH"
SECTOR_FILE = k.CACHE / "sectors.json"
# 52주 신고가·200일선에 약 280거래일 필요 → KRX 일봉을 더 길게 받음 (캐시는 TOP10과 공유)
k.LOOKBACK_DAYS = max(k.LOOKBACK_DAYS, 410)


# ───────────── 조건 검사 (가격·거래량·패턴·정배열) ─────────────
def high_pattern(hist, today, prev, cfg=CFG):
    """3번. (통과 여부, 설명, 직전 고점 이후 일수)."""
    prior_high = max(b["high"] for b in hist)
    if today["high"] <= prior_high and today["close"] <= prior_high:
        return False, "신고가 아님", None
    p = max(i for i, b in enumerate(hist) if b["high"] == prior_high)  # 가장 최근 고점
    since = len(hist) - 1 - p   # 고점 다음날 ~ 어제 일수
    if since < cfg["BOX_MIN"]:
        return False, "연속 상승(직전 고점이 너무 최근)", since
    prev_rise = (prev["close"] / hist[-2]["close"] - 1) * 100 if len(hist) >= 2 and hist[-2]["close"] else 0
    if prev_rise >= cfg["UP_CANDLE"] and prev["close"] > prev["open"]:
        return False, "어제 이미 상승 캔들", since
    if since <= cfg["BOX_MAX"]:
        floor = prior_high * (1 - cfg["BOX_PULLBACK"] / 100)
        after = hist[p + 1:]
        if any(b["close"] < floor for b in after):
            return False, f"조정폭 {cfg['BOX_PULLBACK']:.0f}% 초과", since
        pc = hist[p]["close"]
        for b in after:
            if b["close"] > b["open"] and pc and (b["close"] / pc - 1) * 100 >= cfg["UP_CANDLE"]:
                return False, "조정 중 이미 상승 캔들", since
            pc = b["close"]
        return True, f"신고가 후 {since}일 횡보 뒤 돌파", since
    return True, "52주 신고가 돌파", since


def check(code, bars, cfg=CFG, t=None, sessions=None):
    """bars[t] (기본: 마지막)가 오늘. (특징값 dict 또는 None, 탈락 사유)."""
    t = len(bars) - 1 if t is None else t
    if t < max(MAS):
        return None, "상장기간 부족"
    today, prev = bars[t], bars[t - 1]
    price = today["close"]
    cap = (prev["cap"] or today["cap"]) * price / prev["close"]
    if cap < cfg["MIN_CAP"] * 1e8:
        return None, "1.시가총액"
    if today["val"] < cfg["MIN_VALUE"] * 1e8:
        return None, "2.거래대금"
    rise = (price / prev["close"] - 1) * 100
    if not cfg["RISE_MIN"] <= rise < cfg["RISE_MAX"]:
        return None, "5.상승률"
    high = max(today["high"] or price, price)
    pullback = (1 - price / high) * 100
    if pullback > cfg["PULLBACK_MAX"]:
        return None, "5.고가대비밀림"
    if prev["vol"] <= 0:
        return None, "4.거래량"
    vol_ratio = today["vol"] / prev["vol"]
    if vol_ratio < cfg["VOL_MULT"]:
        return None, "4.거래량"
    closes = [b["close"] for b in bars[:t + 1]]
    ma = [sum(closes[-n:]) / n for n in MAS]
    if not all(ma[i] > ma[i + 1] for i in range(len(ma) - 1)):
        return None, "7.정배열"
    hist = bars[max(0, t - cfg["HIGH_DAYS"]):t]
    ok, pattern, since = high_pattern(hist, today, prev, cfg)
    if not ok:
        return None, "3." + pattern
    if rb.suspended(bars, t, sessions, 60):
        return None, "최근 거래정지"
    return dict(code=code, name=today["name"] or prev["name"], market=prev["market"], price=price,
                rise=round(rise, 1), value=today["val"], cap=cap, pullback=round(pullback, 2),
                vol_ratio=round(vol_ratio, 1), pattern=pattern, since=since,
                ma_gap=round((ma[0] / ma[2] - 1) * 100, 1)), "통과"


def score(x, cfg=CFG):
    """100점: 거래량 배수 30 · 고가 근접 20 · 외국인·기관 순매수일 20 · 업종 동반 15 · 정배열 강도 15."""
    s = 30 * min(1, max(0, (x["vol_ratio"] - cfg["VOL_MULT"]) / 7))     # 3배 0점 … 10배 이상 30점
    s += 20 * max(0, 1 - x["pullback"] / cfg["PULLBACK_MAX"]) if cfg["PULLBACK_MAX"] > 0 else 20
    s += 20 * min(1, max(0, x["fdays"] + x["idays"]) / 20)                    # 둘 합쳐 20일 이상 만점
    s += 15 * min(1, x["peers"] / 3)                                     # 동반 상승 3종목 이상 만점
    s += 15 * min(1, max(0, x["ma_gap"] / 15))                           # 10일선이 60일선보다 15% 위면 만점
    return round(s, 1)


# ───────────── 6. 외국인·기관 일별 순매수 ─────────────
def flow_days(kis, code, before: dt.date, cfg=CFG):
    """오늘 이전 최근 FLOW_DAYS 거래일 중 (외국인 순매수일, 기관 순매수일). 실패하면 None."""
    rows, err = kis.get("/uapi/domestic-stock/v1/quotations/inquire-investor", "FHKST01010900",
                        {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
    if err or not rows:
        log(f"  투자자 조회 실패 {code}: {err}")
        return None
    days = []
    for r in rows:
        d = str(r.get("stck_bsop_date") or "")
        f, o = num(r.get("frgn_ntby_qty")), num(r.get("orgn_ntby_qty"))
        if len(d) == 8 and f is not None and o is not None and dt.date(int(d[:4]), int(d[4:6]), int(d[6:])) < before:
            days.append((d, f, o))
    days = sorted(days, reverse=True)[:cfg["FLOW_DAYS"]]
    if len(days) < min(10, cfg["FLOW_DAYS"]):
        return None
    return sum(f > 0 for _, f, _ in days), sum(o > 0 for _, _, o in days)


# ───────────── 8. 업종표 (한국투자 현재가 조회의 업종명, 캐시) ─────────────
def load_sectors():
    try:
        data = json.loads(SECTOR_FILE.read_text(encoding="utf-8"))
        return data.get("map", {}), dt.date.fromisoformat(data["date"])
    except Exception:
        return {}, None


def refresh_sectors(kis, codes, deadline=None):
    """업종표가 없거나 오래됐으면 전 종목 업종명을 받는다(약 3분). deadline(KST) 넘으면 멈추고 받은 만큼 저장."""
    sectors, made = load_sectors()
    today = dt.datetime.now(KST).date()
    missing = [c for c in codes if c not in sectors]
    stale = made is None or (today - made).days >= CFG["SECTOR_MAX_AGE"]
    todo = codes if stale else missing
    if not todo:
        return sectors
    log(f"업종표 {'새로' if stale else '빠진 종목'} 받기: {len(todo)}종목")
    fresh = {} if stale else dict(sectors)
    for i, c in enumerate(todo):
        if deadline and dt.datetime.now(KST) >= deadline:
            log(f"  시간이 부족해 {i}종목까지만 받음 (나머지는 이전 업종표 사용)")
            break
        o, err = kis.get("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100",
                         {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": c})
        if o and (name := str(o.get("bstp_kor_isnm") or "").strip()):
            fresh[c] = name
    else:
        made = today
    merged = {**sectors, **fresh}
    SECTOR_FILE.parent.mkdir(parents=True, exist_ok=True)
    SECTOR_FILE.write_text(json.dumps({"date": made.isoformat() if made else "2000-01-01",
                                       "map": merged}, ensure_ascii=False), encoding="utf-8")
    log(f"업종표 {len(merged)}종목 저장")
    return merged


def sector_peers(code, sectors, rises, cfg=CFG):
    """같은 업종에서 오늘 PEER_RISE % 이상 오른 다른 종목 수와 업종 평균 등락률."""
    sec = sectors.get(code, "")
    if not sec:
        return "", 0, None
    same = [r for c, r in rises.items() if c != code and sectors.get(c) == sec]
    avg = sum(same) / len(same) if same else None
    return sec, sum(r >= cfg["PEER_RISE"] for r in same), avg


# ───────────── 실행 ─────────────
def prepare(today: dt.date, intraday: bool, offline: bool):
    """무거운 준비(일봉 수집)는 조회 시각 전에 끝내 둔다."""
    base_day = k.previous_session(today - dt.timedelta(days=1)) if intraday else today
    prices, latest = k.load_prices(base_day, offline)
    if latest != base_day:
        raise RuntimeError(f"KRX 가격이 {base_day} 까지 없음 (최신 {latest})")
    codes = [c for c, r in prices.items() if base_day in r and not k.is_excluded_section(r[base_day])
             and k.is_common_stock(str(r[base_day].get("ISU_NM", "")), c)]
    log(f"직전 거래일 {base_day} 기준 보통주 {len(codes)}종목, 일봉 준비 완료")
    return prices, codes, base_day


def explain(code, bars, kis, day, cfg=CFG):
    """조건별로 따로 검사한 결과 (진단용). 상승률 범위 안 종목만 의미 있음."""
    t = len(bars) - 1
    today, prev = bars[t], bars[t - 1]
    price = today["close"]
    rise = (price / prev["close"] - 1) * 100
    fails = []
    cap = (prev["cap"] or today["cap"]) * price / prev["close"]
    if cap < cfg["MIN_CAP"] * 1e8:
        fails.append(f"시총{cap / 1e8:,.0f}억")
    if today["val"] < cfg["MIN_VALUE"] * 1e8:
        fails.append(f"대금{today['val'] / 1e8:,.0f}억")
    high = max(today["high"] or price, price)
    pullback = (1 - price / high) * 100
    if pullback > cfg["PULLBACK_MAX"]:
        fails.append(f"밀림{pullback:.1f}%")
    vr = today["vol"] / prev["vol"] if prev["vol"] > 0 else 0
    if vr < cfg["VOL_MULT"]:
        fails.append(f"거래량{vr:.1f}배")
    if t < max(MAS):
        fails.append(f"상장{t + 1}일")
    else:
        closes = [b["close"] for b in bars]
        ma = [sum(closes[-n:]) / n for n in MAS]
        if not all(ma[i] > ma[i + 1] for i in range(len(ma) - 1)):
            fails.append("정배열X")
        ok, pattern, _ = high_pattern(bars[max(0, t - cfg["HIGH_DAYS"]):t], today, prev, cfg)
        if not ok:
            hb = max(bars[max(0, t - cfg["HIGH_DAYS"]):t], key=lambda b: b["high"])
            fails.append(f"{pattern}" + (f"(고점대비{(price / hb['high'] - 1) * 100:+.0f}%, {hb['d']:%y%m%d} {hb['high']:,.0f})"
                                         if pattern == "신고가 아님" else ""))
    fd = flow_days(kis, code, day + dt.timedelta(days=1)) if kis else None
    if fd and max(fd) < cfg["FLOW_MIN"]:
        fails.append(f"수급 외{fd[0]}기{fd[1]}")
    return dict(name=today["name"] or prev["name"], rise=rise, fails=fails, cap=cap, val=today["val"],
                bars=" ".join(f"{b['d']:%m%d}:{b['close']:,.0f}/{b['vol']:,.0f}" for b in bars[-4:]))


def scan(today, intraday, prices, codes, base_day, kis, sectors, show=False):
    if intraday:
        quotes = kis.multi_price(codes)
        if len(quotes) < len(codes) * 0.9:
            raise RuntimeError(f"현재가 조회 실패가 많음 ({len(quotes)}/{len(codes)})")
        for c, q in quotes.items():
            y = prices[c][base_day]
            prices[c][today] = {**y, "TDD_CLSPRC": q["price"], "ACC_TRDVOL": q["vol"], "ACC_TRDVAL": q["val"],
                                "TDD_HGPRC": q.get("high") or q["price"], "TDD_LWPRC": q.get("low") or q["price"],
                                "TDD_OPNPRC": q.get("open") or q["price"]}
    day = today if intraday else base_day
    prev_day = k.previous_session(day - dt.timedelta(days=1))
    sessions = sorted({d for r in prices.values() for d in r if d <= day})
    rises, cands, why = {}, [], Counter()
    for c in codes:
        r = prices[c]
        if day not in r:
            continue
        pc, nc = num(r.get(prev_day, {}).get("TDD_CLSPRC")), num(r[day].get("TDD_CLSPRC"))
        if pc and nc:
            rises[c] = (nc / pc - 1) * 100
        x, reason = check(c, rb.bars_of(r, day), sessions=sessions)
        why[reason.split("(")[0] if not x else "통과"] += 1
        if x:
            cands.append(x)
    log("탈락 사유:", ", ".join(f"{a} {b}" for a, b in why.most_common()))
    if show:
        rows = [explain(c, rb.bars_of(prices[c], day), kis, day) for c in codes
                if CFG["RISE_MIN"] <= rises.get(c, 0) < CFG["RISE_MAX"]]
        rows.sort(key=lambda x: -x["rise"])
        print(f"\n===== 진단: {day} 상승률 {CFG['RISE_MIN']:.0f}~{CFG['RISE_MAX']:.0f}% {len(rows)}종목 =====")
        cnt = Counter(f.split("(")[0].rstrip("0123456789.,%억배일 ") if not f.startswith(("시총", "대금", "밀림", "거래량", "상장", "수급")) else f[:2] + ("" if f[:2] != "거래" else "량")
                      for x in rows for f in x["fails"])
        print("조건별 걸린 종목 수:", ", ".join(f"{a} {b}" for a, b in cnt.most_common()))
        for x in rows:
            print(f"{x['name']} {x['rise']:+.1f}% 시총{x['cap'] / 1e8:,.0f}억 대금{x['val'] / 1e8:,.0f}억 | "
                  + (", ".join(x["fails"]) or "모두 통과") + f" | {x['bars']}")
        print("====================")
    log(f"가격·거래량·신고가·정배열 통과 {len(cands)}종목: " + ", ".join(x["name"] for x in cands))

    rows = []
    for x in cands:
        if kis:
            q = kis.status(x["code"])
            if q and k.bad_status(q, False):
                log(f"  관리·경고·정지로 제외: {x['name']}")
                continue
            fd = flow_days(kis, x["code"], day if intraday else day + dt.timedelta(days=1))
        else:
            fd = (-1, -1)  # 오프라인 시험: 수급·상태 확인 안 함
        if fd is None:
            log(f"  수급 확인 불가로 제외: {x['name']}")
            continue
        x["fdays"], x["idays"] = fd
        if kis and max(fd) < CFG["FLOW_MIN"]:
            log(f"  외국인·기관 순매수일 부족으로 제외: {x['name']} (외{fd[0]} 기{fd[1]})")
            continue
        x["sector"], x["peers"], x["sector_avg"] = sector_peers(x["code"], sectors, rises)
        x["score"] = score(x)
        rows.append(x)
    rows.sort(key=lambda x: (-x["score"], -x["cap"], x["code"]))
    status = f"가격 조건 통과 {len(cands)} → 수급·상태 통과 {len(rows)}"
    return rows[:CFG["TOP_N"]], status, day


def build_message(rows, day, intraday):
    when = f"{day:%m/%d} {dt.datetime.now(KST):%H:%M} 장중" if intraday else f"{day:%m/%d} 장마감"
    lines = [f"[신고가 돌파 TOP{CFG['TOP_N']}] {when}"]
    if not rows:
        lines += ["", "오늘은 조건에 맞는 종목이 없습니다."]
    for j, x in enumerate(rows, 1):
        sec = x["sector"] or "업종?"
        avg = f" 평균{x['sector_avg']:+.1f}%" if x["sector_avg"] is not None else ""
        lines += ["", f"{j}. {x['name']} {x['score']:.0f}점",
                  f"  {x['price']:,.0f}원 {x['rise']:+.1f}% 고가대비-{x['pullback']:.1f}%",
                  f"  거래량{x['vol_ratio']:.1f}배 대금{x['value'] / 1e8:,.0f}억 "
                  + (f"외{x['fdays']}·기{x['idays']}일 매수" if x["fdays"] >= 0 else "수급?"),
                  f"  {x['pattern']} / {sec} 동반{x['peers']}{avg}"]
    lines += ["", k.BUY_RULE, "※ 탐색용, 투자 판단은 본인 책임"]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true", help="문자 발송")
    ap.add_argument("--force", action="store_true", help="이미 보낸 날짜도 다시 발송")
    ap.add_argument("--offline", action="store_true", help="캐시 일봉만 사용 (장마감 기준, 수급·상태 확인 안 함)")
    ap.add_argument("--close", action="store_true", help="장마감 일봉 기준")
    ap.add_argument("--date", help="기준일 YYYY-MM-DD (장마감 기준 시험용)")
    ap.add_argument("--start-at", help="HH:MM (KST)에 현재가 조회 시작 (그 전에 일봉·업종표 준비)")
    ap.add_argument("--late", action="store_true", help="15:20이 지나도 발송")
    ap.add_argument("--explain", action="store_true", help="상승률 범위 종목별로 걸린 조건 모두 출력")
    args = ap.parse_args()
    log("설정:", ", ".join(f"{a}={b}" for a, b in CFG.items()))

    now = dt.datetime.now(KST)
    intraday = not (args.close or args.offline or args.date)
    if args.date:
        today = dt.date.fromisoformat(args.date)
    else:
        today = k.target_session(now)
        if today is None:
            if args.send:
                log("오늘은 휴장일이라 종료합니다.")
                return
            today, intraday = k.previous_session(now.date()), False
            log(f"휴장일이라 직전 거래일 {today} 장마감 기준으로 미리보기합니다.")
    if args.send and not args.force and (k.SENT / f"{TAG}_{today:%Y%m%d}.txt").exists():
        log(f"{today} 문자는 이미 보냈습니다. 종료합니다.")
        return

    prices, codes, base_day = prepare(today, intraday, args.offline)
    kis = None if args.offline else k.Kis()
    sectors = load_sectors()[0]
    if kis:
        # 업종표는 15:00 전(다른 문자들이 한국투자 API를 쓰기 전)에만 새로 받음
        stop = now.replace(hour=15, minute=0, second=0, microsecond=0) if intraday else None
        if not stop or dt.datetime.now(KST) < stop:
            sectors = refresh_sectors(kis, codes, stop)
        else:
            log("15:00이 지나 업종표 갱신은 건너뜀")
    if args.start_at:
        rb.wait_until(args.start_at)

    rows, status, day = scan(today, intraday, prices, codes, base_day, kis, sectors, args.explain)
    log(status)
    msg = build_message(rows, day, intraday)
    print("\n===== 문자 내용 =====\n" + msg + "\n====================")
    for x in rows:
        log("  상세:", x)
    if not args.send:
        log("미리보기만 했습니다. 실제 발송은 --send")
        return
    if not rows and not CFG["SEND_EMPTY"]:
        log("해당 종목이 없어 발송하지 않습니다 (NH_SEND_EMPTY=0).")
        return
    late = intraday and dt.datetime.now(KST).strftime("%H:%M") > "15:20"
    if intraday and not late:
        rb.wait_until(CFG["SEND_AT"])
        late = dt.datetime.now(KST).strftime("%H:%M") > "15:20"
    if late and not args.late:
        log("15:20이 지나 발송하지 않습니다. (늦게라도 보내려면 --late)")
        sys.exit(2)
    if late:
        msg = msg.replace("\n\n※ 탐색용", "\n\n※ 정시 발송 누락분, 늦은 발송\n※ 탐색용")
    k.send_sms(msg, day, args.force, TAG, subject="신고가 돌파 TOP5")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("실행 실패:", e, file=sys.stderr)
        sys.exit(1)
