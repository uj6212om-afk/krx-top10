# -*- coding: utf-8 -*-
"""바닥횡보 TOP3 성공 패턴 분석 (12/7 롯데지주·HDC·동국홀딩스).

1) 12/7 세 종목(과 그날 후보)의 특징값, 오늘 현재가(한국투자) 수익률
2) 과거 신호(현재 기본값, 수급 제외)를 특징별로 나눠 다음날·5일 성적 비교
   - 시가총액, 코스피/코스닥, 같은 날 신호 수(테마 동시 발생), 같은 업종 동반 상승 수,
     시장 등락, 지주사 여부, PBR(현재값), 시가 갭, 박스 상단 돌파 폭
3) 점수 가산 후보별 '하루 TOP3' 성적 비교

python analysis/rebound_pattern.py [--fetch-from 2024-01-01]
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import krx_top10 as k  # noqa: E402
import rebound_top3 as rb  # noqa: E402
import backtest_rebound as bt  # noqa: E402

PICKS = {"004990": "롯데지주", "012630": "HDC", "001230": "동국홀딩스"}
PICK_DAY = dt.date(2026, 12, 7)
HOLDING = re.compile(r"지주|홀딩스|^HDC$|^LG$|^GS$|^SK$|^CJ$|^LS$|^HD현대$|^한화$|^두산$|^코오롱$|^효성$|^DL$|^OCI$")


def load():
    data = collections.defaultdict(dict)
    for f in sorted(k.CACHE.glob("*_*.json")):
        market, d = f.stem.split("_", 1)
        if not d.isdigit():
            continue
        day = dt.datetime.strptime(d, "%Y%m%d").date()
        for r in json.loads(f.read_text(encoding="utf-8")):
            c = str(r.get("ISU_CD", ""))
            if len(c) == 6 and c.isdigit():
                data[c][day] = {**r, "_market": market}
    return data


def kis_info(kis, codes):
    """현재 업종명·PBR·PER·현재가 (실패한 종목은 빠짐)."""
    out = {}
    for c in codes:
        o, err = kis.get("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100",
                         {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": c})
        if o:
            out[c] = dict(sector=str(o.get("bstp_kor_isnm") or "").strip(), pbr=k.num(o.get("pbr")),
                          per=k.num(o.get("per")), price=k.num(o.get("stck_prpr")),
                          rate=k.num(o.get("prdy_ctrt")), high=k.num(o.get("stck_hgpr")))
    return out


def daily_rises(data):
    """날짜별 {종목: 등락률} (보통주)."""
    by = collections.defaultdict(dict)
    for c, recs in data.items():
        last = recs[max(recs)]
        if not k.is_common_stock(str(last.get("ISU_NM", "")), c):
            continue
        ds = sorted(recs)
        for a, b in zip(ds, ds[1:]):
            p, q = k.num(recs[a].get("TDD_CLSPRC")), k.num(recs[b].get("TDD_CLSPRC"))
            if p and q and abs(q / p - 1) < 0.35:
                by[b][c] = (q / p - 1) * 100
    return by


def enrich(sig, data, rises, sectors, info):
    cnt = collections.Counter(x["d"] for x in sig)
    for x in sig:
        d, c = x["d"], x["code"]
        day = rises.get(d, {})
        x["mkt"] = sum(day.values()) / len(day) if day else 0
        x["n_same_day"] = cnt[d]
        x["n_up10"] = sum(r >= 10 for r in day.values())
        sec = sectors.get(c, "")
        x["sector"] = sec
        same = [r for cc, r in day.items() if cc != c and sec and sectors.get(cc) == sec]
        x["peers5"] = sum(r >= 5 for r in same)
        x["sector_avg"] = sum(same) / len(same) if same else 0
        x["holding"] = bool(HOLDING.search(x["name"])) or "지주" in sec
        x["pbr"] = (info.get(c) or {}).get("pbr")
        bars = rb.bars_of(data[c], d)
        t = len(bars) - 1
        x["gap"] = (bars[t]["open"] / bars[t - 1]["close"] - 1) * 100
        x["breakout"] = (x["price"] / x["box_top"] - 1) * 100
        x["kospi"] = x["market"] in ("STK", "KOSPI", "stk", "kospi")
    return sig


def buckets(sig, out):
    def emit(title, groups):
        out.append(f"--- {title}")
        for label, xs in groups:
            out.append(bt.line(label, xs))

    emit("시가총액", [(f"{lo}~{hi}억", [x for x in sig if lo * 1e8 <= x["cap"] < hi * 1e8])
                   for lo, hi in ((0, 1000), (1000, 3000), (3000, 10000), (10000, 1e9))])
    emit("시장", [("코스피", [x for x in sig if x["kospi"]]), ("코스닥", [x for x in sig if not x["kospi"]])])
    emit("지주사", [("지주사", [x for x in sig if x["holding"]]), ("그 외", [x for x in sig if not x["holding"]])])
    emit("같은 날 바닥횡보 신호 수(테마 동시)", [(f"{lo}~{hi - 1}건", [x for x in sig if lo <= x["n_same_day"] < hi])
                                     for lo, hi in ((1, 2), (2, 3), (3, 5), (5, 999))])
    emit("같은 업종 5%+ 동반 상승 종목 수", [(f"{lo}~{hi - 1}개", [x for x in sig if x["sector"] and lo <= x["peers5"] < hi])
                                   for lo, hi in ((0, 1), (1, 2), (2, 4), (4, 999))]
         + [("업종 모름", [x for x in sig if not x["sector"]])])
    emit("같은 업종 평균 등락", [(f"{lo}~{hi}%", [x for x in sig if x["sector"] and lo <= x["sector_avg"] < hi])
                          for lo, hi in ((-99, 0), (0, 1), (1, 3), (3, 99))])
    emit("시장(보통주 평균) 등락", [(f"{lo}~{hi}%", [x for x in sig if lo <= x["mkt"] < hi])
                            for lo, hi in ((-99, -1), (-1, 0), (0, 1), (1, 99))])
    emit("PBR(현재값, 참고)", [(f"{lo}~{hi}", [x for x in sig if x["pbr"] and lo <= x["pbr"] < hi])
                          for lo, hi in ((0, 0.5), (0.5, 1), (1, 2), (2, 999))])
    emit("시가 갭", [(f"{lo}~{hi}%", [x for x in sig if lo <= x["gap"] < hi])
                   for lo, hi in ((-99, 1), (1, 3), (3, 7), (7, 99))])
    emit("박스 상단 대비 종가", [(f"{lo}~{hi}%", [x for x in sig if lo <= x["breakout"] < hi])
                          for lo, hi in ((-99, 0), (0, 5), (5, 10), (10, 99))])
    emit("하락폭", [(f"{lo}~{hi}%", [x for x in sig if lo <= x["drop"] < hi]) for lo, hi in ((20, 25), (25, 30), (30, 41))])


def bonus_variants(sig, out):
    """점수 가산 후보: 하루 TOP3를 다시 뽑았을 때 성적."""
    def top3(key):
        by = collections.defaultdict(list)
        for x in sig:
            by[x["d"]].append(x)
        return [y for v in by.values() for y in sorted(v, key=lambda x: (-key(x), -x["cap"]))[:3]]

    def cap_pts(x):
        return 10 if x["cap"] >= 1e12 else 6 if x["cap"] >= 3e11 else 3 if x["cap"] >= 1e11 else 0

    def peer_pts(x):
        return min(10, 4 * x["peers5"])

    variants = [
        ("현재 점수", lambda x: x["score"]),
        ("+시총 가산(최대10)", lambda x: x["score"] + cap_pts(x)),
        ("+업종 동반 가산(최대10)", lambda x: x["score"] + peer_pts(x)),
        ("+같은날 신호 2건+ 5점", lambda x: x["score"] + (5 if x["n_same_day"] >= 2 else 0)),
        ("+코스피 5점", lambda x: x["score"] + (5 if x["kospi"] else 0)),
        ("+지주사 5점", lambda x: x["score"] + (5 if x["holding"] else 0)),
        ("+시총+업종", lambda x: x["score"] + cap_pts(x) + peer_pts(x)),
        ("+시총+업종+같은날", lambda x: x["score"] + cap_pts(x) + peer_pts(x) + (5 if x["n_same_day"] >= 2 else 0)),
    ]
    out.append("--- 점수 가산 후보별 하루 TOP3")
    for label, f in variants:
        out.append(bt.line(label, top3(f)))
    out.append("--- 필터 후보 (전체 신호에서 걸렀을 때)")
    for label, xs in (("시총 1000억+", [x for x in sig if x["cap"] >= 1e11]),
                      ("시총 3000억+", [x for x in sig if x["cap"] >= 3e11]),
                      ("업종 동반 1개+", [x for x in sig if x["peers5"] >= 1]),
                      ("시총 3000억+ 또는 업종 동반 1개+", [x for x in sig if x["cap"] >= 3e11 or x["peers5"] >= 1])):
        out.append(bt.line(label, xs))


def combos(sig, out):
    """12/7 패턴(같은 날 여러 종목 동시 신호)과 하락폭 조합."""
    out.append("--- 동시 신호 × 하락폭")
    for lab, f in (("동시1건", lambda x: x["n_same_day"] == 1), ("동시2건+", lambda x: x["n_same_day"] >= 2),
                   ("동시3건+", lambda x: x["n_same_day"] >= 3),
                   ("하락20~30%", lambda x: x["drop"] < 30), ("하락30%+", lambda x: x["drop"] >= 30),
                   ("동시2건+ & 하락<30", lambda x: x["n_same_day"] >= 2 and x["drop"] < 30),
                   ("동시2건+ & 하락30+", lambda x: x["n_same_day"] >= 2 and x["drop"] >= 30),
                   ("동시1건 & 하락<30", lambda x: x["n_same_day"] == 1 and x["drop"] < 30),
                   ("동시1건 & 하락30+", lambda x: x["n_same_day"] == 1 and x["drop"] >= 30),
                   ("동시2건+ 또는 하락<30", lambda x: x["n_same_day"] >= 2 or x["drop"] < 30)):
        xs = [x for x in sig if f(x)]
        r5 = sorted(x["r5"] for x in xs)
        med = f" 5일중앙 {r5[len(r5) // 2]:+.2f}%" if r5 else ""
        out.append(bt.line(lab, xs) + med)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-from")
    args = ap.parse_args()
    if args.fetch_from:
        start = dt.date.fromisoformat(args.fetch_from)
        end = dt.datetime.now(k.KST).date()
        k.LOOKBACK_DAYS = (end - start).days
        k.load_prices(end, offline=False)
    data = load()
    k.log(f"종목 {len(data)}개, 최신 {max(max(r) for r in data.values())}")
    rises = daily_rises(data)
    out = []

    # 업종표: 캐시 있으면 사용, 없거나 모자라면 한국투자로 받음
    kis = None
    try:
        kis = k.Kis()
    except Exception as e:
        k.log("한국투자 접속 실패:", e)
    import newhigh_top5 as nh
    sectors = nh.load_sectors()[0]
    codes = [c for c, r in data.items() if k.is_common_stock(str(r[max(r)].get("ISU_NM", "")), c)]
    if kis and len(sectors) < len(codes) * 0.8:
        sectors = nh.refresh_sectors(kis, codes)
    k.log(f"업종표 {len(sectors)}종목")

    # 1) 12/7 세 종목
    out.append(f"===== {PICK_DAY} 바닥횡보 TOP3 세부 =====")
    sessions = sorted({d for r in data.values() for d in r})
    day_c = []
    for c in codes:
        if PICK_DAY in data[c]:
            x = rb.check(c, rb.bars_of(data[c], PICK_DAY), sessions=sessions)
            if x:
                day_c.append(x)
    out.append(f"그날 가격·거래량·횡보 조건 통과 {len(day_c)}종목: " + ", ".join(x["name"] for x in day_c))
    day = rises.get(PICK_DAY, {})
    out.append(f"그날 보통주 평균 {sum(day.values()) / max(1, len(day)):+.2f}%, 10%+ 상승 {sum(r >= 10 for r in day.values())}종목")
    now_info = kis_info(kis, list(PICKS)) if kis else {}
    for c, name in PICKS.items():
        bars = rb.bars_of(data.get(c, {}), PICK_DAY)
        x = rb.check(c, bars, sessions=sessions) if bars else None
        sec = sectors.get(c, "")
        same = sorted(((r, cc) for cc, r in day.items() if cc != c and sec and sectors.get(cc) == sec), reverse=True)
        line = f"{name}({c}) 업종={sec or '?'} 업종 내 5%+ {sum(r >= 5 for r, _ in same)}개"
        if same:
            line += " [" + ", ".join(f"{data[cc][PICK_DAY].get('ISU_NM')} {r:+.1f}%" for r, cc in same[:6]) + "]"
        out.append(line)
        if x:
            out.append("  " + ", ".join(f"{a}={b}" for a, b in x.items() if a not in ("code", "name")))
            later = [b for b in rb.bars_of(data[c], max(data[c])) if b["d"] > PICK_DAY]
            for b in later:
                out.append(f"  {b['d']} 종가 {b['close']:,.0f} ({(b['close'] / x['price'] - 1) * 100:+.1f}%)")
        n = now_info.get(c)
        if n and x:
            out.append(f"  지금 현재가 {n['price']:,.0f} (12/7 종가 대비 {(n['price'] / x['price'] - 1) * 100:+.1f}%, "
                       f"오늘 {n['rate']:+.1f}%) PBR {n['pbr']} PER {n['per']}")
    out.append("")

    # 2) 과거 신호 특징별
    sig, _ = bt.build(data)
    sig = [x for x in sig if bt.passes(x)]
    k.log(f"현재 기본값 신호 {len(sig)}건")
    info = kis_info(kis, sorted({x["code"] for x in sig})) if kis else {}
    sig = enrich(sig, data, rises, sectors, info)
    for title, xs in (("전체 기간", sig),):
        out.append(f"===== 과거 신호 특징별 ({title}, 현재 기본값·수급 제외) =====")
        out.append(bt.line("전체", xs))
        buckets(xs, out)
        combos(xs, out)
        bonus_variants(xs, out)
    ds = sorted({x["d"] for x in sig})
    mid = ds[len(ds) // 2]
    for title, xs in ((f"앞 절반 ~{mid}", [x for x in sig if x["d"] < mid]),
                      (f"뒤 절반 {mid}~", [x for x in sig if x["d"] >= mid])):
        out.append(f"\n===== {title} =====")
        out.append(bt.line("전체", xs))
        combos(xs, out)
    out.append("\n--- 신호 목록")
    for x in sorted(sig, key=lambda x: x["d"]):
        out.append(f"{x['d']} {x['name']:10s} {x['sector'][:8]:8s} 시총{x['cap'] / 1e8:,.0f}억 +{x['rise']:.0f}% "
                   f"같은날{x['n_same_day']} 업종동반{x['peers5']} 점수{x['score']:.0f} | 다음날 {x['r1']:+.1f}% 5일 {x['r5']:+.1f}%")
    text = "\n".join(out)
    print(text)
    k.OUT.mkdir(parents=True, exist_ok=True)
    (k.OUT / "rebound_pattern.txt").write_text(text, encoding="utf-8")
    (k.OUT / "rebound_pattern_rows.json").write_text(json.dumps(
        [{a: (str(b) if isinstance(b, dt.date) else b) for a, b in x.items()} for x in sig], ensure_ascii=False),
        encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
