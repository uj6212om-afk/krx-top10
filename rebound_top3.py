# -*- coding: utf-8 -*-
"""바닥 횡보 후 급등 TOP3 문자 (krx_top10.py 의 데이터 수집·문자 발송을 그대로 씀).

선정 기준 (모두 만족)
  1. 최근 RB_PEAK_DAYS 거래일 고점에서 RB_DROP_MIN % 이상 하락
  2. 하락 최저점이 RB_BOX_MIN_DAYS 거래일 이상 지났고, 그동안 최저점을 깨지 않고
     종가가 RB_BOX_RANGE % 폭 안에서 횡보 (2주 = 10거래일, 한 달 = 20거래일)
  3. 오늘 거래량이 직전 RB_VOL_AVG_DAYS 일 평균의 RB_VOL_MULT 배 이상
  4. 오늘 RB_RISE_MIN % 이상 상승
  5. 오늘 외국인 또는 기관 순매수 (한국투자 장중 추정 집계, 실패 시 전일 확정치)
  6. 고가 대비 현재가 하락이 RB_PULLBACK_MAX % 이하 (밀리지 않음)
  7. 주가 RB_MIN_PRICE 원 이상, 시가총액 RB_MIN_CAP 억 이상
  + 기존과 같이 ETF·스팩·우선주·리츠, 관리·경고·정지 종목 제외
우선순위 점수(100점) 상위 RB_TOP_N 종목을 RB_SEND_AT(기본 15:10)에 문자로 보낸다.

사용법
  python rebound_top3.py                       # 미리보기 (문자 안 보냄, 장중이면 지금 가격)
  python rebound_top3.py --send --start-at 15:05   # 15:05 조회 시작, 15:10 발송
  python rebound_top3.py --offline --date 2026-11-20 # 캐시 일봉만으로 그날 종가 기준 시험
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import sys
import time
from pathlib import Path

import krx_top10 as k
from krx_top10 import KST, log, num

# ───────────── 설정값 (환경변수로 바꿀 수 있음) ─────────────
def _env(name, default):
    v = os.getenv(name, "").strip()
    return type(default)(v) if v else default


CFG = dict(
    PEAK_DAYS=_env("RB_PEAK_DAYS", 120),      # 고점을 찾는 기간 (거래일, 약 6개월)
    DROP_MIN=_env("RB_DROP_MIN", 20.0),       # 고점 대비 최저점까지 최소 하락폭 %
    BOX_MIN_DAYS=_env("RB_BOX_MIN_DAYS", 10),  # 최저점 이후 횡보 최소 기간 (거래일, 2주)
    BOX_RANGE=_env("RB_BOX_RANGE", 20.0),     # 횡보 구간 종가 최고/최저 차이 상한 %
    VOL_AVG_DAYS=_env("RB_VOL_AVG_DAYS", 20),  # 평균 거래량 기간
    VOL_MULT=_env("RB_VOL_MULT", 2.0),        # 오늘 거래량 / 평균 거래량 최소 배수
    RISE_MIN=_env("RB_RISE_MIN", 10.0),       # 오늘 최소 상승률 %
    PULLBACK_MAX=_env("RB_PULLBACK_MAX", 3.0),  # 고가 대비 현재가 하락 허용폭 %
    MIN_PRICE=_env("RB_MIN_PRICE", 1000.0),   # 최소 주가 (원)
    MIN_CAP=_env("RB_MIN_CAP", 500.0),        # 최소 시가총액 (억 원)
    TOP_N=_env("RB_TOP_N", 3),
    SEND_AT=_env("RB_SEND_AT", "15:10"),      # 발송 시각 (KST)
    SEND_EMPTY=_env("RB_SEND_EMPTY", 1),      # 1이면 해당 종목이 없을 때도 '없음' 문자 발송
)
PICKS_FILE = k.ROOT / "records" / "rebound_picks.csv"
TAG = "REBOUND"


# ───────────── 조건 검사 ─────────────
def bars_of(records, upto: dt.date):
    out = []
    for d, r in sorted(records.items()):
        if d > upto:
            continue
        c = num(r.get("TDD_CLSPRC"))
        if not c or c <= 0:
            continue
        out.append(dict(d=d, close=c, open=num(r.get("TDD_OPNPRC")) or c, high=num(r.get("TDD_HGPRC")) or c,
                        low=num(r.get("TDD_LWPRC")) or c, vol=num(r.get("ACC_TRDVOL")) or 0,
                        cap=num(r.get("MKTCAP")) or 0, name=str(r.get("ISU_NM", "")),
                        market=r.get("_market", "")))
    return out


def check(code, bars, cfg=CFG):
    """bars 의 마지막 막대가 '오늘'. 통과하면 특징값 dict, 아니면 None."""
    n = len(bars)
    need = max(cfg["PEAK_DAYS"], cfg["VOL_AVG_DAYS"]) + 1
    if n < cfg["BOX_MIN_DAYS"] + cfg["VOL_AVG_DAYS"] + 2:
        return None
    t = n - 1
    today, prev = bars[t], bars[t - 1]
    price = today["close"]
    # 7. 주가·시총
    if price < cfg["MIN_PRICE"]:
        return None
    cap = (prev["cap"] or today["cap"]) * price / prev["close"]
    if cap < cfg["MIN_CAP"] * 1e8:
        return None
    # 4. 오늘 상승률
    rise = (price / prev["close"] - 1) * 100
    if rise < cfg["RISE_MIN"]:
        return None
    # 6. 밀리지 않음 (고가 대비)
    high = max(today["high"] or price, price)
    pullback = (1 - price / high) * 100
    if pullback > cfg["PULLBACK_MAX"]:
        return None
    # 3. 거래량
    base = [b["vol"] for b in bars[t - cfg["VOL_AVG_DAYS"]:t]]
    avg_vol = sum(base) / len(base) if base else 0
    if avg_vol <= 0:
        return None
    vol_ratio = today["vol"] / avg_vol
    if vol_ratio < cfg["VOL_MULT"]:
        return None
    # 1. 고점 대비 하락 (오늘 제외 구간)
    hist = bars[max(0, t - cfg["PEAK_DAYS"]):t]
    if len(hist) < min(need - 1, 60):
        return None
    p = max(range(len(hist)), key=lambda i: hist[i]["high"])
    peak = hist[p]["high"]
    after = hist[p:]
    b = p + min(range(len(after)), key=lambda i: after[i]["low"])
    bottom = hist[b]["low"]
    drop = (1 - bottom / peak) * 100
    if drop < cfg["DROP_MIN"]:
        return None
    # 2. 최저점 이후 횡보 기간·폭, 오늘도 최저점 미이탈
    box = hist[b:]
    box_days = len(box)
    if box_days < cfg["BOX_MIN_DAYS"]:
        return None
    closes = [x["close"] for x in box]
    box_range = (max(closes) / min(closes) - 1) * 100
    if box_range > cfg["BOX_RANGE"]:
        return None
    if today["low"] and today["low"] < bottom:
        return None
    return dict(code=code, name=today["name"] or prev["name"], market=prev["market"], price=price,
                rise=round(rise, 1), pullback=round(pullback, 1), vol_ratio=round(vol_ratio, 1),
                drop=round(drop, 1), box_days=box_days, box_range=round(box_range, 1),
                box_top=max(closes), peak_date=hist[p]["d"], bottom_date=hist[b]["d"], cap=cap)


def score(x, cfg=CFG):
    """우선순위 100점: 밀림 25 · 거래량 20 · 수급 20 · 횡보기간 15 · 횡보폭 10 · 상승률 10."""
    s = 25 * (1 - x["pullback"] / cfg["PULLBACK_MAX"]) if cfg["PULLBACK_MAX"] > 0 else 25
    s += min(20, 4 * x["vol_ratio"])                      # 2배 8점 … 5배 이상 20점
    f, i = x["frgn"] > 0, x["orgn"] > 0
    flow = 20 if f and i else 12 if f or i else 0
    s += flow / 2 if x["flow_src"] == "전일" else flow   # 전일 확정치로 대신했으면 절반
    s += min(15, x["box_days"] / 2)                       # 10일 5점 … 30일 이상 15점
    s += 10 * max(0, 1 - x["box_range"] / cfg["BOX_RANGE"])
    s += 10 if x["rise"] < 15 else 7 if x["rise"] < 22 else 4  # 너무 오른 종목은 덜 줌
    return round(s, 1)


# ───────────── 외국인·기관 수급 ─────────────
def today_flow(kis, code):
    """한국투자 '종목별 외인기관 추정가집계' 최신 시간대 값 (주). 실패하면 None."""
    for _ in range(3):
        try:
            r = kis.s.get(f"{k.KIS_URL}/uapi/domestic-stock/v1/quotations/investor-trend-estimate",
                          params={"MKSC_SHRN_ISCD": code}, timeout=10, headers={
                              "authorization": f"Bearer {kis.token}", "appkey": kis.key,
                              "appsecret": kis.secret, "tr_id": "HHPTJ04160200", "custtype": "P"})
            data = r.json()
        except Exception:
            time.sleep(0.5)
            continue
        if "EGW00201" in r.text:
            time.sleep(0.5)
            continue
        if data.get("rt_cd") != "0":
            log(f"  추정 수급 실패 {code}: {data.get('msg_cd')} {data.get('msg1')}")
            return None
        rows = data.get("output2") or data.get("output") or []
        rows = [rows] if isinstance(rows, dict) else rows
        rows = [x for x in rows if num(x.get("bsop_hour_gb"))]
        if not rows:
            return None
        last = max(rows, key=lambda x: num(x.get("bsop_hour_gb")))
        f, o = num(last.get("frgn_fake_ntby_qty")), num(last.get("orgn_fake_ntby_qty"))
        if f is None or o is None:
            return None
        return f, o
    return None


def attach_flows(cands, kis, csv_flows, csv_label="전일"):
    out = []
    for x in cands:
        got = today_flow(kis, x["code"]) if kis else None
        if got:
            x["frgn"], x["orgn"], x["flow_src"] = got[0], got[1], "장중"
        elif x["code"] in csv_flows:
            fl = csv_flows[x["code"]]
            x["frgn"], x["orgn"], x["flow_src"] = fl["f_1d_sh"], fl["i_1d_sh"], csv_label
        else:
            log(f"  수급 확인 불가로 제외: {x['name']}")
            continue
        if x["frgn"] > 0 or x["orgn"] > 0:  # 5. 외국인 또는 기관 순매수
            x["score"] = score(x)
            out.append(x)
        else:
            log(f"  외국인·기관 모두 순매도라 제외: {x['name']}")
    return out


# ───────────── 실행 ─────────────
def scan(today: dt.date, intraday: bool, offline: bool):
    """(후보 목록, 상태문구, kis). 장중이면 어제까지 일봉 + 지금 현재가."""
    base_day = k.previous_session(today - dt.timedelta(days=1)) if intraday else today
    if not offline:
        try:
            log(f"수급 CSV {k.update_flows()} 기준 받음")
        except Exception as e:
            log(f"수급 CSV 갱신 실패: {e}")
    prices, latest = k.load_prices(base_day, offline)
    if latest != base_day:
        raise RuntimeError(f"KRX 가격이 {base_day} 까지 없음 (최신 {latest})")
    kis = None
    codes = [c for c, r in prices.items() if base_day in r and not k.is_excluded_section(r[base_day])
             and k.is_common_stock(str(r[base_day].get("ISU_NM", "")), c)]
    if intraday:
        kis = k.Kis()
        log(f"직전 거래일 {base_day}, {len(codes)}종목 현재가 조회")
        quotes = kis.multi_price(codes)
        if len(quotes) < len(codes) * 0.9:
            raise RuntimeError(f"현재가 조회 실패가 많음 ({len(quotes)}/{len(codes)})")
        for c, q in quotes.items():
            y = prices[c][base_day]
            prices[c][today] = {**y, "TDD_CLSPRC": q["price"], "ACC_TRDVOL": q["vol"],
                                "TDD_HGPRC": q.get("high") or q["price"], "TDD_LWPRC": q.get("low") or q["price"],
                                "TDD_OPNPRC": q.get("open") or q["price"]}
    day = today if intraday else latest
    cands = []
    for c in codes:
        if day not in prices[c]:
            continue
        x = check(c, bars_of(prices[c], day))
        if x:
            cands.append(x)
    log(f"가격·거래량·횡보 조건 통과 {len(cands)}종목: " + ", ".join(x["name"] for x in cands))
    # 장중: 오늘 추정치 우선, 실패 시 전일 확정치 / 장마감 시험: 그날 확정치
    flows, fstatus = k.load_flows(base_day)
    rows = attach_flows(cands, kis, flows, "전일" if intraday else "확정")
    rows.sort(key=lambda x: (-x["score"], -x["cap"], x["code"]))
    # 관리·경고·정지 종목 제외 (장중 모드, 상위부터 TOP_N 이 찰 때까지)
    if kis:
        kept = []
        for x in rows:
            if len(kept) >= CFG["TOP_N"]:
                break
            q = kis.status(x["code"])
            if q and k.bad_status(q, os.getenv("EXCLUDE_LOSS", "0") == "1"):
                log(f"  관리·경고·정지로 제외: {x['name']}")
                continue
            kept.append(x)
        rows = kept
    status = f"조건 통과 {len(cands)} → 수급 통과 {len(rows)} / 수급 CSV: {fstatus}"
    return rows[:CFG["TOP_N"]], status, day


def build_message(rows, day, intraday):
    when = f"{day:%m/%d} {dt.datetime.now(KST):%H:%M} 장중" if intraday else f"{day:%m/%d} 장마감"
    lines = [f"[바닥횡보 급등 TOP{CFG['TOP_N']}] {when}"]
    if not rows:
        lines += ["", "오늘은 조건에 맞는 종목이 없습니다."]
    for j, x in enumerate(rows, 1):
        flow = "+".join(n for n, v in (("외", x["frgn"]), ("기", x["orgn"])) if v > 0)
        lines += ["", f"{j}. {x['name']} {x['score']:.0f}점",
                  f"  {x['price']:,.0f}원 {x['rise']:+.1f}% 고가대비-{x['pullback']:.1f}%",
                  f"  거래량{x['vol_ratio']:.1f}배 {flow}매수" + ("(전일)" if x["flow_src"] == "전일" else ""),
                  f"  고점-{x['drop']:.0f}% 후 {x['box_days']}일 횡보(폭{x['box_range']:.0f}%)"]
    lines += ["", "※ 탐색용, 투자 판단은 본인 책임"]
    return "\n".join(lines)


def record(rows, day):
    PICKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    old = []
    if PICKS_FILE.is_file():
        with PICKS_FILE.open(encoding="utf-8-sig", newline="") as f:
            old = [r for r in csv.DictReader(f) if r["date"] != day.isoformat()]
    cols = ["date", "rank", "code", "name", "score", "entry", "rise", "vol_ratio", "box_days", "flow_src"]
    with PICKS_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(old)
        for j, x in enumerate(rows, 1):
            w.writerow(dict(date=day.isoformat(), rank=j, code=x["code"], name=x["name"], score=x["score"],
                            entry=x["price"], rise=x["rise"], vol_ratio=x["vol_ratio"],
                            box_days=x["box_days"], flow_src=x["flow_src"]))


def wait_until(hhmm):
    h, m = map(int, hhmm.split(":"))
    target = dt.datetime.now(KST).replace(hour=h, minute=m, second=0, microsecond=0)
    if (secs := (target - dt.datetime.now(KST)).total_seconds()) > 0:
        log(f"{hhmm} 까지 {secs / 60:.1f}분 대기")
        time.sleep(secs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true", help="문자 발송")
    ap.add_argument("--force", action="store_true", help="이미 보낸 날짜도 다시 발송")
    ap.add_argument("--offline", action="store_true", help="캐시 일봉만 사용 (장마감 기준)")
    ap.add_argument("--close", action="store_true", help="장마감 일봉 기준 (한국투자 API 안 씀)")
    ap.add_argument("--date", help="기준일 YYYY-MM-DD (장마감 기준 시험용)")
    ap.add_argument("--start-at", help="HH:MM (KST)까지 기다렸다가 조회 시작")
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
    if args.start_at:
        wait_until(args.start_at)

    rows, status, day = scan(today, intraday, args.offline)
    log(status)
    msg = build_message(rows, day, intraday)
    print("\n===== 문자 내용 =====\n" + msg + "\n====================")
    for x in rows:
        log("  상세:", {a: (str(b) if isinstance(b, dt.date) else b) for a, b in x.items()})
    if not args.send:
        log("미리보기만 했습니다. 실제 발송은 --send")
        return
    if not rows and not CFG["SEND_EMPTY"]:
        log("해당 종목이 없어 발송하지 않습니다 (RB_SEND_EMPTY=0).")
        return
    if intraday:
        wait_until(CFG["SEND_AT"])
        if dt.datetime.now(KST).strftime("%H:%M") > "15:20":
            log("15:20이 지나 발송하지 않습니다.")
            sys.exit(2)
    k.send_sms(msg, day, args.force, TAG, subject="바닥횡보 급등 TOP3")
    if rows and intraday:
        record(rows, day)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("실행 실패:", e, file=sys.stderr)
        sys.exit(1)
