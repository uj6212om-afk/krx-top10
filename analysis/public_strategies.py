# -*- coding: utf-8 -*-
"""유튜브·카페에 널리 퍼진 공개 검색식/자동매매 전략을 같은 조건에서 과거 시험.

python analysis/public_strategies.py [cache_dir]

- 데이터: cache/ 의 KRX 일별 시세(그날 상장된 전 종목, 이후 상폐 종목 포함) — 비수정 가격.
- 비용: 왕복 0.25% (수수료+거래세+체결 차이). 단타(다음날 시가 매도)는 0.25%를 그대로 뺌.
- 날짜별로 신호 종목을 같은 금액씩 샀다고 보고, '하루 포트폴리오 수익률'의 평균·t값을 본다
  (같은 날 신호가 몰리는 효과를 줄이기 위해). 시장 평균(같은 날 전 종목 평균)과 비교.
- 하루 최대 5종목(거래대금 큰 순) 제한 결과도 따로 본다 — 실제로 살 수 있는 수에 가깝게.
"""
from __future__ import annotations

import collections
import json
import math
import pathlib
import sys

COST = 0.0025
BAD_NAME = ("스팩", "ETN", "KODEX", "TIGER", "KBSTAR", "RISE", "ACE ", "SOL ", "HANARO", "ARIRANG",
            "KOSEF", "PLUS ", "리츠", "인프라")
BAD_SECT = ("관리종목", "투자주의환기", "SPAC")


def num(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def load(cache_dir: pathlib.Path):
    data = collections.defaultdict(list)
    for f in sorted(cache_dir.glob("*.json")):
        market, d = f.stem.split("_")
        for r in json.loads(f.read_text(encoding="utf-8")):
            c = str(r.get("ISU_CD", ""))
            cl = num(r.get("TDD_CLSPRC"))
            if len(c) != 6 or not c.isdigit() or not cl or c[-1] != "0":
                continue
            name = r.get("ISU_NM", "")
            if any(b in name for b in BAD_NAME):
                continue
            data[c].append(dict(
                d=d, cl=cl, op=num(r.get("TDD_OPNPRC")) or cl, hi=num(r.get("TDD_HGPRC")) or cl,
                lo=num(r.get("TDD_LWPRC")) or cl, vol=num(r.get("ACC_TRDVOL")) or 0,
                val=num(r.get("ACC_TRDVAL")) or 0, cap=num(r.get("MKTCAP")) or 0,
                fluc=num(r.get("FLUC_RT")) or 0, bad=any(b in str(r.get("SECT_TP_NM", "")) for b in BAD_SECT),
                name=name, mkt=market))
    for c in data:
        data[c].sort(key=lambda x: x["d"])
    return data


class S:
    """한 종목의 시계열 + 이동평균 캐시."""

    def __init__(self, rs):
        self.rs = rs
        self.cl = [x["cl"] for x in rs]
        self.vol = [x["vol"] for x in rs]
        self.pc = [0.0]
        self.pv = [0.0]
        for a, v in zip(self.cl, self.vol):
            self.pc.append(self.pc[-1] + a)
            self.pv.append(self.pv[-1] + v)

    def ma(self, t, n):  # t 포함 n일 평균
        return (self.pc[t + 1] - self.pc[t + 1 - n]) / n if t + 1 >= n else None

    def vma(self, t, n):  # t 제외 직전 n일 거래량 평균
        return (self.pv[t] - self.pv[t - n]) / n if t >= n else None


def fwd(s: S, t):
    """신호일 t 종가 매수 기준 이후 수익률. 비정상(분할 등)이면 None."""
    rs, cl = s.rs, s.cl
    if t + 5 >= len(rs):
        return None
    p = cl[t]
    o1, r1, r5 = rs[t + 1]["op"] / p - 1, cl[t + 1] / p - 1, cl[t + 5] / p - 1
    if abs(r1) > 0.35 or abs(o1) > 0.35 or abs(r5) > 0.8:
        return None
    return dict(o1=o1, r1=r1, r5=r5)


# ---------------- 전략 정의 ----------------
# 각 함수: (s, t) -> None 또는 dict(o1, r1, r5[, 기타]) ; 매수는 신호일 종가(변동성 돌파만 장중 가격)

def strat_closing_bet(rise=(5, 20), min_val=3e10, near_hi=0.97, need_align=True, need_high=20):
    """종가베팅: 오늘 강하게 오르고(거래대금 큼) 고가 근처 마감 + 정배열 + N일 신고가 → 종가 매수."""
    def f(s, t):
        r = s.rs[t]
        if not (rise[0] <= r["fluc"] < rise[1]) or r["val"] < min_val or r["cl"] < r["hi"] * near_hi:
            return None
        if t < 60:
            return None
        if need_align:
            m5, m20, m60 = s.ma(t, 5), s.ma(t, 20), s.ma(t, 60)
            if not (r["cl"] > m5 > m20 > m60):
                return None
        if need_high and r["cl"] < max(s.cl[t - need_high:t]):
            return None
        return fwd(s, t)
    return f


def strat_new_high(n=120, vmult=2.0, min_val=5e9):
    """신고가 돌파: 종가가 직전 n일 최고 종가를 넘고 거래량 vmult배 이상."""
    def f(s, t):
        if t < n + 1:
            return None
        r = s.rs[t]
        if r["val"] < min_val or r["cl"] <= max(s.cl[t - n:t]):
            return None
        b = s.vma(t, 20)
        if not b or r["vol"] < vmult * b:
            return None
        return fwd(s, t)
    return f


def strat_pullback(lookback=10, jump=15, jump_vmult=5, dry=0.3):
    """눌림목: 최근 lookback일 안에 장대양봉(+jump%, 거래량 jump_vmult배)이 있었고,
    오늘 거래량이 그날의 dry배 이하로 마르고, 종가가 20일선 위 & 5일선 근처(±3%), 오늘 -3~+2%."""
    def f(s, t):
        if t < 60:
            return None
        r = s.rs[t]
        if not (-3 <= r["fluc"] <= 2) or r["val"] < 1e9:
            return None
        m5, m20 = s.ma(t, 5), s.ma(t, 20)
        if not (r["cl"] > m20 and abs(r["cl"] / m5 - 1) <= 0.03):
            return None
        for i in range(t - lookback, t):
            x = s.rs[i]
            b = s.vma(i, 20)
            if x["fluc"] >= jump and b and x["vol"] >= jump_vmult * b:
                if r["vol"] <= dry * x["vol"] and r["cl"] >= x["op"]:  # 장대양봉 시가 아래로는 안 깨짐
                    return fwd(s, t)
        return None
    return f


def strat_vol_breakout(k=0.5, ma_filter=5, min_cap=1e12):
    """변동성 돌파(래리 윌리엄스, 국내 유튜브 '자동매매 입문' 단골): 시가 + k×(전일 고가-저가) 돌파 시 매수,
    다음날 시가 매도. 대형주(시총 1조+)만. 이평 필터: 전일 종가 > ma_filter일선."""
    def f(s, t):
        if t < 21 or t + 5 >= len(s.rs):
            return None
        r, y = s.rs[t], s.rs[t - 1]
        if y["cap"] < min_cap or r["val"] < 1e9:
            return None
        if ma_filter and y["cl"] <= s.ma(t - 1, ma_filter):
            return None
        tgt = r["op"] + k * (y["hi"] - y["lo"])
        if r["hi"] < tgt or tgt <= 0:
            return None
        buy = max(tgt, r["op"])
        o1 = s.rs[t + 1]["op"] / buy - 1
        if abs(o1) > 0.35:
            return None
        # 하루 5종목 고를 때 '전일' 거래대금 사용 (당일 거래대금은 장중 매수 시점엔 모름 → 미래 참조)
        return dict(o1=o1, r1=s.cl[t + 1] / buy - 1, r5=s.cl[t + 5] / buy - 1, sel=y["val"])
    return f


def strat_ma_reclaim(n=224, vmult=2.0):
    """장기 이평선(224일) 돌파 — '바닥에서 장기선 회복' 류 유튜브 매매법. 어제 종가 < 선, 오늘 종가 > 선, 거래량 2배."""
    def f(s, t):
        if t < n + 1:
            return None
        r = s.rs[t]
        m, my = s.ma(t, n), s.ma(t - 1, n)
        if not (s.cl[t - 1] < my and r["cl"] > m) or r["val"] < 1e9:
            return None
        b = s.vma(t, 20)
        if not b or r["vol"] < vmult * b:
            return None
        return fwd(s, t)
    return f


def strat_golden_cross(a=5, b=20, vmult=1.5):
    def f(s, t):
        if t < 61:
            return None
        if not (s.ma(t - 1, a) <= s.ma(t - 1, b) and s.ma(t, a) > s.ma(t, b)):
            return None
        bv = s.vma(t, 20)
        if not bv or s.rs[t]["vol"] < vmult * bv or s.rs[t]["val"] < 1e9:
            return None
        return fwd(s, t)
    return f


def strat_limit_up():
    """상한가 마감 종목 종가 매수 → 다음날 시가 매도('상한가 따라잡기'). 실제론 잔량 때문에 못 사는 경우 많음."""
    def f(s, t):
        r = s.rs[t]
        if r["fluc"] < 29.5 or r["val"] < 1e9:
            return None
        return fwd(s, t)
    return f


def strat_near_limit(lo=20, hi=29.5):
    """상한가 '근처'(+20~29.5%)로 끝난 종목 — 상한가 잠기지 않아 실제로 종가에 살 수 있었던 쪽."""
    def f(s, t):
        r = s.rs[t]
        if not (lo <= r["fluc"] < hi) or r["val"] < 1e9:
            return None
        return fwd(s, t)
    return f


def strat_vol_breakout_same_day_bias(k=0.5, min_cap=1e12):
    """일부러 틀린 버전: 하루 5종목을 '당일 거래대금'으로 고름(장중엔 알 수 없는 값). 미래 참조 효과 시연용."""
    base = strat_vol_breakout(k=k, ma_filter=0, min_cap=min_cap)
    def f(s, t):
        r = base(s, t)
        if r:
            r["sel"] = s.rs[t]["val"]
        return r
    return f


def strat_rebound_like():
    """비교용: 이 프로젝트 바닥횡보 TOP3 가격 조건(수급 제외) 간이판."""
    def f(s, t):
        if t < 130:
            return None
        r = s.rs[t]
        if r["fluc"] < 10 or r["val"] < 1e9 or r["cl"] < r["hi"] * 0.98 or r["cl"] < 1000 or r["cap"] < 5e10:
            return None
        b = s.vma(t, 20)
        if not b or r["vol"] < 2 * b:
            return None
        win = s.cl[t - 120:t]
        pk = max(win)
        lo_i = min(range(len(win)), key=lambda i: win[i])
        if lo_i < win.index(pk):
            return None
        drop = 1 - win[lo_i] / pk
        box = win[lo_i:]
        if not (0.2 <= drop <= 0.4) or len(box) < 10 or max(box) / min(box) - 1 > 0.15:
            return None
        return fwd(s, t)
    return f


def strat_big_trend_start():
    """하승훈 '대시세 초입'(일봉 근사): 종가 > 240일선, 오늘 거래량 ≥ 전일 5배, 등락률 5%+, 60일 신고가."""
    def f(s, t):
        if t < 241:
            return None
        r = s.rs[t]
        if r["fluc"] < 5 or r["val"] < 1e9 or r["cl"] <= s.ma(t, 240):
            return None
        if s.vol[t - 1] <= 0 or r["vol"] < 5 * s.vol[t - 1] or r["cl"] < max(s.cl[t - 60:t]):
            return None
        return fwd(s, t)
    return f


def strat_kiwoom_swing():
    """키움증권 공개 '스윙 예측': 10봉 안에 전봉 대비 거래량 10배+ & 거래대금 300억+ 날이 있고,
    오늘 거래량 ≤ 최근 5봉 최고 거래량의 10%, 종가 > 5일선."""
    def f(s, t):
        if t < 30:
            return None
        r = s.rs[t]
        if r["cl"] <= s.ma(t, 5) or r["vol"] > 0.1 * max(s.vol[t - 4:t + 1]):
            return None
        for i in range(t - 9, t + 1):
            if s.vol[i - 1] > 0 and s.vol[i] >= 10 * s.vol[i - 1] and s.rs[i]["val"] >= 3e10:
                return fwd(s, t)
        return None
    return f


def strat_siyoon_pullback():
    """시윤주식 공개 '눌림목': 1000원+, 거래량 20만주+, 5봉 전까지 20봉 고저폭 15%+, 5>20>60 정배열,
    어제 종가/20일선 100~105%, 종가 > 5일선, 종가 > 200일선."""
    def f(s, t):
        if t < 201:
            return None
        r = s.rs[t]
        if r["cl"] < 1000 or r["vol"] < 2e5:
            return None
        w = s.cl[t - 24:t - 4]
        if max(w) / min(w) - 1 < 0.15:
            return None
        m5, m20, m60 = s.ma(t, 5), s.ma(t, 20), s.ma(t, 60)
        if not (m5 > m20 > m60) or r["cl"] <= m5 or r["cl"] <= s.ma(t, 200):
            return None
        d = s.cl[t - 1] / s.ma(t - 1, 20)
        if not (1.0 <= d <= 1.05):
            return None
        return fwd(s, t)
    return f


def strat_win80_ma():
    """'승률 80% 이동평균선 검색식'(틸노트 요약 영상): 1000~5만원, 거래량 10만주+, 5/20 골든크로스,
    5>10>20>60 정배열, 종가 ≥ 5·20·60선, 5일선/20일선 100~103%, 거래량 ≥ 20일 평균 2배."""
    def f(s, t):
        if t < 61:
            return None
        r = s.rs[t]
        if not (1000 <= r["cl"] <= 50000) or r["vol"] < 1e5:
            return None
        m5, m10, m20, m60 = s.ma(t, 5), s.ma(t, 10), s.ma(t, 20), s.ma(t, 60)
        if not (s.ma(t - 1, 5) <= s.ma(t - 1, 20) and m5 > m20):
            return None
        if not (m5 > m10 > m20 > m60 and r["cl"] >= m5 and 1.0 <= m5 / m20 <= 1.03):
            return None
        b = s.vma(t, 20)
        if not b or r["vol"] < 2 * b:
            return None
        return fwd(s, t)
    return f


STRATS = [
    ("[공개] 하승훈 대시세초입(240일선위,거래량5배,+5%,60일신고가)", strat_big_trend_start(), "r5"),
    ("[공개] 키움 스윙예측(거래량10배 후 거래량 마름)", strat_kiwoom_swing(), "r5"),
    ("[공개] 시윤주식 눌림목", strat_siyoon_pullback(), "r5"),
    ("[공개] '승률80%' 이평 정배열 골든크로스", strat_win80_ma(), "r5"),
    ("종가베팅(5~20%,300억,고가근접,정배열,20일신고가)", strat_closing_bet(), "o1"),
    ("상한가 종가매수→다음날 시가", strat_limit_up(), "o1"),
    ("상한가 근처(+20~29.5%) 종가매수→다음날 시가", strat_near_limit(), "o1"),
    ("변동성돌파 k0.5 +5일선 (대형주)", strat_vol_breakout(), "o1"),
    ("변동성돌파 k0.5 이평필터 없음 (대형주)", strat_vol_breakout(ma_filter=0), "o1"),
    ("(틀린 시험 예시) 변동성돌파, 당일 거래대금으로 5종목 선택", strat_vol_breakout_same_day_bias(), "o1"),
    ("신고가돌파(120일,거래량2배)", strat_new_high(), "r5"),
    ("눌림목(장대양봉 후 거래량 30%↓)", strat_pullback(), "r5"),
    ("224일선 돌파+거래량2배", strat_ma_reclaim(), "r5"),
    ("5/20 골든크로스+거래량1.5배", strat_golden_cross(), "r5"),
    ("(비교) 바닥횡보 가격조건 간이판", strat_rebound_like(), "r5"),
]


def tstat(xs):
    n = len(xs)
    if n < 3:
        return 0.0
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m / (sd / math.sqrt(n)) if sd else 0.0


def evaluate(sigs, market, key, label, out, cap_per_day=None):
    by = collections.defaultdict(list)
    for x in sigs:
        by[x["d"]].append(x)
    if cap_per_day:
        by = {d: sorted(v, key=lambda x: -x.get("sel", x["val"]))[:cap_per_day] for d, v in by.items()}
    days = sorted(by)
    if len(days) < 5:
        out.append(f"  {label:10s} 표본 부족 (신호일 {len(days)}일)")
        return None
    daily = [sum(x[key] for x in by[d]) / len(by[d]) - COST for d in days]
    excess = [daily[i] - market[days[i]][key] for i in range(len(days)) if days[i] in market]
    alls = [x[key] for d in days for x in by[d]]
    n = len(alls)
    win = sum(a > COST for a in alls) / n
    srt = sorted(alls)
    med = srt[n // 2]
    # 상위 5% 대박 종목을 빼면?
    trim = srt[: int(n * 0.95)] or srt
    # 누적(복리, 하루 자금 전부를 그날 신호에 균등) — 보유기간 겹침 무시한 참고값
    comp = 1.0
    for r in daily:
        comp *= 1 + r if key == "o1" else 1 + r / 5  # 5일 보유는 자금 1/5씩 굴린다고 근사
    out.append(
        f"  {label:10s} 신호일 {len(days):4d}일 건수 {n:6d} | 평균(비용후) {sum(daily) / len(daily) * 100:+.2f}%"
        f" t={tstat(daily):+.1f} | 시장대비 {sum(excess) / max(len(excess), 1) * 100:+.2f}% t={tstat(excess):+.1f}"
        f" | 이긴비율 {win * 100:3.0f}% 중앙값 {(med - COST) * 100:+.2f}% 상위5%제외 {(sum(trim) / len(trim) - COST) * 100:+.2f}%"
        f" | 누적(근사) {(comp - 1) * 100:+.0f}%")
    return dict(days=len(days), mean=sum(daily) / len(daily), t=tstat(daily))


def main():
    cache = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "cache")
    data = load(cache)
    series = {c: S(rs) for c, rs in data.items() if len(rs) > 30}
    alld = sorted({x["d"] for rs in data.values() for x in rs})
    print(f"종목 {len(series)}개, 거래일 {len(alld)}일 ({alld[0]} ~ {alld[-1]})")

    # 시장 평균(같은 날 전 종목 동일가중) — o1/r1/r5 각각
    acc = collections.defaultdict(lambda: collections.defaultdict(list))
    for s in series.values():
        for t in range(len(s.rs) - 5):
            fr = fwd(s, t)
            if fr:
                for k_ in fr:
                    acc[s.rs[t]["d"]][k_].append(fr[k_])
    market = {d: {k_: sum(v) / len(v) for k_, v in m.items()} for d, m in acc.items()}

    days_all = sorted(market)
    cuts = [days_all[0], days_all[len(days_all) // 3], days_all[2 * len(days_all) // 3], "99999999"]
    out = [f"데이터 {alld[0]} ~ {alld[-1]} ({len(alld)}거래일), 종목 {len(series)}개 (보통주, ETF·스팩·우선주 제외)",
           f"비용 왕복 {COST * 100:.2f}% 차감. o1=다음날 시가 매도, r5=5거래일 뒤 종가 매도.",
           "시장대비 = 같은 날 전 종목 평균(동일가중)을 뺀 값. t값 2 이상이어야 '우연은 아닐 가능성'이 높다고 봄.",
           ""]
    mk_o1 = [market[d]["o1"] for d in days_all]
    mk_r5 = [market[d]["r5"] for d in days_all]
    out.append(f"시장 전체 평균: 다음날 시가 {sum(mk_o1) / len(mk_o1) * 100:+.2f}%, 5일 {sum(mk_r5) / len(mk_r5) * 100:+.2f}% (비용 전)")
    out.append("")

    def run(label, fn, key):
        sigs = []
        for c, s in series.items():
            for t in range(len(s.rs) - 5):
                if s.rs[t]["bad"]:
                    continue
                r = fn(s, t)
                if r:
                    r.update(d=s.rs[t]["d"], code=c, name=s.rs[t]["name"], val=s.rs[t]["val"])
                    sigs.append(r)
        out.append(f"■ {label}  [{ '다음날 시가 매도' if key == 'o1' else '5일 보유'}]")
        evaluate(sigs, market, key, "전체", out)
        evaluate(sigs, market, key, "하루5종목", out, cap_per_day=5)
        for i in range(3):
            part = [x for x in sigs if cuts[i] <= x["d"] < cuts[i + 1]]
            evaluate(part, market, key, f"구간{i + 1}", out)
        if key == "o1":
            evaluate(sigs, market, "r1", "다음날종가", out)
        else:
            evaluate(sigs, market, "o1", "다음날시가", out)
        out.append("")
        return sigs

    for label, fn, key in STRATS:
        run(label, fn, key)

    # 과최적화 시연: 종가베팅 변수 조합을 바꿔 가며 → 최고 조합이 뒤 구간에서도 최고인가?
    out.append("■ 과최적화 시연: 종가베팅 조건 48가지를 앞 2/3로 고른 뒤 뒤 1/3에서 확인")
    grid = []
    for rise in [(3, 10), (5, 20), (10, 29.5)]:
        for mv in [5e9, 3e10]:
            for nh in [0.95, 0.98]:
                for al in [True, False]:
                    for hi_n in [0, 20]:
                        grid.append((rise, mv, nh, al, hi_n))
    res = []
    for g in grid:
        fn = strat_closing_bet(*g)
        sigs = []
        for s in series.values():
            for t in range(len(s.rs) - 5):
                if not s.rs[t]["bad"]:
                    r = fn(s, t)
                    if r:
                        r.update(d=s.rs[t]["d"], val=s.rs[t]["val"])
                        sigs.append(r)
        tmp = []
        a = evaluate([x for x in sigs if x["d"] < cuts[2]], market, "o1", "앞", tmp)
        b = evaluate([x for x in sigs if x["d"] >= cuts[2]], market, "o1", "뒤", tmp)
        if a and b:
            res.append((a["mean"], b["mean"], g, a["days"], b["days"]))
    res.sort(key=lambda x: -x[0])
    for i, (a, b, g, da, db) in enumerate(res):
        tag = "★앞구간 1등" if i == 0 else ""
        out.append(f"  상승{g[0]} 대금{g[1] / 1e8:.0f}억 고가{g[2]} 정배열{g[3]} 신고가{g[4]}: "
                   f"앞 {a * 100:+.2f}% ({da}일) → 뒤 {b * 100:+.2f}% ({db}일) {tag}")
    if res:
        ranks_b = sorted(range(len(res)), key=lambda i: -res[i][1])
        out.append(f"  앞구간 1등 조합의 뒤구간 순위: {ranks_b.index(0) + 1}/{len(res)}")
        import statistics
        out.append(f"  앞·뒤 순위 상관(스피어만 근사): {spearman([r[0] for r in res], [r[1] for r in res]):+.2f}")

    text = "\n".join(out)
    print(text)
    dst = pathlib.Path("results")
    dst.mkdir(exist_ok=True)
    (dst / "public_strategies.txt").write_text(text, encoding="utf-8")


def spearman(a, b):
    def rank(v):
        o = sorted(range(len(v)), key=lambda i: v[i])
        r = [0] * len(v)
        for k_, i in enumerate(o):
            r[i] = k_
        return r
    ra, rb = rank(a), rank(b)
    n = len(a)
    ma, mb = sum(ra) / n, sum(rb) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    return cov / (va * vb) if va and vb else 0.0


if __name__ == "__main__":
    main()
