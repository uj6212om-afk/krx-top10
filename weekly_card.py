"""토요일 주간 성적표 문자: 금요일 종가까지 넣어 TOP10과 첫 양봉 결과를 계산한다.

python weekly_card.py            # 미리보기
python weekly_card.py --send     # 발송 (같은 주는 한 번만)
python weekly_card.py --end 2026-12-04   # 그 날짜가 속한 주
TOP10: 15:02 가격 매수. 전체는 다음날 종가, ★TOP3는 5일 보유(아직 5일이 안 되면 금요일 종가).
첫 양봉: 문자 가격 매수, 다음날 시가가 매수가보다 높으면 시가 매도, 아니면 손절·목표·최대 보유일.
비용 0.25% 차감.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import statistics as st

import krx_top10 as k
from krx_top10 import KST, log, num

FC_PICKS = k.ROOT / "records" / "firstcandle_picks.csv"
COST = k.COST * 100


def read(path):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def bars_after(prices, code, d, end):
    r = prices.get(code.zfill(6), {})
    out = []
    for day in sorted(x for x in r if d < x <= end):
        b = r[day]
        c = num(b.get("TDD_CLSPRC"))
        if c:
            out.append(dict(d=day, open=num(b.get("TDD_OPNPRC")) or c, high=num(b.get("TDD_HGPRC")) or c,
                            low=num(b.get("TDD_LWPRC")) or c, close=c))
    return out


def fc_result(p, bars):
    """(수익률%, 상태). 첫 양봉 문자 규칙대로."""
    e, stop, tgt, hold = num(p["entry"]), num(p["stop"]), num(p["target"]), int(p["hold"])
    if not bars:
        return None, "결과 대기"
    if bars[0]["open"] > e:
        return (bars[0]["open"] / e - 1) * 100 - COST, "시가 매도"
    for i, b in enumerate(bars[:hold]):
        if b["open"] <= stop:
            return (b["open"] / e - 1) * 100 - COST, "손절(갭)"
        if b["low"] <= stop:
            return (stop / e - 1) * 100 - COST, "손절"
        if b["high"] >= tgt:
            return (max(b["open"], tgt) / e - 1) * 100 - COST, "목표"
    if len(bars) >= hold:
        return (bars[hold - 1]["close"] / e - 1) * 100 - COST, f"{hold}일 만기"
    return (bars[-1]["close"] / e - 1) * 100 - COST, "보유 중"


def stat(v):
    v = [x for x in v if x is not None]
    if not v:
        return "결과 없음"
    return f"평균 {st.mean(v):+.1f}% 중앙 {st.median(v):+.1f}% 오른 {sum(x > 0 for x in v)}/{len(v)}"


def build(prices, end):
    mon = end - dt.timedelta(days=end.weekday())
    lines = [f"[주간 성적표] {mon:%m/%d}~{end:%m/%d} (비용 0.25% 뺌)"]
    days = sorted({d for r in prices.values() for d in r if d <= end})
    wk = [d for d in days if d >= mon]
    prev_fri = max([d for d in days if d < mon], default=None)
    if prev_fri:  # 시장: 보통주 평균 주간 등락
        v = []
        for c, r in prices.items():
            if end in r and prev_fri in r and k.is_common_stock(str(r[end].get("ISU_NM", "")), c):
                a, b = num(r[end].get("TDD_CLSPRC")), num(r[prev_fri].get("TDD_CLSPRC"))
                if a and b and abs(a / b - 1) < 0.6:
                    v.append((a / b - 1) * 100)
        if v:
            lines.append(f"시장(보통주 평균) 주간 {st.mean(v):+.1f}%, 오른 종목 {sum(x > 0 for x in v) / len(v) * 100:.0f}%")

    # TOP10
    picks = [p for p in read(k.PICKS_FILE) if mon <= dt.date.fromisoformat(p["date"]) <= end]
    r1, r3, rows3 = [], [], []
    for p in picks:
        d, e = dt.date.fromisoformat(p["date"]), num(p["entry"])
        bars = bars_after(prices, p["code"], d, end)
        x1 = (bars[0]["close"] / e - 1) * 100 - COST if bars and e else None
        r1.append(x1)
        if int(p["rank"]) <= 3:
            b = bars[min(4, len(bars) - 1)] if bars else None
            x5 = (b["close"] / e - 1) * 100 - COST if b and e else None
            r3.append(x5)
            rows3.append((p, x5, len(bars)))
    lines += ["", f"TOP10 다음날 매도: {stat(r1)}"]
    lines.append(f"★TOP3 5일 보유(진행 중은 금요일 종가): {stat(r3)}")
    best = sorted((x for x in rows3 if x[1] is not None), key=lambda x: -x[1])
    if best:
        lines.append(f" 최고 {best[0][0]['name']} {best[0][1]:+.1f}%, 최저 {best[-1][0]['name']} {best[-1][1]:+.1f}%")

    # 첫 양봉
    fcs = [p for p in read(FC_PICKS) if mon <= dt.date.fromisoformat(p["date"]) <= end]
    res = []
    lines += ["", f"첫 양봉 {len(fcs)}건" + (": 이번주 추천 없음" if not fcs else "")]
    for p in fcs:
        d = dt.date.fromisoformat(p["date"])
        r, how = fc_result(p, bars_after(prices, p["code"], d, end))
        res.append(r)
        lines.append(f" {d:%m/%d} {p['name']} " + (f"{r:+.1f}% {how}" if r is not None else how))
    if fcs:
        lines.append(f" 합계: {stat(res)}")

    # 누적 (TOP3 5일, 첫 양봉)
    all3 = []
    for p in read(k.PICKS_FILE):
        if int(p["rank"]) <= 3:
            bars = bars_after(prices, p["code"], dt.date.fromisoformat(p["date"]), end)
            if len(bars) >= 5:
                all3.append((bars[4]["close"] / num(p["entry"]) - 1) * 100 - COST)
    allfc = [fc_result(p, bars_after(prices, p["code"], dt.date.fromisoformat(p["date"]), end))[0]
             for p in read(FC_PICKS)]
    lines += ["", f"누적 ★TOP3 5일: {stat(all3)}", f"누적 첫 양봉: {stat(allfc)}"]
    lines.append(f"거래일 {len(wk)}일 / 기준 {end:%m/%d} 종가")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--end", help="YYYY-MM-DD (기본: 오늘 이전 마지막 거래일)")
    a = ap.parse_args()
    now = dt.datetime.now(KST)
    end = dt.date.fromisoformat(a.end) if a.end else k.previous_session(now.date() - dt.timedelta(days=1))
    prices, latest = k.load_prices(end, offline=False)
    if latest != end:
        raise SystemExit(f"KRX 가격이 아직 {end} 자료가 아님 (최신 {latest}). 나중에 다시 실행하세요.")
    text = build(prices, end)
    print("\n===== 주간 성적표 =====\n" + text + "\n======================")
    if a.send:
        k.send_sms(text, end, a.force, "WEEKLY", subject="주간 성적표")
    else:
        log("미리보기만 했습니다. 실제 발송은 --send")


if __name__ == "__main__":
    main()
