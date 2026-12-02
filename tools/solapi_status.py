"""솔라피 발송 결과 조회 (읽기 전용): 그룹별 메시지 상태와 잔액."""
import datetime as dt, hashlib, hmac, json, os, secrets, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import httpx
from krx_top10 import VultrTunnel

def auth():
    date = dt.datetime.now(dt.timezone.utc).isoformat()
    salt = secrets.token_hex(16)
    sig = hmac.new(os.environ["SOLAPI_API_SECRET"].encode(), (date + salt).encode(), hashlib.sha256).hexdigest()
    return {"Authorization": f"HMAC-SHA256 apiKey={os.environ['SOLAPI_API_KEY']}, date={date}, salt={salt}, signature={sig}"}

def mask(n): return ("*" * max(0, len(str(n)) - 4)) + str(n)[-4:]

with VultrTunnel():
    c = httpx.Client(base_url="https://api.solapi.com", timeout=30, proxy="socks5://127.0.0.1:" + os.getenv("VULTR_SOCKS_PORT", "1080"))
    r = c.get("/cash/v1/balance", headers=auth()); print("잔액:", r.status_code, r.text[:300])
    r = c.get("/messages/v4/list", params={"limit": 40}, headers=auth())
    print("목록 HTTP", r.status_code)
    data = r.json()
    for m in (data.get("messageList") or {}).values():
        print(m.get("dateCreated"), m.get("groupId"), "to", mask(m.get("to")), "from", mask(m.get("from")),
              m.get("type"), "status", m.get("statusCode"), m.get("status"), m.get("reason"), (m.get("text") or "")[:25].replace("\n", " "))
    if not data.get("messageList"): print(json.dumps(data, ensure_ascii=False)[:800])
