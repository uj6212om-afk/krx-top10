# -*- coding: utf-8 -*-
"""과거 데이터로 점수표 검증.

python backtest.py --fetch-from 2024-01-01   # KRX에서 과거 일봉을 받아 cache/ 에 저장 후 시험
python backtest.py                           # cache/ 에 있는 데이터로만 시험

매일 장마감 가격에 TOP10을 샀다고 가정하고 다음 날·5일 뒤 수익률을 본다.
수급(B)은 과거 자료가 없어 A+C 만 시험한다. 비용은 왕복 0.25%(수수료+세금+체결 차이)로 가정.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import sys

import krx_top10 as k

COST = 0.0025


def load(cache_dir):
    data = collections.defaultdict(list)
    for f in sorted(cache_dir.glob("*.json")):
        market, d = f.stem.split("_")
        for r in json.loads(f.read_text(encoding="utf-8")):
            c = str(r.get("ISU_CD", ""))
            cl = k.num(r.get("TDD_CLSPRC"))
            if len(c) != 6 or not c.isdigit() or not cl:
                continue
            data[c].append(dict(d=d, cl=cl, op=k.num(r.get("TDD_OPNPRC")) or cl,
                                hi=k.num(r.get("TDD_HGPRC")) or cl, vol=k.num(r.get("ACC_TRDVOL")) or 0,
                                val=k.num(r.get("ACC_TRDVAL")) or 0, name=r.get("ISU_NM", ""),
                                sect=r.get("SECT_TP_NM", ""), cap=k.num(r.get("MKTCAP")) or 0,
                                fluc=k.num(r.get("FLUC_RT")) or 0, market=market))
    for c in data:
        data[c].sort(key=lambda x: x["d"])
    return data


def avg(v):
    return sum(v) / len(v) if v else 0.0


def build_rows(data):
    """조건(월간 0~3%, 20일 내 거래량 3배)을 통과한 모든 (날짜, 종목)과 특징값·이후 수익률."""
    rows, market = [], collections.defaultdict(list)
    for c, rs in data.items():
        if not k.is_common_stock(rs[-1]["name"], c):
            continue
        cl = [x["cl"] for x in rs]
        vol = [x["vol"] for x in rs]
        val = [x["val"] for x in rs]
        for t in range(len(rs) - 1):
            r1 = cl[t + 1] / cl[t] - 1
            if abs(r1) < 0.35:
                market[rs[t]["d"]].append(r1)
        for t in range(120, len(rs) - 5):
            if any(b in rs[t]["sect"] for b in k.BAD_SECTIONS):
                continue
            c_ = cl[t - 120:t + 1]
            m20, m60, m120 = avg(c_[-20:]), avg(c_[-60:]), avg(c_[-120:])
            m60p = avg(c_[-65:-5])
            month = (c_[-1] / c_[-21] - 1) * 100
            if not (0 <= month < 3):
                continue
            ev = []
            for i in range(max(20, t - 19), t + 1):
                b = avg(vol[i - 20:i])
                if b > 0 and vol[i] / b >= 3:
                    ev.append((vol[i] / b, i))
            if not ev:
                continue
            ratio, i = max(ev)
            price = cl[t]
            post = (price / cl[i] - 1) * 100
            amount = val[i]
            r1, r5 = cl[t + 1] / price - 1, cl[t + 5] / price - 1
            if abs(r1) > 0.35 or abs(r5) > 0.6:  # 분할·병합 등 비정상 가격
                continue
            a = ((8 if price >= m20 else 0) + (7 if price >= m60 else 0) + (5 if price >= m120 else 0)
                 + (5 if m60 > m60p else 0))
            cs = ((12 if post >= 3 else 8 if post >= 0 else 3 if post >= -3 else 0)
                  + (10 if ratio >= 5 else 6) + (8 if amount >= 1e10 else 5 if amount >= 1e9 else 0))
            rows.append(dict(
                d=rs[t]["d"], code=c, name=rs[t]["name"], A=a, C=cs, score=a + cs, ratio=ratio, post=post,
                amount=amount, since=t - i, val=val[t], cap=rs[t]["cap"], fluc=rs[t]["fluc"],
                a20=price >= m20, a60=price >= m60, a120=price >= m120, up60=m60 > m60p,
                disp20=price / m20 * 100, ret20_120=(m20 / m120 - 1) * 100,
                r1=r1, r5=r5, o1=rs[t + 1]["op"] / price - 1))
    return rows, market


def score_v1(x):
    """재설계안 V1: 앞 1년 데이터에서 두 기간 모두 방향이 같았던 특징만 사용 (최대 40점)."""
    s = 10 if x["since"] <= 2 else 5 if x["since"] <= 9 else 0          # 급증이 최근일수록
    s += 8 if 0 <= x["post"] < 3 else 4 if -3 <= x["post"] < 0 else 2 if 3 <= x["post"] < 10 else 0
    s += 6 if x["ratio"] < 5 else 2                                      # 너무 과한 급증은 감점
    s += 4 if x["amount"] < 1e10 else 0                                  # 급증일 거래대금 100억 미만
    s += 6 if x["cap"] >= 1e12 else 2 if x["cap"] >= 2e11 else 0         # 시가총액
    s += 6 if x["fluc"] >= 3 else 0                                      # 당일 강세
    return s


def summ(label, xs, out):
    if not xs:
        out.append(f"{label:30s} 없음")
        return
    r1 = [x["r1"] for x in xs]
    r5 = [x["r5"] for x in xs]
    out.append(f"{label:30s} n={len(xs):6d} | 다음날 {avg(r1) * 100:+.2f}% 승률 {sum(r > 0 for r in r1) / len(r1) * 100:3.0f}%"
               f" | 5일 {avg(r5) * 100:+.2f}% 승률 {sum(r > 0 for r in r5) / len(r5) * 100:3.0f}%"
               f" | 5일-비용 {(avg(r5) - COST) * 100:+.2f}%")


def top_by_day(rows, key, n=10):
    by = collections.defaultdict(list)
    for x in rows:
        by[x["d"]].append(x)
    out = []
    for d, xs in by.items():
        out += sorted(xs, key=key)[:n]
    return out


def report(rows, market, title):
    out = [f"===== {title} ====="]
    days = sorted({x["d"] for x in rows})
    if not days:
        return out + ["데이터 없음"]
    out.append(f"평가일 {days[0]} ~ {days[-1]} ({len(days)}일)")
    mk = [avg(market[d]) for d in days if market[d]]
    out.append(f"{'시장 전체(같은 날 평균)':30s} 다음날 {avg(mk) * 100:+.2f}%")
    summ("조건 통과 전체", rows, out)
    cur = lambda x: (-x["score"], -x["ratio"], -x["amount"])
    summ("현재 점수 TOP10", top_by_day(rows, cur), out)
    summ("현재 점수 TOP3", top_by_day(rows, cur, 3), out)
    v1 = lambda x: (-score_v1(x), -x["cap"])
    summ("재설계 V1 TOP10", top_by_day(rows, v1), out)
    summ("재설계 V1 TOP3", top_by_day(rows, v1, 3), out)
    big = [x for x in rows if x["cap"] >= 2e11]
    summ("V1 TOP10 (시총 2000억+만)", top_by_day(big, v1), out)
    summ("V1 TOP3 (시총 2000억+만)", top_by_day(big, v1, 3), out)
    out.append("--- 점수 구간")
    for lo, hi in [(0, 30), (30, 40), (40, 46), (46, 56)]:
        summ(f"A+C {lo}~{hi - 1}", [x for x in rows if lo <= x["score"] < hi], out)
    out.append("--- 이동평균 위치")
    for f in ("a20", "a60", "a120", "up60"):
        summ(f"{f}=예", [x for x in rows if x[f]], out)
        summ(f"{f}=아니오", [x for x in rows if not x[f]], out)
    out.append("--- 20일 이격도(종가/20일선)")
    for lo, hi in [(0, 95), (95, 100), (100, 103), (103, 106), (106, 999)]:
        summ(f"이격도 {lo}~{hi}", [x for x in rows if lo <= x["disp20"] < hi], out)
    out.append("--- 거래량 배율")
    for lo, hi in [(3, 4), (4, 5), (5, 8), (8, 1e9)]:
        summ(f"배율 {lo}~{hi if hi < 1e8 else ''}", [x for x in rows if lo <= x["ratio"] < hi], out)
    out.append("--- 급증 후 수익률")
    for lo, hi in [(-99, -3), (-3, 0), (0, 3), (3, 10), (10, 999)]:
        summ(f"급증후 {lo}~{hi}%", [x for x in rows if lo <= x["post"] < hi], out)
    out.append("--- 급증 후 지난 날수")
    for lo, hi in [(0, 3), (3, 10), (10, 20)]:
        summ(f"{lo}~{hi - 1}일", [x for x in rows if lo <= x["since"] < hi], out)
    out.append("--- 급증일 거래대금")
    for lo, hi in [(0, 1e9), (1e9, 1e10), (1e10, 1e16)]:
        summ(f"{lo / 1e8:.0f}억~", [x for x in rows if lo <= x["amount"] < hi], out)
    out.append("--- 당일 거래대금")
    for lo, hi in [(0, 5e8), (5e8, 3e9), (3e9, 1e16)]:
        summ(f"{lo / 1e8:.0f}억~", [x for x in rows if lo <= x["val"] < hi], out)
    out.append("--- 시가총액")
    for lo, hi in [(0, 5e10), (5e10, 2e11), (2e11, 1e12), (1e12, 1e17)]:
        summ(f"{lo / 1e8:.0f}억~", [x for x in rows if lo <= x["cap"] < hi], out)
    out.append("--- 당일 등락률")
    for lo, hi in [(-99, -3), (-3, 0), (0, 3), (3, 8), (8, 99)]:
        summ(f"당일 {lo}~{hi}%", [x for x in rows if lo <= x["fluc"] < hi], out)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-from", help="YYYY-MM-DD 부터 KRX 일봉을 받아 캐시")
    ap.add_argument("--dump", help="특징값을 JSON 으로 저장할 경로")
    args = ap.parse_args()
    if args.fetch_from:
        start = dt.date.fromisoformat(args.fetch_from)
        end = dt.datetime.now(k.KST).date()
        k.LOOKBACK_DAYS = (end - start).days
        k.log(f"KRX {start} ~ {end} 받는 중 (이미 받은 날은 건너뜀)")
        prices, latest = k.load_prices(end, offline=False)
        k.log(f"완료: 최신 {latest}, 종목 {len(prices)}")
    data = load(k.CACHE)
    k.log(f"종목 {len(data)}개 로드")
    rows, market = build_rows(data)
    k.log(f"조건 통과 표본 {len(rows)}개")
    if args.dump:
        k.OUT.mkdir(parents=True, exist_ok=True)
        with open(args.dump, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False)
    days = sorted({x["d"] for x in rows})
    mid = days[len(days) // 2] if days else ""
    out = report(rows, market, "전체 기간")
    out += [""] + report([x for x in rows if x["d"] < mid], market, "앞 절반")
    out += [""] + report([x for x in rows if x["d"] >= mid], market, "뒤 절반")
    text = "\n".join(out)
    print(text)
    k.OUT.mkdir(parents=True, exist_ok=True)
    (k.OUT / "backtest.txt").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
