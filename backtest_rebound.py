# -*- coding: utf-8 -*-
"""바닥횡보 급등 기준 과거 시험.

python backtest_rebound.py --fetch-from 2024-06-01   # KRX 일봉 받아 cache/ 저장 후 시험
python backtest_rebound.py                           # cache/ 데이터로만 시험

신호일 종가에 샀다고 가정(실제는 15:10 가격)하고 다음날 시가(갭)·다음날 종가·5일 뒤 종가 수익률을 본다.
외국인·기관 수급은 과거 자료가 없어 빼고 시험한다(가격·거래량·횡보 조건만). 비용 왕복 0.25%.
비교군: 같은 날 10% 이상 오른 모든 종목(횡보 조건 없이).
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import sys

import krx_top10 as k
import rebound_top3 as rb

COST = 0.25  # %


def load():
    data = collections.defaultdict(dict)
    for f in sorted(k.CACHE.glob("*.json")):
        market, d = f.stem.split("_")
        day = dt.datetime.strptime(d, "%Y%m%d").date()
        for r in json.loads(f.read_text(encoding="utf-8")):
            c = str(r.get("ISU_CD", ""))
            if len(c) == 6 and c.isdigit():
                data[c][day] = {**r, "_market": market}
    return data


def outcomes(bars, t):
    p = bars[t]["close"]
    if t + 5 >= len(bars):
        return None
    r1 = (bars[t + 1]["close"] / p - 1) * 100
    gap = (bars[t + 1]["open"] / p - 1) * 100
    r5 = (bars[t + 5]["close"] / p - 1) * 100
    hi1 = (bars[t + 1]["high"] / p - 1) * 100
    if abs(r1) > 35 or abs(r5) > 80:  # 분할·병합 등 비정상
        return None
    return dict(r1=r1, gap=gap, r5=r5, hi1=hi1)


def build(data):
    loose = {**rb.CFG, "BOX_RANGE": 25.0, "RISE_MAX": 999.0, "MIN_VALUE": 0.0, "SUSPEND_DAYS": 0,
             "PULLBACK_MAX": 3.0, "DROP_MAX": 101.0}
    sessions = sorted({d for r in data.values() for d in r})
    sig, ctrl = [], []
    for c, recs in data.items():
        last = recs[max(recs)]
        if not k.is_common_stock(str(last.get("ISU_NM", "")), c):
            continue
        bars = rb.bars_of(recs, max(recs))
        for t in range(130, len(bars) - 5):
            b, p = bars[t], bars[t - 1]
            if b["close"] / p["close"] < 1.10 or k.is_excluded_section(recs[b["d"]]):
                continue
            o = outcomes(bars, t)
            if not o:
                continue
            if b["close"] >= 1000 and (p["cap"] or 0) >= 5e10:
                ctrl.append(dict(d=b["d"], rise=(b["close"] / p["close"] - 1) * 100, value=b["val"], **o))
            x = rb.check(c, bars, loose, t=t)
            if x:
                x.update(o, d=b["d"], susp=rb.suspended(bars, t, sessions, rb.CFG["SUSPEND_DAYS"]),
                         frgn=1, orgn=0, flow_src="확정")
                x["score"] = rb.score(x, rb.CFG)
                sig.append(x)
    return sig, ctrl


def passes(x, c=rb.CFG):
    """rebound_top3 현재 기본값(수급 제외)을 통과하는지."""
    return (x["box_range"] <= c["BOX_RANGE"] and c["RISE_MIN"] <= x["rise"] <= c["RISE_MAX"]
            and x["value"] >= c["MIN_VALUE"] * 1e8 and not x["susp"] and x["pullback"] <= c["PULLBACK_MAX"]
            and c["DROP_MIN"] <= x["drop"] <= c["DROP_MAX"])


def avg(v):
    return sum(v) / len(v) if v else 0.0


def line(label, xs):
    if not xs:
        return f"{label:34s} 없음"
    r1, r5, gap = [x["r1"] for x in xs], [x["r5"] for x in xs], [x["gap"] for x in xs]
    days = len({x["d"] for x in xs})
    return (f"{label:34s} n={len(xs):4d}({days:3d}일) | 다음날시가 {avg(gap):+5.2f}% | 다음날 {avg(r1):+5.2f}% "
            f"승률 {sum(r > 0 for r in r1) / len(r1) * 100:3.0f}% | 5일 {avg(r5):+5.2f}% "
            f"승률 {sum(r > 0 for r in r5) / len(r5) * 100:3.0f}% | 5일-비용 {avg(r5) - COST:+5.2f}%")


def top_by_day(xs, n=3):
    by = collections.defaultdict(list)
    for x in xs:
        by[x["d"]].append(x)
    return [y for v in by.values() for y in sorted(v, key=lambda x: (-x["score"], -x["cap"]))[:n]]


def report(sig, ctrl, title):
    out = [f"===== {title} ====="]
    if not sig:
        return out + ["신호 없음"]
    ds = sorted({x["d"] for x in sig})
    out.append(f"신호 기간 {ds[0]} ~ {ds[-1]}")
    out.append(line("비교군: 10%+ 상승 전체", ctrl))
    out.append(line("비교군: 10~25% & 거래대금30억+", [x for x in ctrl if x["rise"] <= 25 and x["value"] >= 3e9]))
    out.append("--- 조합 (외국인·기관 조건 제외)")
    base = [x for x in sig if x["box_range"] <= 20]
    variants = [
        ("현재(폭20, 상한X, 대금X)", base),
        ("폭15", [x for x in sig if x["box_range"] <= 15]),
        ("폭20 + 상승 25%이하", [x for x in base if x["rise"] <= 25]),
        ("폭20 + 거래대금 30억+", [x for x in base if x["value"] >= 3e9]),
        ("폭20 + 정지이력 제외", [x for x in base if not x["susp"]]),
        ("폭20 + 셋 다", [x for x in base if x["rise"] <= 25 and x["value"] >= 3e9 and not x["susp"]]),
        ("폭15 + 셋 다", [x for x in sig if x["box_range"] <= 15 and x["rise"] <= 25
                         and x["value"] >= 3e9 and not x["susp"]]),
        ("1차안(폭20,상승25이하,대금30억,정지)", [x for x in base if x["rise"] <= 25 and x["value"] >= 3e9
                                         and not x["susp"]]),
        ("추천안(현재 기본값)", [x for x in sig if passes(x)]),
    ]
    for label, xs in variants:
        out.append(line(label, xs))
        out.append(line("  └ 하루 TOP3", top_by_day(xs)))
    out.append("--- 구간별 (폭25 이하 전체)")
    for key, cuts, unit in (("box_range", [0, 10, 15, 20, 25.01], "%"), ("rise", [10, 15, 22, 25, 31], "%"),
                            ("value", [0, 1e9, 3e9, 1e10, 1e15], "원"), ("vol_ratio", [2, 3, 5, 10, 1e9], "배"),
                            ("box_days", [10, 15, 20, 30, 999], "일"), ("pullback", [0, 1, 2, 3.01], "%"),
                            ("drop", [20, 30, 40, 60, 101], "%")):
        for lo, hi in zip(cuts, cuts[1:]):
            xs = [x for x in sig if lo <= x[key] < hi]
            fmt = (lambda v: f"{v / 1e8:.0f}억") if unit == "원" else (lambda v: f"{v:g}")
            out.append(line(f"{key} {fmt(lo)}~{fmt(hi) if hi < 1e8 else ''}", xs))
    out.append("--- 점수 구간 (수급 제외 점수)")
    for lo, hi in ((0, 50), (50, 60), (60, 70), (70, 101)):
        out.append(line(f"score {lo}~{hi}", [x for x in sig if lo <= x["score"] < hi]))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-from", help="YYYY-MM-DD 부터 KRX 일봉을 받아 캐시")
    args = ap.parse_args()
    if args.fetch_from:
        start = dt.date.fromisoformat(args.fetch_from)
        end = dt.datetime.now(k.KST).date()
        k.LOOKBACK_DAYS = (end - start).days
        k.log(f"KRX {start} ~ {end} 확인 (받은 날은 건너뜀)")
        k.load_prices(end, offline=False)
    data = load()
    k.log(f"종목 {len(data)}개 로드")
    sig, ctrl = build(data)
    k.log(f"신호 {len(sig)}건, 비교군 {len(ctrl)}건")
    ds = sorted({x["d"] for x in ctrl})
    mid = ds[len(ds) // 2] if ds else None
    out = report(sig, ctrl, "전체 기간")
    if mid:
        out += [""] + report([x for x in sig if x["d"] < mid], [x for x in ctrl if x["d"] < mid], f"앞 절반 (~{mid})")
        out += [""] + report([x for x in sig if x["d"] >= mid], [x for x in ctrl if x["d"] >= mid], f"뒤 절반 ({mid}~)")
    out += ["", "--- 최근 신호 30건 (추천안)"]
    for x in sorted((x for x in sig if passes(x)), key=lambda x: x["d"])[-30:]:
        out.append(f"{x['d']} {x['name']:10s} +{x['rise']:.1f}% 대금{x['value'] / 1e8:.0f}억 폭{x['box_range']:.0f}% "
                   f"{x['box_days']}일 | 다음날 {x['r1']:+.1f}% 5일 {x['r5']:+.1f}%")
    text = "\n".join(out)
    print(text)
    k.OUT.mkdir(parents=True, exist_ok=True)
    (k.OUT / "backtest_rebound.txt").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
