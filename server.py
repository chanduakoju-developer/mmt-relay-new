"""
Webhook relay: TradingView alert  ->  POST /webhook  ->  EA polls GET /poll

Install:   pip install flask gunicorn
Run:       RELAY_KEY=MySecret123 gunicorn -w 1 -b 0.0.0.0:8000 server:app
           (use ONE worker - the last signal is kept in memory + a small json file)
HTTPS:     put it behind Caddy/nginx/Cloudflare Tunnel, or host on Render/Railway/Fly
           (TradingView webhooks accept only port 80 / 443).

TradingView alert -> Notifications -> Webhook URL:
    https://YOUR-HOST/webhook?key=MySecret123

Accepted alert messages (any of these works):
  JSON  : {"action":"buy","symbol":"{{ticker}}","sl":1234.5,"tp1":1240,"tp2":1245,"tp3":1250}
  Plain : "BUY"   or   "SELL"
  Text  : anything containing buy/sell (or long/short) and optionally  sl=..  tp1=..  tp2=..  tp3=..
"""
import json
import os
import re
import threading
import time

from flask import Flask, Response, request

KEY = os.environ.get("RELAY_KEY", "CHANGE_ME")
STATE_FILE = os.environ.get("STATE_FILE", "last_signal.json")

app = Flask(__name__)
lock = threading.Lock()
last = None  # {"seq": int, "action": str, "symbol": str, "sl": float, ... "ts": int}


def load_state():
    global last
    try:
        with open(STATE_FILE) as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = None


def save_state():
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(last, f)
    except OSError:
        pass


def to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def parse(raw):
    """Return a signal dict or None."""
    data = {}
    try:
        j = json.loads(raw)
        if isinstance(j, dict):
            data = {str(k).lower(): v for k, v in j.items()}
    except ValueError:
        pass

    text = raw.lower()
    action = str(data.get("action") or data.get("side") or data.get("signal") or "").lower().strip()
    if not action:
        if re.search(r"\b(buy|long)\b", text):
            action = "buy"
        elif re.search(r"\b(sell|short)\b", text):
            action = "sell"
    if action in ("long", "buy"):
        action = "buy"
    elif action in ("short", "sell"):
        action = "sell"
    else:
        return None

    def num(name):
        if name in data:
            return to_float(data[name])
        m = re.search(name + r"[\"']?\s*[:=]\s*[\"']?(-?\d+(?:\.\d+)?)", text)
        return to_float(m.group(1)) if m else 0.0

    symbol = str(data.get("symbol") or data.get("ticker") or "").replace("|", "")
    return {
        "action": action,
        "symbol": symbol,
        "sl": num("sl"),
        "tp1": num("tp1"),
        "tp2": num("tp2"),
        "tp3": num("tp3"),
    }


def authorised(raw=""):
    if request.args.get("key") == KEY:
        return True
    try:
        j = json.loads(raw)
        return isinstance(j, dict) and (j.get("secret") == KEY or j.get("key") == KEY)
    except ValueError:
        return False


@app.route("/webhook", methods=["POST"])
def webhook():
    global last
    raw = request.get_data(as_text=True) or ""
    if not authorised(raw):
        return Response("forbidden", status=403)
    sig = parse(raw)
    if sig is None:
        return Response("no buy/sell found", status=400)
    with lock:
        sig["seq"] = int(time.time() * 1000)   # increases even after a restart
        sig["ts"] = int(time.time())
        last = sig
        save_state()
    print("signal:", sig, flush=True)
    return Response("ok", status=200)


@app.route("/poll", methods=["GET"])
def poll():
    if request.args.get("key") != KEY:
        return Response("forbidden", status=403)
    try:
        after = int(request.args.get("after", "0"))
    except ValueError:
        after = 0
    with lock:
        s = last
    if not s or s["seq"] <= after:
        return Response("NONE", mimetype="text/plain")
    line = "|".join(str(x) for x in (
        s["seq"], s["action"], s["symbol"], s["sl"], s["tp1"], s["tp2"], s["tp3"], s["ts"]))
    return Response(line, mimetype="text/plain")


@app.route("/")
def health():
    return "relay running"


load_state()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
