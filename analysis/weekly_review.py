"""주간 실제 추천 복기: 12/1~12/4 보낸 종목의 실제 결과와 원인 분석.
python analysis/weekly_review.py --end 2026-12-04
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import krx_top10 as k  # noqa: E402
from krx_top10 import num  # noqa: E402


def bar(r):
    return dict(open=num(r.get("TDD_OPNPRC")), high=num(r.get("TDD_HGPRC")), low=num(r.get("TDD_LWPRC")),
                close=num(r.get("TDD_CLSPRC")), fluc=num(r.get("FLUC_RT")), val=num(r.get("ACC_TRDVAL")),
                cap=num(r.get("MKTCAP")))


def pc(a, b):
    return (a / b - 1) * 100 if a and b else None


def f(x):
    return "   -  " if x is None else f"{x:+6.1f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--end", default="2026-12-04")
    a = ap.parse_args()
    end = dt.date.fromisoformat(a.end)
    prices, latest = k.load_prices(end, offline=False)
    print("가격 최신일", latest)
    days = sorted({d for r in prices.values() for d in r if d >= dt.date(2026, 11, 24)})
    print("거래일", days)

    # ── 시장: 보통주 평균·중앙값, 시총가중
    print("\n===== 시장 (보통주 전체) =====")
    for d in days[1:]:
        p = days[days.index(d) - 1]
        rs, w = [], []
        for c, r in prices.items():
            if d in r and p in r and k.is_common_stock(str(r[d].get("ISU_NM", "")), c):
                x = pc(num(r[d]["TDD_CLSPRC"]), num(r[p]["TDD_CLSPRC"]))
                cap = num(r[p].get("MKTCAP")) or 0
                if x is not None and abs(x) < 35:
                    rs.append(x)
                    w.append((x, cap))
        tw = sum(c for _, c in w)
        print(f"{d} 평균 {st.mean(rs):+.2f}% 중앙 {st.median(rs):+.2f}% 상승비율 {sum(x > 0 for x in rs) / len(rs) * 100:.0f}%"
              f" 시총가중 {sum(x * c for x, c in w) / tw:+.2f}%")

    # ── TOP10 실제 추천
    picks = list(csv.DictReader(open(Path(__file__).resolve().parent.parent / "records/picks.csv", encoding="utf-8-sig")))
    print("\n===== TOP10 실제 추천 (매수=15:02가, 다음날=다음 거래일 종가) =====")
    print("날짜       순 종목              점수 당일등락 15:02→종가 다음날시가 다음날고가 다음날종가 12/4종가까지")
    rows = []
    for p in picks:
        d = dt.date.fromisoformat(p["date"])
        r = prices.get(p["code"], {})
        e = num(p["entry"])
        if d not in r:
            continue
        b0 = bar(r[d])
        nxt = sorted(x for x in r if x > d)
        b1 = bar(r[nxt[0]]) if nxt else None
        bl = bar(r[nxt[-1]]) if nxt else None
        x = dict(d=d, rank=int(p["rank"]), name=p["name"], score=int(p["score"]), fluc=b0["fluc"],
                 drift=pc(b0["close"], e), o1=pc(b1["open"], e) if b1 else None,
                 h1=pc(b1["high"], e) if b1 else None, c1=pc(b1["close"], e) if b1 else None,
                 last=pc(bl["close"], e) if bl else None, cap=b0["cap"], val=b0["val"],
                 mkt=r[d].get("_market"))
        rows.append(x)
        print(f"{d} {x['rank']:2d} {x['name'][:10]:12s} {x['score']:3d} {f(x['fluc'])} {f(x['drift'])}"
              f"     {f(x['o1'])}    {f(x['h1'])}    {f(x['c1'])}    {f(x['last'])}  시총{(x['cap'] or 0) / 1e8:,.0f}억 대금{(x['val'] or 0) / 1e8:,.0f}억")

    def summ(label, xs, key):
        v = [x[key] for x in xs if x[key] is not None]
        if v:
            print(f"{label:28s} n={len(v):2d} 평균 {st.mean(v):+.2f}% 중앙 {st.median(v):+.2f}% 오른비율 {sum(y > 0 for y in v) / len(v) * 100:.0f}%"
                  f" 최고 {max(v):+.1f} 최저 {min(v):+.1f}")

    print("\n--- 요약")
    summ("15:02→당일종가", rows, "drift")
    summ("다음날 시가", rows, "o1")
    summ("다음날 종가", rows, "c1")
    summ("12/4 종가까지 보유", rows, "last")
    for d in sorted({x["d"] for x in rows}):
        summ(f"{d} 다음날 종가", [x for x in rows if x["d"] == d], "c1")
    summ("TOP3 다음날 종가", [x for x in rows if x["rank"] <= 3], "c1")
    summ("4~10위 다음날 종가", [x for x in rows if x["rank"] > 3], "c1")
    summ("대한전선 뺀 다음날 종가", [x for x in rows if x["name"] != "대한전선"], "c1")
    summ("시총 1조+ 다음날", [x for x in rows if (x["cap"] or 0) >= 1e12], "c1")
    summ("시총 1조 미만 다음날", [x for x in rows if (x["cap"] or 0) < 1e12], "c1")
    summ("당일 +3% 이상 다음날", [x for x in rows if (x["fluc"] or 0) >= 3], "c1")
    summ("당일 +3% 미만 다음날", [x for x in rows if (x["fluc"] or 0) < 3], "c1")
    summ("12/4종가까지 (12/1~12/3 추천)", [x for x in rows if x["d"] < dt.date(2026, 12, 4)], "last")
    names = [x["name"] for x in rows]
    print("중복 추천:", {n: names.count(n) for n in set(names) if names.count(n) > 1})

    # ── 같은 날 조건 통과 전체와 비교 (순위가 도움이 됐나)
    print("\n===== 같은 날 조건 통과 전체(장마감 기준) 다음날 =====")
    for d in days:
        if d < dt.date(2026, 12, 1) or d >= days[-1]:
            continue
        n_ = days[days.index(d) + 1]
        res = []
        for c, r in prices.items():
            if d not in r or n_ not in r:
                continue
            sub = {x: y for x, y in r.items() if x <= d}
            z = k.analyze(c, sub, d)
            if z and k.is_common_stock(z["name"], c):
                res.append((pc(num(r[n_]["TDD_CLSPRC"]), num(r[d]["TDD_CLSPRC"])), z["V1"]))
        v = [x for x, _ in res if x is not None]
        top = sorted(res, key=lambda t: -t[1])[:10]
        print(f"{d} 조건통과 {len(v)}종목 다음날 평균 {st.mean(v):+.2f}% 중앙 {st.median(v):+.2f}% | V1만 상위10 평균 {st.mean([x for x, _ in top]):+.2f}%")

    # ── 첫 양봉 TOP5 실제 추천 (문자 로그에서)
    print("\n===== 첫 양봉 TOP5 실제 추천 (문자 가격 매수, 손절/목표/1일 보유) =====")
    fc = [("2026-12-01", "한컴", 16700, 15530, 19040), ("2026-12-03", "LG씨엔에스", 89600, 83300, 102100),
          ("2026-12-03", "고영", 27500, 25900, 30750), ("2026-12-03", "한전기술", 81100, 76000, 91400)]
    byname = {str(r[max(r)].get("ISU_NM", "")): c for c, r in prices.items()}
    for d, n, e, stop, tgt in fc:
        c = byname.get(n)
        if not c:
            print(n, "코드 못 찾음")
            continue
        r = prices[c]
        d = dt.date.fromisoformat(d)
        b0 = bar(r[d])
        nxt = sorted(x for x in r if x > d)
        print(f"{d} {n}: 당일 종가 {b0['close']:,.0f} ({f(pc(b0['close'], e))}% vs 문자가)")
        for x in nxt:
            b = bar(r[x])
            hit = "손절" if b["low"] <= stop else ("목표" if b["high"] >= tgt else "")
            print(f"   {x} 시 {f(pc(b['open'], e))} 고 {f(pc(b['high'], e))} 저 {f(pc(b['low'], e))} 종 {f(pc(b['close'], e))} {hit}")


if __name__ == "__main__":
    main()
