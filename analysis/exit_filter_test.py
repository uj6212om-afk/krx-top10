"""다음주 대응안 과거 시험.
1) 첫 양봉 TOP5: 매도 방법별 (현재 손절·목표·보유일 / 다음날 시가 / 다음날 종가 / 시가 갭상승이면 시가매도)
2) TOP10 V1: 거래대금·시총 하한, 매도 시점(다음날 시가·종가·5일), 시장 급락 다음날
신호일 종가 매수 가정, 비용 0.25%. 수급(B)은 과거 자료가 없어 V1만.
"""
from __future__ import annotations

import datetime as dt
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import krx_top10 as k  # noqa: E402
import firstcandle_top5 as fc  # noqa: E402
import rebound_top3 as rb  # noqa: E402
from krx_top10 import num  # noqa: E402

COST = 0.25


def line(label, v):
    v = [x for x in v if x is not None]
    if not v:
        print(f"{label:34s} 없음")
        return
    print(f"{label:34s} n={len(v):5d} 평균 {st.mean(v):+.2f}% 중앙 {st.median(v):+.2f}% 승률 {sum(x > 0 for x in v) / len(v) * 100:3.0f}%")


def main():
    end = dt.date(2026, 12, 4)
    k.LOOKBACK_DAYS = 900
    prices, latest = k.load_prices(end, offline=False)
    sessions = sorted({d for r in prices.values() for d in r})
    print("기간", sessions[0], "~", sessions[-1], len(sessions), "거래일")

    # 시장 일간 수익률 (보통주 평균)
    mret = {}
    for i in range(1, len(sessions)):
        d, p = sessions[i], sessions[i - 1]
        v = []
        for c, r in prices.items():
            if d in r and p in r:
                a, b = num(r[d].get("TDD_CLSPRC")), num(r[p].get("TDD_CLSPRC"))
                if a and b and abs(a / b - 1) < 0.35:
                    v.append((a / b - 1) * 100)
        if v:
            mret[d] = st.mean(v)

    # ── 1) 첫 양봉
    print("\n===== 첫 양봉 TOP5 매도 방법별 (신호 전체, 상위5 제한 없음) =====")
    res = defaultdict(list)
    test_from = sessions[150]
    for c, r in prices.items():
        last_rec = r.get(latest) or r[max(r)]
        if k.is_excluded_section(last_rec) or not k.is_common_stock(str(last_rec.get("ISU_NM", "")), c):
            continue
        bars = rb.bars_of(r, latest)
        for t in range(1, len(bars) - 20):
            if bars[t]["d"] < test_from:
                continue
            f = fc.features(bars, t)
            if not f:
                continue
            fails, kind = fc.classify(f)
            if fails:
                continue
            f["kind"] = kind
            stop, tgt = fc.plan(f)
            hold = fc.HOLD.get(kind, 1)
            e, n1 = bars[t]["close"], bars[t + 1]
            cur = fc.simulate(bars, t, stop, tgt, hold)
            o = (n1["open"] / e - 1) * 100 - COST
            cl = (n1["close"] / e - 1) * 100 - COST
            gap = o if n1["open"] > e else (cur[0] if cur else None)
            # 시가 갭상승이면 시가 매도, 아니면 현재 방식 / 시가+2% 이상이면 매도
            gap2 = o if n1["open"] >= e * 1.02 else (cur[0] if cur else None)
            mk = mret.get(bars[t]["d"])
            for key in ("전체", kind):
                res[(key, "현재(손절·목표·보유)")].append(cur[0] if cur else None)
                res[(key, "다음날 시가 매도")].append(o)
                res[(key, "다음날 종가 매도")].append(cl)
                res[(key, "갭상승이면 시가 매도")].append(gap)
                res[(key, "시가 +2%↑면 시가 매도")].append(gap2)
                if mk is not None:
                    res[(key, f"현재방식·시장 {'상승' if mk >= 0 else '하락'}일 신호")].append(cur[0] if cur else None)
    for key in sorted({a for a, _ in res}, key=lambda x: (x != "전체", x)):
        print(f"-- {key}")
        for (a, b), v in res.items():
            if a == key:
                line("  " + b, v)

    # ── 2) TOP10 V1
    print("\n===== TOP10 (V1 점수만) 필터·매도 시점별 =====")
    out = defaultdict(list)
    test_days = [d for d in sessions if d >= sessions[130]][-260:-5]
    by_code = {c: sorted(r) for c, r in prices.items()}
    for d in test_days:
        cands = []
        for c, r in prices.items():
            if d not in r:
                continue
            if k.is_excluded_section(r[d]):
                continue
            sub = {x: y for x, y in r.items() if x <= d}
            z = k.analyze(c, sub, d)
            if not z or not k.is_common_stock(z["name"], c):
                continue
            ds = by_code[c]
            i = ds.index(d)
            if i + 5 >= len(ds):
                continue
            e = z["close"]
            n1 = r[ds[i + 1]]
            z["o1"] = (num(n1["TDD_OPNPRC"]) / e - 1) * 100 - COST if num(n1.get("TDD_OPNPRC")) else None
            z["c1"] = (num(n1["TDD_CLSPRC"]) / e - 1) * 100 - COST
            z["c5"] = (num(r[ds[i + 5]]["TDD_CLSPRC"]) / e - 1) * 100 - COST
            z["val_today"] = num(r[d].get("ACC_TRDVAL")) or 0
            cands.append(z)
        if not cands:
            continue
        mk = mret.get(d, 0)

        def top(xs, n=10):
            return sorted(xs, key=lambda x: (-x["V1"], -x["cap"]))[:n]

        variants = {
            "V1 TOP10 (현재와 같은 순위)": top(cands),
            "+ 당일 거래대금 10억 이상": top([x for x in cands if x["val_today"] >= 1e9]),
            "+ 당일 거래대금 30억 이상": top([x for x in cands if x["val_today"] >= 3e9]),
            "+ 시총 1000억 이상": top([x for x in cands if x["cap"] >= 1e11]),
            "+ 대금10억·시총1000억": top([x for x in cands if x["val_today"] >= 1e9 and x["cap"] >= 1e11]),
            "+ 당일 +15% 이상 제외": top([x for x in cands if x["fluc"] < 15]),
            "V1 TOP3": top(cands, 3),
        }
        for name, xs in variants.items():
            for x in xs:
                out[(name, "다음날 시가")].append(x["o1"])
                out[(name, "다음날 종가")].append(x["c1"])
                out[(name, "5일 종가")].append(x["c5"])
        for x in top(cands):
            tag = "시장 -2% 이하 급락일 신호" if mk <= -2 else "시장 +2% 이상 급등일 신호" if mk >= 2 else "시장 보통일 신호"
            out[("V1 TOP10 " + tag, "다음날 종가")].append(x["c1"])
            out[("V1 TOP10 " + tag, "5일 종가")].append(x["c5"])
    print("평가일", test_days[0], "~", test_days[-1], len(test_days), "일 (비용 차감 후)")
    for name in dict.fromkeys(a for a, _ in out):
        print(f"-- {name}")
        for (a, b), v in out.items():
            if a == name:
                line("  " + b, v)


if __name__ == "__main__":
    main()
