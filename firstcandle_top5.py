# -*- coding: utf-8 -*-
"""첫 장대양봉 TOP5 (사용자 예시 차트에서 배운 패턴). 두 종류 중 하나만 통과해도 후보:
  [바닥]     긴 하락 뒤 바닥 다지기 → 첫 장대양봉 (아래 1~8)
  [추세돌파] 긴 하락으로 120일선이 아직 내려오는 중 바닥을 찍고, 거래대금이 터진 첫 반등이 전 고점을 만든 뒤
             (5~25일 전, 그날 거래대금 4배 이상)
  [박스돌파] 5>10>20>60>120 정배열에 120일선도 오르는 상승추세 중, 거래대금 터진 반등이 만든 전 고점(5~25일 전) 아래에서
             쉬다가 그 고점을 넘는 첫 장대양봉 (7~30%, 예시: 안랩 2026-11-25)
  [회복돌파] 150일 동안 40% 이상 빠진 뒤 최근(5~40일 전) 바닥을 찍고 회복하다가, 120일선이 아직 내려오는 중에
             60일 최고가를 넘는 10~20% 장대양봉 (예시: 레인보우로보틱스·RFHIC 2026-11-27) 20·60일선 위에서 눌렸다가 그 전 고점(60일 최고가)을 넘는 첫 장대양봉
             상승률은 7% 이상이면 됨 (예시: 파라다이스 2026-11-19, SK바이오팜 2026-11-27 전 고점 돌파)

예시: 현대무벡스·쏠리드 2026-11-27, 올릭스 2026-11-26 (올릭스 11-27은 '두 번째' 양봉이라 제외).
예시 목록은 records/firstcandle_examples.csv 에 쌓고, `--learn` 으로 예시들의 특징값을 보고 기준을 맞춘다.

선정 기준 (모두 만족, 괄호는 설정 이름 FC_...)
  1. 시가총액 1,000억 이상 (MIN_CAP), 오늘 거래대금 100억 이상 (MIN_VALUE)
  2. 하락: 최근 60거래일 고점에서 바닥까지 20% 이상 하락 (DROP_DAYS, DROP_MIN)
  3. 바닥 다지기: 바닥 이후 5거래일 이상 지났고(BASE_MIN_DAYS), 그동안 종가 폭 25% 이내(BASE_RANGE),
     오늘 저가가 바닥을 깨지 않음
  4. 첫 장대양봉: 오늘 10% 이상 20% 이하 상승(RISE_MIN~RISE_MAX), 오늘 종가가 바닥 이후 최고 종가를 넘음,
     최근 5거래일 안에 12% 이상 오른 날이 없음 (FIRST_DAYS, FIRST_RISE)
  5. 단기 이평 돌파: 오늘 종가가 5·10·20일선 모두 위 (BREAK_MAS, 어제 아래였는지는 PREV_BELOW=1일 때만)
  6. 거래대금 폭증: 오늘 거래대금이 직전 20일 평균의 2.5배 이상 (VAL_AVG_DAYS, VAL_MULT)
  7. 고가 대비 밀림 4% 이하 (PULLBACK_MAX)
  8. 과열 제외: 120거래일 최저가 대비 80% 넘게 오른 종목, 60거래일 안에 10% 급등이 4번 이상인 종목
     (사용자 제외 예시: 원익홀딩스 — 저점에서 3배 가까이 오른 뒤 고점 근처에서 위아래로 흔들리는 차트)
  + 신고가 TOP5와 같은 제외 종목, 관리·경고·정지 제외
점수(100): 거래대금 배수 30 · 바닥 기간 20 · 수급(최근 20일 외국인·기관 순매수일) 20 · 업종 동반 15 · 밀림 15
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import math
import os
import sys
from collections import Counter

import krx_top10 as k
import newhigh_top5 as nh
import rebound_top3 as rb
from krx_top10 import KST, log, num


def _env(name, default):
    v = os.getenv(name, "").strip()
    return type(default)(v) if v else default


CFG = dict(
    MIN_CAP=_env("FC_MIN_CAP", 1000.0),          # 억 원
    MIN_VALUE=_env("FC_MIN_VALUE", 100.0),       # 오늘 거래대금 (억 원)
    DROP_DAYS=_env("FC_DROP_DAYS", 60),          # 고점을 찾는 기간 (거래일)
    DROP_MIN=_env("FC_DROP_MIN", 20.0),          # 고점 → 바닥 최소 하락폭 %
    BASE_MIN_DAYS=_env("FC_BASE_MIN_DAYS", 5),   # 바닥 이후 최소 경과일
    BASE_RANGE=_env("FC_BASE_RANGE", 25.0),      # 바닥 이후 종가 최고/최저 폭 %
    RISE_MIN=_env("FC_RISE_MIN", 10.0),
    RISE_MAX=_env("FC_RISE_MAX", 20.0),          # 처음 조건 5번(20% 미만)과 맞춤, 상한가 급등주 제외
    FIRST_DAYS=_env("FC_FIRST_DAYS", 5),         # 이 기간 안에
    FIRST_RISE=_env("FC_FIRST_RISE", 12.0),      # 이만큼 오른 날이 있으면 '첫 양봉' 아님 (예시: 앞선 +9.6%는 허용, 올릭스 전날 +13.5%는 제외)
    BREAK_MAS=_env("FC_BREAK_MAS", "5,10,20"),
    PREV_BELOW=_env("FC_PREV_BELOW", 0),         # 1이면 어제 종가가 단기 이평 하나 이상 아래여야 함 (예시 두 개가 어제 이미 위라 기본 끔)
    MODES=_env("FC_MODES", "longbox,base,trend,box,recovery"),  # recovery = 긴 하락 바닥 후 회복하며 60일 고가 돌파    # box = 정배열 상승추세 중 박스(전 고점) 돌파        # base = 바닥 첫 양봉, trend = 상승추세 저항 돌파 (둘 중 하나만 통과해도 후보)
    TREND=0,                                     # 내부용: trend 판정 중일 때 1
    TREND_MAS=_env("FC_TREND_MAS", "20,60"),     # trend: 이 이평선이 모두 오르는 중
    TREND_DROP_MIN=_env("FC_TREND_DROP_MIN", 8.0),  # trend: 고점 → 바닥 최소 하락폭 (얕은 눌림)
    TREND_RISE_MIN=_env("FC_TREND_RISE_MIN", 7.0),  # trend: 최소 상승률 (예시 SK바이오팜 11/27 +7.85%)
    TREND_BASE_MIN_DAYS=_env("FC_TREND_BASE_MIN_DAYS", 3),  # trend: 눌림 저점 이후 최소 경과일 (예시 SK바이오팜 4일)
    RES_DAYS=_env("FC_RES_DAYS", 60),
    RES_AGE_MIN=_env("FC_RES_AGE_MIN", 5),       # trend: 전 고점이 이 기간 안(최근)에 만들어졌어야 함 (오래된 고점 돌파 제외)
    RES_AGE_MAX=_env("FC_RES_AGE_MAX", 25),
    RES_SPIKE_MIN=_env("FC_RES_SPIKE_MIN", 4.0),  # trend: 전 고점을 만든 날(앞 3일 포함) 거래대금이 20일 평균의 이 배수 이상
    MA120_FALLING=_env("FC_MA120_FALLING", 1),
    DEC_DAYS=_env("FC_DEC_DAYS", 150),           # recovery: 이 기간 최고가 → 최저가
    DEC_MIN=_env("FC_DEC_MIN", 40.0),            # recovery: 최소 하락폭 % (레인보우 62%, RFHIC 66%)
    BOT_AGE_MIN=_env("FC_BOT_AGE_MIN", 5),       # recovery: 그 최저가가 이 기간 안(최근)에 나왔어야 함
    BOT_AGE_MAX=_env("FC_BOT_AGE_MAX", 40),
    RECOV_EXT_MAX=_env("FC_RECOV_EXT_MAX", 120.0),  # recovery: 저점 대비 이미 오른 폭 상한
    BOX_RISE_MAX=_env("FC_BOX_RISE_MAX", 30.0),  # box: 상한가 근처까지 허용 (예시 안랩 11/25)
    BOX_DROP_MAX=_env("FC_BOX_DROP_MAX", 40.0),  # box: 박스 안 눌림(장중 저가 기준)이 이보다 깊으면 제외 (안랩 35%)
    BOX_FIRST_RISE=_env("FC_BOX_FIRST_RISE", 15.0),  # box: 최근 5일 안에 이만큼 오른 날이 있으면 첫 캔들 아님 (안랩 앞선 +12.5% 허용)   # trend: 120일선이 아직 내려오는 중(긴 하락 뒤 바닥)            # trend: 오늘 종가가 직전 이 기간 최고가(전 고점)를 넘어야 함
    TREND_LOOK=_env("FC_TREND_LOOK", 5),         # 이평선 기울기: 오늘 값 > TREND_LOOK 거래일 전 값
    EXT_DAYS=_env("FC_EXT_DAYS", 120),           # 과열 제외: 이 기간 최저가 대비
    EXT_MAX=_env("FC_EXT_MAX", 80.0),            # 이 % 넘게 이미 오른 종목은 제외 (사용자 제외 예시: 원익홀딩스 +130% 이상)
    SPIKE_DAYS=_env("FC_SPIKE_DAYS", 60),        # 과열 제외: 이 기간에
    SPIKE_MAX=_env("FC_SPIKE_MAX", 4),           # 10% 이상 급등한 날이 이만큼 이상이면 제외 (오르내림 반복)
    VAL_AVG_DAYS=_env("FC_VAL_AVG_DAYS", 20),
    VAL_MULT=_env("FC_VAL_MULT", 2.5),
    PULLBACK_MAX=_env("FC_PULLBACK_MAX", 4.0),   # 예시 올릭스 11/26 밀림 3.4%
    FLOW_DAYS=_env("FC_FLOW_DAYS", 20),
    FLOW_MIN=_env("FC_FLOW_MIN", 0),             # 0이면 수급은 점수에만 반영
    PEER_RISE=_env("FC_PEER_RISE", 3.0),
    STOP_MAX=_env("FC_STOP_MAX", 7.0),           # 손절: 양봉 몸통 중간값, 단 매수가 대비 최대 -7%
    R_MULT=_env("FC_R_MULT", 2.0),               # 목표: 매수가 + 손절폭 × 이 배수
    GAP_EXIT=_env("FC_GAP_EXIT", 1),          # 1: 다음날 시가가 매수가보다 높으면 시가 매도 (12/6 과거 시험 889건: 승률 38→60%, 평균 +0.5→+1.0%)
    HOLD=_env("FC_HOLD", "base:1,trend:5,box:5,recovery:10,longbox:20"),  # 유형별 최대 보유일 (11/29 과거 시험: 바닥형은 다음날이 가장 나았고 3일 이상 들면 평균 손실, 회복돌파형은 10일 평균 +2.1%(6건). 추세·박스는 표본 2~3건이라 임시 5일)
    TOP_N=_env("FC_TOP_N", 5),
    # longbox = 장기 박스(몇 달 횡보) 상단을 거래 늘며 처음 돌파 + 이평 정배열 (손가락 예시: 삼현·SK스퀘어·현대차·LG전자·NAVER)
    LB_DAYS=_env("FC_LB_DAYS", 120),          # 이 기간 종가 최고가(박스 상단)를 돌파
    LB_AGE_MIN=_env("FC_LB_AGE_MIN", 15),     # 박스 상단 종가가 이만큼 전 (최근 이미 돌파한 종목 제외: 대한항공 9/22 11일 ✗, 현대차 1/7 19일 ✓)
    LB_MIN_CAP=_env("FC_LB_MIN_CAP", 5000.0), # 억 원. 과거 시험에서 큰 종목일수록 결과가 나음 (삼현 6,129억 ✓)
    LB_RISE_MIN=_env("FC_LB_RISE_MIN", 3.0),
    LB_RISE_MAX=_env("FC_LB_RISE_MAX", 30.0),
    LB_VAL_MULT=_env("FC_LB_VAL_MULT", 2.0),  # 거래대금 20일 평균 대비
    LB_MA60_MIN=_env("FC_LB_MA60_MIN", -1.5), # 60일선 20일 변화율 최소 % (평평하거나 오르는 중)
    LB_BASE_RANGE=_env("FC_LB_BASE_RANGE", 60.0),  # 돌파 전 60일 종가 폭 최대 % (횡보였는지)
    LB_STOP_MAX=_env("FC_LB_STOP_MAX", 8.0),  # 손절: 박스 상단 -2% 와 -8% 중 가까운 쪽
    LB_R_MULT=_env("FC_LB_R_MULT", 2.0),
    LB_BONUS=_env("FC_LB_BONUS", 15.0),       # 장기박스돌파 가산점 (사용자 요청: 적극 추천)
    SHAPE_PTS=_env("FC_SHAPE_PTS", 10.0),   # 예시 차트 닮음 가산점 최대 (0이면 끔, 과거 시험상 효과 불확실해 작게)
    SHAPE_SHOW=_env("FC_SHAPE_SHOW", 0.3),  # 이 이상 닮으면 문자에 "닮은 차트" 표시
    # ── 12/14 엄격 검증 (사용자 요청: 추천 성적 부진 → 120일 신고가·거래량·외국인/기관 매수·거래대금 상위 50) ──
    STRICT=_env("FC_STRICT", 1),              # 1이면 아래 검증을 모두 통과해야 추천 (0이면 예전 방식)
    NEWHIGH_DAYS=_env("FC_NEWHIGH_DAYS", 120),  # 오늘 종가가 직전 이 기간 최고가(장중 고가)를 넘어야 함
    VOL20_MULT=_env("FC_VOL20_MULT", 2.0),    # 오늘 거래량 / 직전 20일 평균 거래량
    VOLPREV_MULT=_env("FC_VOLPREV_MULT", 1.5),  # 오늘 거래량 / 어제 거래량
    TODAY_FLOW=_env("FC_TODAY_FLOW", 1),      # 1이면 오늘(장중 추정) 외국인 또는 기관 순매수 필수
    FLOW_MIN_STRICT=_env("FC_FLOW_MIN_STRICT", 3),  # 최근 20일 중 외국인 또는 기관 순매수일 최소 (처음 조건 6번)
    VALRANK_TOP=_env("FC_VALRANK_TOP", 50),   # 오늘 거래대금 순위 (보통주 전체) 이 안이면 가산점
    VALRANK_PTS=_env("FC_VALRANK_PTS", 10.0),   # 과거 시험: 상위50을 필수로 하면 다음날 성적이 오히려 낮아(+1.76→+1.32%) 가산점만
    VALRANK_REQUIRE=_env("FC_VALRANK_REQUIRE", 0),  # 1이면 거래대금 상위 50 밖은 제외
    SEND_AT=_env("FC_SEND_AT", "15:10"),
    SEND_EMPTY=_env("FC_SEND_EMPTY", 1),
)
BREAK = [int(x) for x in CFG["BREAK_MAS"].split(",")]
TREND_MAS = [int(x) for x in CFG["TREND_MAS"].split(",")]
MODES = [m.strip() for m in CFG["MODES"].split(",") if m.strip()]
HOLD = {a: int(b) for a, b in (x.split(":") for x in CFG["HOLD"].split(","))}
MODE_NAME = {"base": "바닥", "trend": "추세돌파", "box": "박스돌파", "recovery": "회복돌파", "longbox": "장기박스돌파"}


def mode_cfg(mode, cfg=CFG):
    if mode == "trend":
        return {**cfg, "TREND": 1, "DROP_MIN": cfg["TREND_DROP_MIN"], "RISE_MIN": cfg["TREND_RISE_MIN"],
                "BASE_MIN_DAYS": cfg["TREND_BASE_MIN_DAYS"]}
    if mode == "box":
        return {**cfg, "TREND": 1, "BOX": 1, "DROP_MIN": 0.0, "RISE_MIN": cfg["TREND_RISE_MIN"],
                "RISE_MAX": cfg["BOX_RISE_MAX"], "BASE_MIN_DAYS": cfg["TREND_BASE_MIN_DAYS"],
                "MA120_FALLING": 0, "EXT_MAX": 1e9, "SPIKE_MAX": 999, "FIRST_RISE": cfg["BOX_FIRST_RISE"]}
    if mode == "recovery":
        return {**cfg, "RECOV": 1, "DROP_MIN": 0.0, "BASE_MIN_DAYS": 0, "BASE_RANGE": 1e9, "NO_OVER_BASE": 1,
                "FIRST_RISE": 1e9, "EXT_MAX": cfg["RECOV_EXT_MAX"], "SPIKE_MAX": 6}
    if mode == "longbox":
        return {**cfg, "LONGBOX": 1}
    return cfg
TAG = "FIRSTCANDLE"
if (_lb := _env("FC_LOOKBACK", 0)):
    k.LOOKBACK_DAYS = max(k.LOOKBACK_DAYS, _lb)   # 오래된 예시 차트 검증용

EXAMPLES = k.ROOT / "records" / "firstcandle_examples.csv"
PICKS = k.ROOT / "records" / "firstcandle_picks.csv"  # 보낸 종목 기록


# ───────────── 특징값 (기준과 무관하게 계산 → 학습·진단에 같이 씀) ─────────────
def features(bars, t, cfg=CFG):
    if t < max(max(BREAK), max(TREND_MAS) + cfg["TREND_LOOK"], cfg["VAL_AVG_DAYS"], cfg["DROP_DAYS"] // 2) + 1:
        return None
    today, prev = bars[t], bars[t - 1]
    price = today["close"]
    closes = [b["close"] for b in bars[:t + 1]]
    hist = bars[max(0, t - cfg["DROP_DAYS"]):t]
    p = max(range(len(hist)), key=lambda i: hist[i]["high"])
    after = hist[p:]
    lo = p + min(range(len(after)), key=lambda i: after[i]["low"])
    base = hist[lo:]
    base_closes = [b["close"] for b in base]
    vals = [b["val"] for b in bars[t - cfg["VAL_AVG_DAYS"]:t]]
    avg_val = sum(vals) / len(vals) if vals else 0
    ma = {n: sum(closes[-n:]) / n for n in BREAK}
    pma = {n: sum(closes[-n - 1:-1]) / n for n in BREAK}
    recent = [(bars[i]["close"] / bars[i - 1]["close"] - 1) * 100 for i in range(max(1, t - cfg["FIRST_DAYS"]), t)]
    high = max(today["high"] or price, price)
    lk = cfg["TREND_LOOK"]
    slopes = {n: (sum(closes[-n:]) / sum(closes[-n - lk:-lk]) - 1) * 100 for n in TREND_MAS}  # n일선 lk일 변화율 %
    ext_win = bars[max(0, t - cfg["EXT_DAYS"]):t + 1]
    ext_low = min(b["low"] or b["close"] for b in ext_win)
    spikes = sum(1 for i in range(max(1, t - cfg["SPIKE_DAYS"]), t)
                 if (bars[i]["close"] / bars[i - 1]["close"] - 1) * 100 >= 10)
    ma120 = sum(closes[-120:]) / 120 if len(closes) >= 120 else None
    res = {n: max(b["high"] for b in bars[t - n:t]) for n in (20, 60, cfg["RES_DAYS"])}
    # 전 고점이 언제, 어떤 거래로 만들어졌나 (SK바이오팜형: 바닥에서 거래대금 터진 첫 반등이 만든 고점)
    rw = bars[t - cfg["RES_DAYS"]:t]
    ri = max(i for i, b in enumerate(rw) if b["high"] == res[cfg["RES_DAYS"]])
    gi = t - cfg["RES_DAYS"] + ri               # 전 고점 날의 전체 인덱스
    def vratio(i):
        base = [b["val"] for b in bars[max(0, i - 20):i]]
        return bars[i]["val"] / (sum(base) / len(base)) if base and sum(base) else 0
    res_spike = max(vratio(i) for i in range(max(1, gi - 3), gi + 1))
    dw = bars[max(0, t - cfg["DEC_DAYS"]):t]
    di = max(range(len(dw)), key=lambda i: dw[i]["high"])
    li = min(range(len(dw)), key=lambda i: dw[i]["low"] or dw[i]["close"])
    ma120_now = sum(closes[-120:]) / 120 if len(closes) >= 120 else None
    ma120_old = sum(closes[-140:-20]) / 120 if len(closes) >= 140 else None
    lb = cfg["LB_DAYS"]
    if t >= lb + 1:
        pc = closes[t - lb:t]
        hc = max(pc)
        hc_age = lb - max(i for i, c in enumerate(pc) if c == hc)
        b60 = closes[t - 60:t]
        _ma = lambda n, e=t + 1: sum(closes[e - n:e]) / n
        lbf = dict(hc=hc, hc_age=hc_age, lb_break=round((price / hc - 1) * 100, 1),
                   lb_base=round((max(b60) / min(b60) - 1) * 100, 1),
                   ma60_slope=round((_ma(60) / _ma(60, t - 19) - 1) * 100, 1) if t >= 80 else None,
                   aligned4=_ma(5) > _ma(10) > _ma(20) > _ma(60), ma20_gap=round((price / _ma(20) - 1) * 100, 1))
    else:
        lbf = dict(hc=None, hc_age=0, lb_break=-99.0, lb_base=999.0, ma60_slope=None, aligned4=False, ma20_gap=0.0)
    nd = cfg["NEWHIGH_DAYS"]
    prior_hi = max(b["high"] for b in bars[max(0, t - nd):t])
    vols = [b["vol"] for b in bars[t - 20:t]]
    avg_vol = sum(vols) / len(vols) if vols else 0
    return dict(
        **lbf,
        nh_gap=round((price / prior_hi - 1) * 100, 1), nh_full=t >= nd,
        vol20=round(today["vol"] / avg_vol, 1) if avg_vol else 0.0,
        volprev=round(today["vol"] / prev["vol"], 1) if prev["vol"] else 0.0,
        res={n: round((price / v - 1) * 100, 1) for n, v in res.items()},
        dec=round((1 - (dw[li]["low"] or dw[li]["close"]) / dw[di]["high"]) * 100, 1) if di < li else 0.0,
        bot_age=len(dw) - li,
        res_age=t - gi, res_spike=round(res_spike, 1),
        aligned=all(sum(closes[-a:]) / a > sum(closes[-b:]) / b for a, b in ((5, 10), (10, 20), (20, 60), (60, 120)))
        if len(closes) >= 120 else False,
        ma120_slope=round((ma120_now / ma120_old - 1) * 100, 1) if ma120_old else None,
        ext_low=round((price / ext_low - 1) * 100, 1), spikes=spikes,
        ma120_gap=round((price / ma120 - 1) * 100, 1) if ma120 else None,
        slopes={n: round(v, 1) for n, v in slopes.items()}, rising=sum(v > 0 for v in slopes.values()),
        name=today["name"] or prev["name"], price=price, open=today["open"] or prev["close"],
        cap=(prev["cap"] or today["cap"]) * price / prev["close"], value=today["val"],
        rise=round((price / prev["close"] - 1) * 100, 1),
        pullback=round((1 - price / high) * 100, 2),
        drop=round((1 - hist[lo]["low"] / hist[p]["high"]) * 100, 1),
        peak_date=hist[p]["d"], bottom_date=hist[lo]["d"], bottom=hist[lo]["low"],
        base_days=len(base), base_range=round((max(base_closes) / min(base_closes) - 1) * 100, 1),
        over_base=round((price / max(base_closes) - 1) * 100, 1),
        broke_low=bool(today["low"] and today["low"] < hist[lo]["low"]),
        recent_max_rise=round(max(recent), 1) if recent else 0.0,
        recent=[round(x, 1) for x in recent],
        above_mas=all(price > ma[n] for n in BREAK),
        prev_below=any(prev["close"] <= pma[n] for n in BREAK),
        ma_gap=round((price / max(ma.values()) - 1) * 100, 1),
        val_ratio=round(today["val"] / avg_val, 1) if avg_val else 0.0,
    )


def failures(f, cfg=CFG):
    """기준에 걸린 항목 목록 (빈 목록이면 통과)."""
    out = []
    if f["cap"] < cfg["MIN_CAP"] * 1e8:
        out.append(f"시총{f['cap'] / 1e8:,.0f}억")
    if f["value"] < cfg["MIN_VALUE"] * 1e8:
        out.append(f"대금{f['value'] / 1e8:,.0f}억")
    if cfg.get("LONGBOX"):
        if f["lb_break"] <= 0:
            out.append(f"박스상단미돌파({cfg['LB_DAYS']}일종가고점{f['lb_break']:+.1f}%)")
        if f["hc_age"] < cfg["LB_AGE_MIN"]:
            out.append(f"박스아님(고점{f['hc_age']}일전)")
        if not cfg["LB_RISE_MIN"] <= f["rise"] <= cfg["LB_RISE_MAX"]:
            out.append(f"상승{f['rise']:+.1f}%")
        if f["val_ratio"] < cfg["LB_VAL_MULT"]:
            out.append(f"대금배수{f['val_ratio']:.1f}")
        if not f["aligned4"]:
            out.append("정배열아님")
        if f["ma60_slope"] is None or f["ma60_slope"] < cfg["LB_MA60_MIN"]:
            out.append(f"60일선하락({f['ma60_slope']}%)")
        if f["cap"] < cfg["LB_MIN_CAP"] * 1e8:
            out.append(f"박스형시총{f['cap'] / 1e8:,.0f}억")
        if f["lb_base"] > cfg["LB_BASE_RANGE"]:
            out.append(f"횡보아님(60일폭{f['lb_base']:.0f}%)")
        return out
    if f["drop"] < cfg["DROP_MIN"]:
        out.append(f"하락{f['drop']:.0f}%")
    if f["base_days"] < cfg["BASE_MIN_DAYS"]:
        out.append(f"바닥{f['base_days']}일")
    if f["base_range"] > cfg["BASE_RANGE"]:
        out.append(f"바닥폭{f['base_range']:.0f}%")
    if f["broke_low"]:
        out.append("바닥이탈")
    if not cfg["RISE_MIN"] <= f["rise"] <= cfg["RISE_MAX"]:
        out.append(f"상승{f['rise']:+.1f}%")
    if f["over_base"] <= 0 and not cfg.get("NO_OVER_BASE"):
        out.append(f"바닥구간고점미돌파{f['over_base']:+.1f}%")
    if f["recent_max_rise"] >= cfg["FIRST_RISE"]:
        out.append(f"첫양봉아님(최근{f['recent_max_rise']:+.1f}%)")
    if not f["above_mas"]:
        out.append("이평아래")
    if cfg["PREV_BELOW"] and not f["prev_below"]:
        out.append("어제이미이평위")
    if f["val_ratio"] < cfg["VAL_MULT"]:
        out.append(f"대금배수{f['val_ratio']:.1f}")
    if f["pullback"] > cfg["PULLBACK_MAX"]:
        out.append(f"밀림{f['pullback']:.1f}%")
    if f["ext_low"] > cfg["EXT_MAX"]:
        out.append(f"과열(저점대비+{f['ext_low']:.0f}%)")
    if f["spikes"] >= cfg["SPIKE_MAX"]:
        out.append(f"급등반복({f['spikes']}회)")
    if cfg["TREND"] and f["rising"] < len(f["slopes"]):
        out.append("이평하락(" + "/".join(f"{n}일{v:+.1f}%" for n, v in f["slopes"].items() if v <= 0) + ")")
    if cfg["TREND"] and f["res"][cfg["RES_DAYS"]] <= 0:
        out.append(f"저항미돌파({cfg['RES_DAYS']}일고가{f['res'][cfg['RES_DAYS']]:+.1f}%)")
    if cfg["TREND"] and not cfg["RES_AGE_MIN"] <= f["res_age"] <= cfg["RES_AGE_MAX"]:
        out.append(f"전고점시기({f['res_age']}일전)")
    if cfg["TREND"] and f["res_spike"] < cfg["RES_SPIKE_MIN"]:
        out.append(f"전고점거래약함({f['res_spike']}배)")
    if cfg.get("RECOV"):
        if not cfg["BOT_AGE_MIN"] <= f["bot_age"] <= cfg["BOT_AGE_MAX"]:
            out.append(f"바닥시기({f['bot_age']}일전)")
        if f["dec"] < cfg["DEC_MIN"]:
            out.append(f"긴하락부족({f['dec']:.0f}%)")
        if f["res"][60] <= 0:
            out.append(f"60일고가미돌파({f['res'][60]:+.1f}%)")
        if f["ma120_slope"] is None or f["ma120_slope"] > 0:
            out.append(f"120일선상승({f['ma120_slope']}%)")
    if cfg.get("BOX") and not f["aligned"]:
        out.append("정배열아님")
    if cfg.get("BOX") and (f["ma120_slope"] is None or f["ma120_slope"] <= 0):
        out.append(f"120일선하락({f['ma120_slope']}%)")
    if cfg.get("BOX") and f["drop"] > cfg["BOX_DROP_MAX"]:
        out.append(f"박스눌림깊음({f['drop']:.0f}%)")
    if cfg["TREND"] and cfg["MA120_FALLING"] and (f["ma120_slope"] is None or f["ma120_slope"] > 0):
        out.append(f"120일선상승({f['ma120_slope']}%)")
    return out


def strict_fails(f, cfg=CFG):
    """엄격 검증 (가격·거래량 부분). 수급·거래대금 순위는 scan 에서 따로 본다."""
    if not cfg["STRICT"]:
        return []
    out = []
    if not f["nh_full"] or f["nh_gap"] <= 0:
        out.append(f"{cfg['NEWHIGH_DAYS']}일신고가아님({f['nh_gap']:+.1f}%)")
    if f["vol20"] < cfg["VOL20_MULT"]:
        out.append(f"거래량20일평균({f['vol20']}배)")
    if f["volprev"] < cfg["VOLPREV_MULT"]:
        out.append(f"거래량전일대비({f['volprev']}배)")
    return out


def value_ranks(prices, codes, day):
    """오늘 거래대금 순위 {code: 순위(1부터)} (보통주 기준)."""
    vals = [(num(prices[c][day].get("ACC_TRDVAL")) or 0, c) for c in codes if day in prices[c]]
    vals.sort(reverse=True)
    return {c: i for i, (_, c) in enumerate(vals, 1)}


def plan(f, cfg=CFG):
    """(손절가, 목표가). 손절 = 오늘 양봉 몸통 중간(시가·현재가 평균), 최대 -STOP_MAX%."""
    price = f["price"]
    if f.get("kind") == "longbox":
        stop = min(max(f["hc"] * 0.98, price * (1 - cfg["LB_STOP_MAX"] / 100)), price * 0.97)
        return stop, price + cfg["LB_R_MULT"] * (price - stop)
    stop = max((f["open"] + price) / 2, price * (1 - cfg["STOP_MAX"] / 100))
    stop = min(stop, price * 0.98)
    return stop, price + cfg["R_MULT"] * (price - stop)


def simulate(bars, t, stop, target, hold, cost=0.25):
    """신호일 종가 매수 → 손절/목표/보유일 만기 중 먼저 오는 것. 수익률 %(비용 차감), 보유일."""
    entry = bars[t]["close"]
    for k_ in range(1, hold + 1):
        if t + k_ >= len(bars):
            return None
        b = bars[t + k_]
        if k_ == 1 and CFG["GAP_EXIT"] and b["open"] > entry:  # 다음날 갭상승이면 시가 매도
            return (b["open"] / entry - 1) * 100 - cost, k_
        if b["open"] <= stop:
            return (b["open"] / entry - 1) * 100 - cost, k_
        if b["low"] <= stop:
            return (stop / entry - 1) * 100 - cost, k_
        if b["high"] >= target:
            return (max(b["open"], target) / entry - 1) * 100 - cost, k_
    return (bars[t + hold]["close"] / entry - 1) * 100 - cost, hold


def classify(f, modes=None):
    """(걸린 조건, 통과한 종류). 여러 종류 중 하나라도 통과하면 통과. 못 하면 걸린 게 가장 적은 종류의 사유."""
    best = None
    sf = strict_fails(f)
    for m in modes or MODES:
        fails = failures(f, mode_cfg(m)) + sf
        if not fails:
            return [], m
        if best is None or len(fails) < len(best[0]):
            best = (fails, m)
    return best


def score(x, cfg=CFG):
    s = 30 * min(1, max(0, (x["val_ratio"] - cfg["VAL_MULT"]) / 5))      # 2.5배 0 … 7.5배 이상 30
    s += 20 * min(1, x["base_days"] / 20)                                 # 바닥 20일 이상 만점
    s += 20 * min(1, max(0, x["fdays"] + x["idays"]) / 20)
    s += 15 * min(1, x["peers"] / 3)
    s += 15 * max(0, 1 - x["pullback"] / cfg["PULLBACK_MAX"]) if cfg["PULLBACK_MAX"] > 0 else 15
    s += 10 * x["rising"] / max(1, len(x["slopes"]))                     # 오르는 이평선 비율 (가산점)
    return round(s, 1)



# ───────────── 차트 모양 닮음 (예시 기반 가산점, 거르는 기준은 그대로) ─────────────
# 특징값 이름, 비교 눈금 (이만큼 차이 나면 거리 1)
SHAPE_KEYS = (("rise", 5), ("val_ratio", 0), ("ext_low", 30), ("ma120_gap", 15), ("slope20", 3), ("slope60", 3),
              ("drop", 10), ("base_range", 10), ("pullback", 2), ("res60", 8), ("spikes", 2), ("ma_gap", 6),
              ("res_age", 15), ("res_spike", 0))


def shape_vec(f):
    g = {**f, "slope20": f["slopes"].get(20, 0), "slope60": f["slopes"].get(60, 0), "res60": f["res"].get(60, 0)}
    v = []
    for key, sc in SHAPE_KEYS:
        x = g.get(key)
        x = 0.0 if x is None else float(x)
        v.append(math.log(max(x, 0.1)) / 0.5 if sc == 0 else x / sc)   # 대금배수는 로그 눈금
    return v


def shape_refs(prices):
    """예시 파일의 추천·모양·제외 예시를 특징 벡터로. 반환: [(이름, 날짜, 좋음여부, 벡터)]"""
    refs = []
    for r in load_examples():
        code, d = r["code"].strip().zfill(6), dt.date.fromisoformat(r["date"])
        label = (r.get("label") or "good").strip()
        if label == "probe" or code not in prices:
            continue
        bars = rb.bars_of(prices[code], d)
        if not bars or bars[-1]["d"] != d or not (f := features(bars, len(bars) - 1)):
            continue
        refs.append((r.get("name") or f["name"], d, label != "bad", shape_vec(f), code))
    return refs


def shape_match(f, refs, code=None, day=None):
    """(가산점, 가장 닮은 좋은 예시 이름, 닮음 0~1). 좋은 예시를 닮을수록 +, 제외 예시를 닮을수록 -."""
    if not refs or not CFG["SHAPE_PTS"]:
        return 0.0, "", 0.0
    v = shape_vec(f)
    best = {True: (0.0, ""), False: (0.0, "")}
    for name, d, good, rv, rc in refs:
        if rc == code and d == day:
            continue
        dist = math.sqrt(sum((a - b) ** 2 for a, b in zip(v, rv)) / len(v))
        sim = math.exp(-dist ** 2)
        if sim > best[good][0]:
            best[good] = (sim, name)
    pts = CFG["SHAPE_PTS"] * (best[True][0] - best[False][0])
    return round(pts, 1), best[True][1], round(best[True][0], 2)

# ───────────── 선정 ─────────────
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
    k.MARKET["chg"] = k.market_change(prices, day)
    log(f"시장 평균 등락률(보통주): {k.MARKET['chg']:+.2f}%" if k.MARKET["chg"] is not None else "시장 평균 계산 불가")
    rises, cands, diag, why = {}, [], [], Counter()
    for dc in [x for x in os.getenv("FC_DIAG_CODES", "").split(",") if x]:
        if dc not in codes or day not in prices.get(dc, {}):
            print(f"### 진단종목 {dc}: 오늘 대상 목록에 없음 (보통주 목록/일봉 없음)")
    for c in codes:
        if day not in prices[c]:
            continue
        bars = rb.bars_of(prices[c], day)
        if len(bars) < 2:
            continue
        rises[c] = (bars[-1]["close"] / bars[-2]["close"] - 1) * 100
        f = features(bars, len(bars) - 1)
        if not f:
            if c in os.getenv("FC_DIAG_CODES", "").split(","):
                print(f"\n### 진단종목 {c}: 상장기간 부족(특징값 계산 불가), 일봉 {len(bars)}개")
            why["상장기간 부족"] += 1
            continue
        fails, kind = classify(f)
        if c in os.getenv("FC_DIAG_CODES", "").split(","):
            print(f"\n### 진단종목 {f['name']}({c}) 상승{f['rise']:+.1f}% 시총{f['cap']/1e8:,.0f}억 대금{f['value']/1e8:,.0f}억 대금배수{f['val_ratio']} "
                  f"하락{f['drop']:.0f}% 바닥{f['base_days']}일 폭{f['base_range']:.0f}% 밀림{f['pullback']:.1f}% 저점대비+{f['ext_low']:.0f}% "
                  f"120일신고가갭{f['nh_gap']:+.1f}% 거래량20일{f['vol20']}배 전일{f['volprev']}배")
            for m in MODES:
                print(f"   [{MODE_NAME.get(m, m)}] " + (", ".join(failures(f, mode_cfg(m)) + strict_fails(f)) or "모두 통과"))
        for x in fails:
            why[x.rstrip("0123456789.,%억일+-()").split("(")[0]] += 1
        if min(CFG["RISE_MIN"], CFG["TREND_RISE_MIN"]) <= f["rise"] <= max(CFG["RISE_MAX"], CFG["BOX_RISE_MAX"]):
            diag.append((c, f, fails))
        if not fails:
            cands.append({**f, "code": c, "kind": kind})
    log("걸린 조건(중복 포함):", ", ".join(f"{a} {b}" for a, b in why.most_common()))
    if show:
        diag.sort(key=lambda x: (len(x[2]), -x[1]["rise"]))
        print(f"\n===== 진단: {day} 상승률 {CFG['RISE_MIN']:.0f}% 이상 {len(diag)}종목 (걸린 조건 적은 순) =====")
        for c, f, fails in diag[:60]:
            print(f"{f['name']}({c}) {f['rise']:+.1f}% 대금{f['value'] / 1e8:,.0f}억 대금배수{f['val_ratio']} "
                  f"하락{f['drop']:.0f}% 바닥{f['base_days']}일 폭{f['base_range']:.0f}% | "
                  + (", ".join(fails) or "모두 통과"))
        print("====================")
    log(f"가격 조건 통과 {len(cands)}종목: " + ", ".join(x["name"] for x in cands))
    ranks = value_ranks(prices, codes, day)
    for x in cands:
        x["vrank"] = ranks.get(x["code"], 9999)
    if CFG["STRICT"] and CFG["VALRANK_REQUIRE"]:
        for x in [x for x in cands if x["vrank"] > CFG["VALRANK_TOP"]]:
            log(f"  거래대금 {x['vrank']}위라 제외: {x['name']}")
        cands = [x for x in cands if x["vrank"] <= CFG["VALRANK_TOP"]]
    refs = shape_refs(prices)
    rows = []
    for x in cands:
        fd = None
        if kis:
            q = kis.status(x["code"])
            if q and k.bad_status(q, False):
                log(f"  관리·경고·정지로 제외: {x['name']}")
                continue
            fd = nh.flow_days(kis, x["code"], day if intraday else day + dt.timedelta(days=1), CFG)
        x["fdays"], x["idays"] = fd if fd else (-1, -1)
        if kis and CFG["FLOW_MIN"] and (not fd or max(fd) < CFG["FLOW_MIN"]):
            log(f"  수급 부족으로 제외: {x['name']}")
            continue
        x["tflow"] = None
        if kis and CFG["STRICT"]:
            if not fd or max(fd) < CFG["FLOW_MIN_STRICT"]:
                log(f"  최근 20일 외국인·기관 순매수일 부족으로 제외: {x['name']} {fd}")
                continue
            if CFG["TODAY_FLOW"]:
                tf = rb.today_flow(kis, x["code"]) if intraday else None
                if tf is None and not intraday:   # 장마감·지난 날짜: 그날 확정 수급
                    tf = nh_day_flow(kis, x["code"], day)
                if tf is None:
                    log(f"  오늘 외국인·기관 수급 확인 불가로 제외: {x['name']}")
                    continue
                if tf[0] <= 0 and tf[1] <= 0:
                    log(f"  오늘 외국인·기관 모두 순매도라 제외: {x['name']} 외{tf[0]:+,.0f} 기{tf[1]:+,.0f}")
                    continue
                x["tflow"] = tf
        x["sector"], x["peers"], x["sector_avg"] = nh.sector_peers(x["code"], sectors, rises, CFG)
        x["shape_pts"], x["like"], x["like_sim"] = shape_match(x, refs, x["code"], day)
        x["score"] = round(score(x) + x["shape_pts"] + (CFG["LB_BONUS"] if x["kind"] == "longbox" else 0)
                           + (CFG["VALRANK_PTS"] if x["vrank"] <= CFG["VALRANK_TOP"] else 0), 1)
        x["stop"], x["target"] = plan(x)
        x["hold"] = HOLD.get(x["kind"], 5)
        rows.append(x)
    rows.sort(key=lambda x: (-x["score"], -x["cap"], x["code"]))
    return rows[:CFG["TOP_N"]], f"가격 조건 통과 {len(cands)} → 상태 통과 {len(rows)}", day


def nh_day_flow(kis, code, day):
    """그날 확정 외국인·기관 순매수 (주). 실패하면 None."""
    rows, err = kis.get("/uapi/domestic-stock/v1/quotations/inquire-investor", "FHKST01010900",
                        {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
    for r in rows or []:
        if str(r.get("stck_bsop_date") or "") == f"{day:%Y%m%d}":
            f, o = num(r.get("frgn_ntby_qty")), num(r.get("orgn_ntby_qty"))
            if f is not None and o is not None:
                return f, o
    return None


def k_round(p):
    """호가 단위 근사 반올림."""
    tick = 1 if p < 2000 else 5 if p < 5000 else 10 if p < 20000 else 50 if p < 50000 else 100 if p < 200000 else 500 if p < 500000 else 1000
    return round(p / tick) * tick


def build_message(rows, day, intraday):
    when = f"{day:%m/%d} {dt.datetime.now(KST):%H:%M} 장중" if intraday else f"{day:%m/%d} 장마감"
    lines = [f"[첫 양봉 TOP{CFG['TOP_N']}] {when}", *k.market_line(k.MARKET.get("chg"))]
    if not rows:
        lines += ["", "오늘은 조건에 맞는 종목이 없습니다."]
    for j, x in enumerate(rows, 1):
        flow = f"외{x['fdays']}·기{x['idays']}일" if x["fdays"] >= 0 else "수급?"
        lines += ["", f"{j}. {x['name']} {x['score']:.0f}점 ({MODE_NAME[x['kind']]})",
                  f"  {x['price']:,.0f}원 {x['rise']:+.1f}% 고가대비-{x['pullback']:.1f}%",
                  f"  대금{x['value'] / 1e8:,.0f}억({x['val_ratio']:.1f}배, {x['vrank']}위) 거래량{x['vol20']:.1f}배 {flow}",
                  *([f"  오늘 외{x['tflow'][0]:+,.0f}주 기{x['tflow'][1]:+,.0f}주"] if x.get("tflow") else []),
                  *([f"  {CFG['NEWHIGH_DAYS']}일 신고가 +{x['nh_gap']:.1f}%"] if CFG["STRICT"] else []),
                  *([f"  닮은 차트: {x['like']}"] if x.get("like") and x.get("like_sim", 0) >= CFG["SHAPE_SHOW"] else []),
                  *([f"  다음날 시가 {k_round(x['price']):,.0f}원 넘으면 시가 매도"] if CFG["GAP_EXIT"] else []),
                  f"  {'아니면 ' if CFG['GAP_EXIT'] else ''}손절 {k_round(x['stop']):,.0f} / 목표 {k_round(x['target']):,.0f} / 최대 {x['hold']}일"]
    lines += ["", k.BUY_RULE, "※ 탐색용, 투자 판단은 본인 책임"]
    return "\n".join(lines)


# ───────────── 예시로 배우기 ─────────────
def load_examples():
    if not EXAMPLES.is_file():
        return []
    with EXAMPLES.open(encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if (r.get("code") or "").strip()]


def learn(days_back=60, bt_days=110):
    """예시들의 특징값과 현재 기준 통과 여부, 기준 제안, 최근 기간 신호 수를 보여 준다."""
    ex = load_examples()
    if not ex:
        raise RuntimeError(f"예시 파일이 없습니다: {EXAMPLES}")
    last = max(dt.date.fromisoformat(r["date"]) for r in ex)
    end = k.previous_session(dt.datetime.now(KST).date())
    prices, latest = k.load_prices(max(end, last), False)
    good, bad = [], []
    refs = shape_refs(prices)
    print("\n===== 예시 특징값 =====")
    for r in ex:
        code, d = r["code"].strip().zfill(6), dt.date.fromisoformat(r["date"])
        bars = rb.bars_of(prices.get(code, {}), d)
        if not bars or bars[-1]["d"] != d:
            print(f"{r.get('name', code)} {d}: 일봉 없음")
            continue
        f = features(bars, len(bars) - 1)
        mode = (r.get("mode") or "").strip()
        label = (r.get("label") or "good").strip()
        want = label != "bad"
        # 추천 예시는 지정한 종류로, 제외 예시는 모든 종류에서 걸려야 함
        # 제외 예시는 아직 문자에 안 쓰는 longbox 유형에서도 걸려야 함
        fails = failures(f, mode_cfg(mode)) if (mode and want) else classify(f, list(dict.fromkeys(MODES + ["longbox"])))[0]
        if label in ("shape", "probe"):
            # 모양 예시: 시총·대금 기준 때문에 추천은 안 되지만, 차트 모양은 가산점 비교에 씀
            pts, like, sim = shape_match(f, refs, code, d)
            print(f"[모양] {f['name']} {d} 상승{f['rise']:+.1f}% 대금{f['value'] / 1e8:,.0f}억 시총{f['cap'] / 1e8:,.0f}억 → 걸림: "
                  + (", ".join(fails) or "없음") + f" | 닮은 좋은 예시 {like}({sim})")
            continue
        (good if want else bad).append(f)
        print(f"[{'추천' if want else '제외'}] {f['name']} {d} 상승{f['rise']:+.1f}% 대금배수{f['val_ratio']} 이평기울기{f['slopes']} "
              f"저점대비+{f['ext_low']}% 120일선{f['ma120_gap']:+}% 급등{f['spikes']}회 저항돌파{f['res']} 전고점{f['res_age']}일전·거래{f['res_spike']}배 120일선기울기{f['ma120_slope']}% 정배열{f['aligned']} 고점{f['peak_date']}→저점{f['bottom_date']} {f['bottom']:,.0f} 최근등락{f['recent']} 150일하락{f['dec']}%·바닥{f['bot_age']}일전 "
              f"하락{f['drop']}% 바닥{f['base_days']}일 폭{f['base_range']}% 최근최대{f['recent_max_rise']:+.1f}% "
              f"이평위{f['ma_gap']:+.1f}% 밀림{f['pullback']}% 박스{f['hc_age']}일·돌파{f['lb_break']:+.1f}%·60일폭{f['lb_base']}%·60일선{f['ma60_slope']}%·시총{f['cap'] / 1e8:,.0f}억 → "
              + ("통과" if not fails else "걸림: " + ", ".join(fails))
              + ("  ← 기대와 다름" if bool(fails) == want else ""))
    if good:
        print("\n추천 예시를 모두 통과시키는 가장 엄격한 기준:")
        print(f"  FC_VAL_MULT ≤ {min(f['val_ratio'] for f in good)}  FC_DROP_MIN ≤ {min(f['drop'] for f in good)}  "
              f"FC_BASE_MIN_DAYS ≤ {min(f['base_days'] for f in good)}  FC_BASE_RANGE ≥ {max(f['base_range'] for f in good)}  "
              f"FC_RISE_MIN ≤ {min(f['rise'] for f in good)}  FC_PULLBACK_MAX ≥ {max(f['pullback'] for f in good)}  "
              f"FC_FIRST_RISE > {max(f['recent_max_rise'] for f in good)}")
    # 최근 기간 신호 수 (기준이 너무 느슨한지 확인)
    all_sessions = sorted({d for r in prices.values() for d in r if d <= latest})
    sessions = all_sessions[-days_back:]
    bt_sessions = all_sessions[-bt_days:-1]
    per_day = Counter()
    hits = []
    for c, r in prices.items():
        last_rec = r.get(latest) or r[max(r)]
        if k.is_excluded_section(last_rec) or not k.is_common_stock(str(last_rec.get("ISU_NM", "")), c):
            continue
        bars = rb.bars_of(r, latest)
        idx = {b["d"]: i for i, b in enumerate(bars)}
        for d in sessions:
            if d in idx and (f := features(bars, idx[d])) and not (cl := classify(f))[0]:
                per_day[d] += 1
                hits.append((d, f["name"], f["rise"], f["val_ratio"], f["drop"], f["slopes"], cl[1], shape_match(f, refs, c, d)))
    # 과거 시험: 신호일 종가 매수, 손절·목표·보유일
    bt = {}
    for c, r in prices.items():
        last_rec = r.get(latest) or r[max(r)]
        if k.is_excluded_section(last_rec) or not k.is_common_stock(str(last_rec.get("ISU_NM", "")), c):
            continue
        bars = rb.bars_of(r, latest)
        idx = {b["d"]: i for i, b in enumerate(bars)}
        for d in bt_sessions:
            if d in idx and (f := features(bars, idx[d])) and not (cl := classify(f))[0]:
                bt.setdefault(cl[1], []).append((bars, idx[d], f))
                bt.setdefault("닮음+" if shape_match(f, refs, c, d)[0] > 0 else "닮음-", []).append((bars, idx[d], f))
    print(f"\n===== 과거 시험 (최근 {len(bt_sessions)}거래일 신호, 신호일 종가 매수, 비용 0.25%) =====")
    for kind, sigs in sorted(bt.items()):
        print(f"[{MODE_NAME.get(kind, kind)}] 신호 {len(sigs)}건")
        for rm in (1.5, 2.0, 3.0):
            cells = []
            for hold in (1, 3, 5, 10):
                res = []
                for bars, t, f in sigs:
                    st, tg = plan(f, {**CFG, "R_MULT": rm})
                    if (o := simulate(bars, t, st, tg, hold)):
                        res.append(o[0])
                if res:
                    cells.append(f"{hold}일 평균{sum(res) / len(res):+.1f}% 승률{sum(x > 0 for x in res) / len(res) * 100:.0f}%({len(res)})")
            print(f"  목표 손절폭×{rm}: " + " | ".join(cells))
    n = len(sessions)
    print(f"\n최근 {n}거래일 신호: 총 {sum(per_day.values())}건, 신호 있는 날 {len(per_day)}일 "
          f"(하루 평균 {sum(per_day.values()) / n:.1f}건)")
    print("종류별:", dict(Counter(h[6] for h in hits)))
    for d, name, rise, vr, drop, sl, kind, sm in sorted(hits, key=lambda h: h[0])[-40:]:
        print(f"  {d} [{MODE_NAME[kind]}] {name} {rise:+.1f}% 대금{vr}배 고점-{drop:.0f}% 이평기울기 " + " ".join(f"{n}일{v:+.1f}%" for n, v in sl.items())
              + f" | 모양{sm[0]:+.0f}점 닮음:{sm[1]}({sm[2]})")
    lb_study(prices, latest)


def lb_study(prices, latest, n_sessions=800):
    """장기박스돌파(longbox) 과거 시험: 신호일 종가 매수, 여러 손절·보유일 조합."""
    cfg = mode_cfg("longbox")
    lb = cfg["LB_DAYS"]
    sigs = []
    for c, r in prices.items():
        last_rec = r.get(latest) or r[max(r)]
        if k.is_excluded_section(last_rec) or not k.is_common_stock(str(last_rec.get("ISU_NM", "")), c):
            continue
        bars = rb.bars_of(r, latest)
        cl = [b["close"] for b in bars]
        for t in range(max(lb + 1, len(bars) - n_sessions), len(bars)):
            if cl[t] <= cl[t - 1] * (1 + cfg["LB_RISE_MIN"] / 100) or cl[t] <= max(cl[t - lb:t]):
                continue
            if bars[t]["val"] < cfg["MIN_VALUE"] * 1e8:
                continue
            f = features(bars, t)
            if f and not failures(f, cfg):
                sigs.append((bars, t, {**f, "kind": "longbox", "code": c}))
    print(f"\n===== 장기박스돌파 과거 시험: 최근 {n_sessions}거래일, 신호 {len(sigs)}건 (신호일 종가 매수, 비용 0.25%) =====")
    if not sigs:
        return
    days = sorted({b[t]["d"] for b, t, f in sigs})
    print(f"기간 {days[0]} ~ {days[-1]}, 신호 있는 날 {len(days)}일")
    def run(label, fn):
        cells = []
        for hold in (5, 10, 20, 40):
            res = [o[0] for b, t, f in sigs if (o := fn(b, t, f, hold))]
            if res:
                srt = sorted(res)
                cells.append(f"{hold}일 평균{sum(res) / len(res):+.1f}% 중앙{srt[len(srt) // 2]:+.1f}% 승률{sum(x > 0 for x in res) / len(res) * 100:.0f}%({len(res)})")
        print(f"  {label}: " + " | ".join(cells))
    for rm in (2.0, 3.0):
        run(f"손절 박스상단-2%(최대-8%)·목표 손절폭×{rm:.0f}",
            lambda b, t, f, h, rm=rm: simulate(b, t, *(lambda st: (st, f["price"] + rm * (f["price"] - st)))(plan(f)[0]), h))
    run("손절만(박스상단-2%·최대-8%), 목표 없음", lambda b, t, f, h: simulate(b, t, plan(f)[0], 1e18, h))
    run("손절 -10%만, 목표 없음", lambda b, t, f, h: simulate(b, t, f["price"] * 0.9, 1e18, h))
    run("그냥 보유 (손절·목표 없음)", lambda b, t, f, h: simulate(b, t, 0, 1e18, h))
    # 연도별·상승률별
    for label, cond in (("2024년", lambda f, d: d.year == 2024), ("2025년", lambda f, d: d.year == 2025), ("2026년", lambda f, d: d.year == 2026),
                        ("상승 3~10%", lambda f, d: f["rise"] < 10), ("상승 10% 이상", lambda f, d: f["rise"] >= 10),
                        ("대금 5배 이상", lambda f, d: f["val_ratio"] >= 5)):
        sub = [(b, t, f) for b, t, f in sigs if cond(f, b[t]["d"])]
        res = [o[0] for b, t, f in sub if (o := simulate(b, t, plan(f)[0], 1e18, 20))]
        if res:
            print(f"  [{label}] 20일 손절만: 평균{sum(res) / len(res):+.1f}% 승률{sum(x > 0 for x in res) / len(res) * 100:.0f}%({len(res)})")
    print("  ----- 추가 조건별 (20일 보유, 손절만 / 그냥 보유) -----")
    subsets = (("전체", lambda f: True), ("시총 1조 이상", lambda f: f["cap"] >= 1e12), ("시총 5천억 이상", lambda f: f["cap"] >= 5e11),
               ("대금배수 2~5배", lambda f: f["val_ratio"] < 5), ("돌파폭 5% 이하", lambda f: f["lb_break"] <= 5),
               ("박스 40일 이상", lambda f: f["hc_age"] >= 40), ("120일선 상승", lambda f: (f["ma120_slope"] or 0) > 0),
               ("5개 이평 정배열", lambda f: f["aligned"]), ("20일선 위 15% 이하", lambda f: f["ma20_gap"] <= 15),
               ("시총1조+돌파5%이하", lambda f: f["cap"] >= 1e12 and f["lb_break"] <= 5),
               ("시총1조+120일선상승", lambda f: f["cap"] >= 1e12 and (f["ma120_slope"] or 0) > 0),
               ("시총5천억+박스40일+20일선15%이하", lambda f: f["cap"] >= 5e11 and f["hc_age"] >= 40 and f["ma20_gap"] <= 15))
    for label, cond in subsets:
        sub = [(b, t, f) for b, t, f in sigs if cond(f)]
        r1 = [o[0] for b, t, f in sub if (o := simulate(b, t, plan(f)[0], 1e18, 20))]
        r2 = [o[0] for b, t, f in sub if (o := simulate(b, t, 0, 1e18, 20))]
        if r1:
            med = sorted(r2)[len(r2) // 2]
            print(f"  [{label}] {len(sub)}건 하루{len(sub) / max(1, len(days)):.1f} | 손절만 평균{sum(r1) / len(r1):+.1f}% 승률{sum(x > 0 for x in r1) / len(r1) * 100:.0f}% "
                  f"| 그냥보유 평균{sum(r2) / len(r2):+.1f}% 중앙{med:+.1f}% 승률{sum(x > 0 for x in r2) / len(r2) * 100:.0f}%")
    print("최근 신호 30건:")
    for b, t, f in sorted(sigs, key=lambda x: x[0][x[1]]["d"])[-30:]:
        o = simulate(b, t, plan(f)[0], 1e18, 20)
        print(f"  {b[t]['d']} {f['name']} {f['rise']:+.1f}% 대금{f['val_ratio']}배 박스{f['hc_age']}일 돌파{f['lb_break']:+.1f}% "
              f"→ 20일 {'%+.1f%%' % o[0] if o else '진행중'}")


def strict_study(n_sessions=None):
    """엄격 검증 과거 시험: 지금 기준 신호 vs 120일 신고가·거래량·거래대금 상위 50을 더한 신호.
    외국인·기관 수급은 과거 자료가 없어 빼고 본다. 신호일 종가 매수, 비용 0.25%."""
    end = k.previous_session(dt.datetime.now(KST).date())
    prices, latest = k.load_prices(end, False)
    sessions = sorted({d for r in prices.values() for d in r if d <= latest})
    n_sessions = n_sessions or max(20, len(sessions) - 160)
    test_days = sessions[-n_sessions:]
    log(f"자료 {sessions[0]} ~ {latest} ({len(sessions)}거래일), 시험 {test_days[0]} ~ {test_days[-1]}")
    universe = []
    for c, r in prices.items():
        last_rec = r.get(latest) or r[max(r)]
        if not k.is_excluded_section(last_rec) and k.is_common_stock(str(last_rec.get("ISU_NM", "")), c):
            universe.append(c)
    ranks = {}
    for d in test_days:
        ranks[d] = value_ranks(prices, [c for c in universe if d in prices[c]], d)
    off = {**CFG, "STRICT": 0}
    rows = []   # (그룹 이름들, bars, t, f)
    for c in universe:
        bars = rb.bars_of(prices[c], latest)
        idx = {b["d"]: i for i, b in enumerate(bars)}
        for d in test_days:
            t = idx.get(d)
            if t is None or t < 1:
                continue
            b, pb = bars[t], bars[t - 1]
            rise = (b["close"] / pb["close"] - 1) * 100
            if rise < 3 or b["val"] < CFG["MIN_VALUE"] * 1e8:
                continue
            f = features(bars, t, off)
            if not f:
                continue
            f = {**f, "code": c, "vrank": ranks[d].get(c, 9999)}
            base = next((m for m in MODES if not failures(f, mode_cfg(m, off))), None)
            sf = strict_fails(f, {**CFG, "STRICT": 1})
            top = f["vrank"] <= CFG["VALRANK_TOP"]
            nh_ok = f["nh_full"] and f["nh_gap"] > 0
            groups = ["A. 같은 날 +7% 이상·대금100억 전체"] if rise >= 7 else []
            if base:
                groups.append("B. 지금 기준 신호")
                if nh_ok:
                    groups.append("C. B + 120일 신고가")
                if not sf:
                    groups.append("D. B + 신고가·거래량")
                    if top:
                        groups.append("E. D + 거래대금 상위50")
            # 모드와 무관한 '신고가 돌파' 단독 기준
            simple = (nh_ok and not sf and 5 <= rise <= 30 and f["pullback"] <= CFG["PULLBACK_MAX"]
                      and f["cap"] >= CFG["MIN_CAP"] * 1e8 and f["ext_low"] <= 150)
            if simple:
                groups.append("F. 120일 신고가+거래량 단독 (+5~30%)")
                if top:
                    groups.append("G. F + 거래대금 상위50")
                    if f["aligned"]:
                        groups.append("H. G + 5·10·20·60·120 정배열")
            if groups:
                rows.append((groups, bars, t, f, base))

    def rets(bars, t):
        e = bars[t]["close"]
        out = {}
        for h in (1, 3, 5, 10):
            out[h] = (bars[t + h]["close"] / e - 1) * 100 - 0.25 if t + h < len(bars) else None
        if t + 1 < len(bars):   # 문자 규칙: 다음날 시가가 매수가보다 높으면 시가 매도, 아니면 다음날 종가
            nb = bars[t + 1]
            out["rule"] = ((nb["open"] if nb["open"] > e else nb["close"]) / e - 1) * 100 - 0.25
        else:
            out["rule"] = None
        return out

    names = sorted({g for r in rows for g in r[0]})
    print(f"\n===== 엄격 검증 과거 시험 ({test_days[0]} ~ {test_days[-1]}, {len(test_days)}거래일, 수급 제외, 비용 0.25%) =====")
    print("다음날규칙 = 다음날 시가가 매수가보다 높으면 시가 매도, 아니면 다음날 종가 매도")
    half = test_days[len(test_days) // 2]
    for g in names:
        sub = [(b, t, f) for gs, b, t, f, _ in rows if g in gs]
        rr = [rets(b, t) for b, t, f in sub]
        cells = []
        for key, lab in (("rule", "다음날규칙"), (1, "1일"), (3, "3일"), (5, "5일"), (10, "10일")):
            xs = sorted(x[key] for x in rr if x[key] is not None)
            if xs:
                cells.append(f"{lab} 평균{sum(xs) / len(xs):+.2f}% 중앙{xs[len(xs) // 2]:+.2f}% 승률{sum(x > 0 for x in xs) / len(xs) * 100:.0f}%")
        days = len({b[t]["d"] for b, t, f in sub})
        print(f"\n[{g}] {len(sub)}건, 신호 있는 날 {days}일 (하루 평균 {len(sub) / len(test_days):.2f}건)")
        print("  " + " | ".join(cells))
        for lab, cond in (("앞 절반", lambda d: d < half), ("뒤 절반", lambda d: d >= half)):
            xs = [rets(b, t)[5] for b, t, f in sub if cond(b[t]["d"])]
            xs = [x for x in xs if x is not None]
            ys = [rets(b, t)["rule"] for b, t, f in sub if cond(b[t]["d"])]
            ys = [y for y in ys if y is not None]
            if xs:
                print(f"  {lab}: 5일 평균{sum(xs) / len(xs):+.2f}% 승률{sum(x > 0 for x in xs) / len(xs) * 100:.0f}%({len(xs)}) "
                      f"/ 다음날규칙 평균{sum(ys) / max(1, len(ys)):+.2f}%")
    for g in ("E. D + 거래대금 상위50", "G. F + 거래대금 상위50"):
        sub = sorted([(b, t, f, m) for gs, b, t, f, m in rows if g in gs], key=lambda x: x[0][x[1]]["d"])
        print(f"\n----- {g} 최근 30건 -----")
        for b, t, f, m in sub[-30:]:
            r = rets(b, t)
            print(f"  {b[t]['d']} {f['name']} {f['rise']:+.1f}% 대금{f['value'] / 1e8:,.0f}억({f['vrank']}위) 거래량{f['vol20']}배 "
                  f"신고가+{f['nh_gap']}% {MODE_NAME.get(m, '-') if m else '-'} → 다음날규칙 "
                  + (f"{r['rule']:+.1f}%" if r["rule"] is not None else "진행중")
                  + (f" 5일 {r[5]:+.1f}%" if r[5] is not None else ""))


def probe(path):
    """차트 예시(이름, 선 가격) 주변 일봉을 표로 출력: 손가락 구간 찾기용."""
    rows = [r for r in csv.DictReader(open(path, encoding="utf-8-sig")) if r.get("name")]
    end = k.previous_session(dt.datetime.now(KST).date())
    prices, latest = k.load_prices(end, False)
    log(f"자료 범위: {min(min(v) for v in prices.values())} ~ {latest}")
    for r in rows:
        name, level = r["name"].strip(), float(r.get("level") or 0)
        cands = [c for c, recs in prices.items() if str(recs[max(recs)].get("ISU_NM", "")).strip() == name]
        if not cands:
            print(f"\n### {name}: 종목 못 찾음"); continue
        c = cands[0]
        bars = rb.bars_of(prices[c], latest)
        closes = [b["close"] for b in bars]
        def ma(n, t): return sum(closes[t - n + 1:t + 1]) / n if t >= n - 1 else None
        first = next((t for t in range(1, len(bars)) if level and closes[t] > level and closes[t - 1] <= level and t > 130), None)
        print(f"\n### {name}({c}) 선 {level:,.0f} 첫 돌파 {bars[first]['d'] if first else '없음'} (자료 {bars[0]['d']}~)")
        if first is None:
            continue
        for t in range(max(121, first - 6), min(len(bars), first + 12)):
            b = bars[t]
            m = {n: ma(n, t) for n in (5, 10, 20, 60, 120)}
            order = "".join(">" if (m[a] and m[b2] and m[a] > m[b2]) else "<" for a, b2 in ((5, 10), (10, 20), (20, 60), (60, 120)))
            hi = {n: max(x["high"] for x in bars[t - n:t]) for n in (60, 120)}
            age120 = t - max(i for i in range(t - 120, t) if bars[i]["high"] == hi[120])
            vals = [x["val"] for x in bars[t - 20:t]]
            vr = b["val"] / (sum(vals) / 20) if sum(vals) else 0
            m60o = ma(60, t - 20)
            print(f"{b['d']} 종가{b['close']:>10,.0f} {(b['close'] / bars[t - 1]['close'] - 1) * 100:+5.1f}% 대금{b['val'] / 1e8:6,.0f}억 {vr:4.1f}배 "
                  f"이평순서5{order} 60일선기울기{(m[60] / m60o - 1) * 100 if m60o else 0:+5.1f}% 20일선위{(b['close'] / m[20] - 1) * 100:+5.1f}% "
                  f"60일고가{(b['close'] / hi[60] - 1) * 100:+5.1f}% 120일고가{(b['close'] / hi[120] - 1) * 100:+5.1f}%(고가{age120}일전) "
                  f"120일폭{(hi[120] / min(x['low'] for x in bars[t - 120:t]) - 1) * 100:4.0f}%" + ("  ◀선 첫 돌파" if t == first else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--close", action="store_true", help="장마감 일봉 기준")
    ap.add_argument("--date", help="기준일 YYYY-MM-DD (장마감 기준)")
    ap.add_argument("--start-at", help="HH:MM (KST)에 현재가 조회 시작")
    ap.add_argument("--late", action="store_true")
    ap.add_argument("--explain", action="store_true", help="상승 종목마다 걸린 조건 출력")
    ap.add_argument("--learn", action="store_true", help="예시 파일로 특징값·기준 제안·최근 신호 수 출력")
    ap.add_argument("--study", action="store_true", help="엄격 검증 과거 시험 (지금 기준 vs 신고가·거래량·거래대금 상위50)")
    ap.add_argument("--probe", help="차트 예시 CSV(name,level) 주변 일봉 표")
    args = ap.parse_args()
    log("설정:", ", ".join(f"{a}={b}" for a, b in CFG.items()))
    if args.probe or os.getenv("FC_PROBE"):
        return probe(args.probe or os.getenv("FC_PROBE"))
    if args.learn:
        return learn()
    if args.study:
        return strict_study()

    now = dt.datetime.now(KST)
    intraday = not (args.close or args.date)
    if args.date:
        today = dt.date.fromisoformat(args.date)
    else:
        today = k.target_session(now)
        if today is None:
            if args.send:
                log("오늘은 휴장일이라 종료합니다.")
                return
            today, intraday = k.previous_session(now.date()), False
    if args.send and not args.force and (k.SENT / f"{TAG}_{today:%Y%m%d}.txt").exists():
        log(f"{today} 문자는 이미 보냈습니다.")
        return
    prices, codes, base_day = nh.prepare(today, intraday, False)
    kis = k.Kis()
    sectors = nh.load_sectors()[0]
    stop = now.replace(hour=15, minute=0, second=0, microsecond=0) if intraday else None
    if not stop or dt.datetime.now(KST) < stop:
        sectors = nh.refresh_sectors(kis, codes, stop)
    if args.start_at:
        rb.wait_until(args.start_at)
    rows, status, day = scan(today, intraday, prices, codes, base_day, kis, sectors, args.explain)
    log(status)
    msg = build_message(rows, day, intraday)
    print("\n===== 문자 내용 =====\n" + msg + "\n====================")
    if not args.send:
        log("미리보기만 했습니다. 실제 발송은 --send")
        return
    if not rows and not CFG["SEND_EMPTY"]:
        return
    late = intraday and dt.datetime.now(KST).strftime("%H:%M") > "15:20"
    if intraday and not late:
        rb.wait_until(CFG["SEND_AT"])
        late = dt.datetime.now(KST).strftime("%H:%M") > "15:20"
    if late and not args.late:
        log("15:20이 지나 발송하지 않습니다.")
        sys.exit(2)
    k.send_sms(msg, day, args.force, TAG, subject="바닥 첫 양봉 TOP5")
    if rows and not late:  # 정시 발송분만 성적표에 넣음
        record_picks(rows, day)


def record_picks(rows, day):
    """보낸 종목 기록 (토요일 주간 성적표용). 같은 날은 덮어씀."""
    PICKS.parent.mkdir(parents=True, exist_ok=True)
    old = []
    if PICKS.is_file():
        with PICKS.open(encoding="utf-8-sig", newline="") as f:
            old = [r for r in csv.DictReader(f) if r["date"] != day.isoformat()]
    fields = ["date", "rank", "code", "name", "kind", "entry", "stop", "target", "hold"]
    with PICKS.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(old)
        for j, x in enumerate(rows, 1):
            w.writerow(dict(date=day.isoformat(), rank=j, code=x["code"], name=x["name"], kind=x["kind"],
                            entry=x["price"], stop=round(x["stop"]), target=round(x["target"]), hold=x["hold"]))
    log(f"추천 기록 저장: {PICKS}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("실행 실패:", e, file=sys.stderr)
        sys.exit(1)
