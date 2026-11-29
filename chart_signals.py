# 임시: 신호 종목 일봉 차트 (fc-test 전용)
import datetime as dt, os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import krx_top10 as k, rebound_top3 as rb
import newhigh_top5  # LOOKBACK 연장

for f in font_manager.findSystemFonts():
    if "NanumGothic" in f:
        font_manager.fontManager.addfont(f)
        plt.rcParams["font.family"] = "NanumGothic"
        break
plt.rcParams["axes.unicode_minus"] = False

items = [x.split(":") for x in os.environ["CHART_ITEMS"].split(",")]
end = k.previous_session(dt.datetime.now(k.KST).date())
prices, latest = k.load_prices(end, False)
names = {}
for c, r in prices.items():
    rec = r[max(r)]
    names.setdefault(str(rec.get("ISU_NM", "")).strip(), c)
os.makedirs("charts", exist_ok=True)
for name, d in items:
    code = names.get(name)
    if not code:
        print("못 찾음", name); continue
    sig = dt.date.fromisoformat(d)
    bars = rb.bars_of(prices[code], latest)
    closes = [b["close"] for b in bars]
    n0 = max(0, len(bars) - 125)
    idx = list(range(n0, len(bars)))
    si = next(i for i, b in enumerate(bars) if b["d"] == sig)
    res = max(b["high"] for b in bars[si - 60:si])
    fig, (ax, av) = plt.subplots(2, 1, figsize=(11, 6.5), sharex=True, gridspec_kw={"height_ratios": [3, 1]})
    for x, i in enumerate(idx):
        b = bars[i]; up = b["close"] >= b["open"]; col = "#e0262b" if up else "#1f5fd1"
        ax.vlines(x, b["low"], b["high"], color=col, lw=0.8)
        ax.add_patch(plt.Rectangle((x - 0.35, min(b["open"], b["close"])), 0.7, abs(b["close"] - b["open"]) or b["close"] * 0.001, color=col))
        av.bar(x, b["val"] / 1e8, color="#e0262b" if i == si else "#6b6b9a", width=0.7)
    for n, col in ((5, "#d6249f"), (10, "#1f5fd1"), (20, "#e0262b"), (60, "#2e9d4b"), (120, "#888888")):
        ys = [sum(closes[i - n + 1:i + 1]) / n if i >= n - 1 else None for i in idx]
        ax.plot([x for x, y in enumerate(ys) if y], [y for y in ys if y], color=col, lw=1.1, label=f"{n}일")
    xs = si - n0
    ax.axvspan(xs - 0.5, xs + 0.5, color="#f7c6f0", alpha=0.6, zorder=0)
    ax.hlines(res, max(0, xs - 60), xs + 3, color="#ff7f0e", lw=1.2, ls="--", label=f"전 고점(60일) {res:,.0f}")
    sb = bars[si]; rise = (sb["close"] / bars[si - 1]["close"] - 1) * 100
    ax.set_title(f"{name} ({code})  신호 {sig:%m/%d}  {sb['close']:,.0f}원 {rise:+.1f}%", fontsize=13)
    ax.legend(loc="upper left", fontsize=8, ncol=6)
    ax.grid(alpha=0.25); av.grid(alpha=0.25); av.set_ylabel("거래대금(억)")
    ticks = [x for x, i in enumerate(idx) if x % 20 == 0]
    av.set_xticks(ticks); av.set_xticklabels([f"{bars[idx[x]]['d']:%m/%d}" for x in ticks])
    fig.tight_layout(); fig.savefig(f"charts/{sig:%m%d}_{name}.png", dpi=110); plt.close(fig)
    print("저장", name)
import base64, glob
for p in sorted(glob.glob("charts/*.png")):
    b = base64.b64encode(open(p, "rb").read()).decode()
    print(f"B64BEGIN {os.path.basename(p)}")
    for i in range(0, len(b), 4000):
        print("B64 " + b[i:i + 4000])
    print("B64END")
