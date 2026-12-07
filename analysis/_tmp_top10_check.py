import sys, pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import datetime as dt, krx_top10 as k
d=dt.date(2026,12,4)
(res, err) = k.run_once(d, False, d)
print(err)
rows, latest, status = res
print(status, "market", k.MARKET)
print(k.build_message(rows, latest, False))
for day in (dt.date(2026,12,3), dt.date(2026,11,25)):
    p,_=k.load_prices(day, False); print(day, "시장", k.market_change(p, day))
