"""BTC Fib 38% + liquidity sweep alert bot (alerts only, places no trades).

Runs every 30 minutes (GitHub Actions). Looks at the 30m candle that just closed on
BTCUSDT perpetual and sends a Telegram message when the setup forms:
  long : up leg (swing low -> swing high), candle wicks into the Fib 38.2% zone,
         sweeps the last N candles' low, closes back above it as a hammer
         -> buy above the candle high, SL = candle low, target 1:4 / 1:5
  short: mirror image.
Secrets needed: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
"""
import json, os, sys, time, urllib.parse, urllib.request

PIV_LEN = int(os.getenv("PIV_LEN", 10))        # swing strength, bars each side
FIB = float(os.getenv("FIB", 0.382))
TOL = float(os.getenv("TOL", 0.05))            # zone tolerance, fraction of swing
SWEEP_LOOK = int(os.getenv("SWEEP_LOOK", 5))   # liquidity lookback bars
WICK_MULT = float(os.getenv("WICK_MULT", 2.0)) # wick >= x body
RR = [4, 5]
BAR_MS = 30 * 60 * 1000


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "btc-alert-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def candles_binance():
    d = get_json("https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=30m&limit=300")
    now = time.time() * 1000
    return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d if int(k[6]) < now]


def candles_okx():
    d = get_json("https://www.okx.com/api/v5/market/candles?instId=BTC-USDT-SWAP&bar=30m&limit=300")["data"]
    rows = [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d if k[8] == "1"]
    return sorted(rows)


def candles_kraken():
    now = int(time.time())
    d = get_json(f"https://futures.kraken.com/api/charts/v1/trade/PF_XBTUSD/30m?from={now - 300 * 1800}&to={now}")
    nowms = now * 1000
    return [(int(c["time"]), float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]))
            for c in d["candles"] if int(c["time"]) + BAR_MS <= nowms]


SOURCES = [("Binance BTCUSDT perp", candles_binance), ("OKX BTC-USDT perp", candles_okx), ("Kraken BTC perp", candles_kraken)]


def fetch():
    errors = []
    for name, fn in SOURCES:
        try:
            rows = fn()
            if len(rows) > 3 * PIV_LEN:
                return name, rows
            errors.append(f"{name}: too few candles")
        except Exception as e:  # try the next exchange
            errors.append(f"{name}: {e}")
    raise RuntimeError("; ".join(errors))


def last_pivots(h, l, upto):
    """Latest confirmed swing high/low using only candles up to index `upto`."""
    P = PIV_LEN
    ph = pl = None
    for j in range(P, upto - P + 1):
        if h[j] > max(h[j - P:j]) and h[j] >= max(h[j + 1:j + P + 1]):
            ph = j
        if l[j] < min(l[j - P:j]) and l[j] <= min(l[j + 1:j + P + 1]):
            pl = j
    return ph, pl


def check(rows, i):
    o = [r[1] for r in rows]; h = [r[2] for r in rows]; l = [r[3] for r in rows]; c = [r[4] for r in rows]
    jh, jl = last_pivots(h, l, i)
    if jh is None or jl is None:
        return None
    H, L = h[jh], l[jl]
    rng = H - L
    tol = TOL * rng
    body = max(abs(c[i] - o[i]), 1e-9)
    rngbar = h[i] - l[i]
    lower_wick = min(o[i], c[i]) - l[i]
    upper_wick = h[i] - max(o[i], c[i])
    prev_low = min(l[i - SWEEP_LOOK:i]); prev_high = max(h[i - SWEEP_LOOK:i])

    if jh > jl:  # up leg -> look for long
        lvl = H - FIB * rng
        ok = (abs(l[i] - lvl) <= tol and l[i] > L and l[i] < prev_low and c[i] > prev_low
              and lower_wick >= WICK_MULT * body and c[i] >= l[i] + 0.6 * rngbar)
        if ok:
            entry, sl = h[i], l[i]
            return "LONG", lvl, entry, sl, [entry + r * (entry - sl) for r in RR], L, H
    else:        # down leg -> look for short
        lvl = L + FIB * rng
        ok = (abs(h[i] - lvl) <= tol and h[i] < H and h[i] > prev_high and c[i] < prev_high
              and upper_wick >= WICK_MULT * body and c[i] <= h[i] - 0.6 * rngbar)
        if ok:
            entry, sl = l[i], h[i]
            return "SHORT", lvl, entry, sl, [entry - r * (sl - entry) for r in RR], L, H
    return None


def send(text):
    token = os.environ["TELEGRAM_BOT_TOKEN"]; chat = os.environ["TELEGRAM_CHAT_ID"]
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20).read()


def ist(ms):
    return time.strftime("%d %b %I:%M %p IST", time.gmtime(ms / 1000 + 5.5 * 3600))


def main():
    source, rows = fetch()
    if os.getenv("TEST_RUN") == "true":
        t, *_ , close = rows[-1]
        send(f"BTC 38% bot is working ✅\nData: {source}\nLast closed 30m candle {ist(t)}, close {close:,.1f}")
        return
    now = time.time() * 1000
    i = len(rows) - 1
    if now - (rows[i][0] + BAR_MS) > BAR_MS:   # candle closed too long ago, already checked last run
        print("no new closed candle"); return
    sig = check(rows, i)
    if not sig:
        print(f"{ist(rows[i][0])}: no setup ({source})"); return
    side, lvl, entry, sl, tps, L, H = sig
    word = "Buy above" if side == "LONG" else "Sell below"
    emoji = "🟢" if side == "LONG" else "🔴"
    msg = (f"{emoji} BTC 30m {side} setup (Fib 38% + sweep)\n"
           f"Candle: {ist(rows[i][0])}\n\n"
           f"{word}: {entry:,.1f}\nSL: {sl:,.1f}\n"
           f"Target 1:4: {tps[0]:,.1f}\nTarget 1:5: {tps[1]:,.1f}\n\n"
           f"Swing {L:,.1f} → {H:,.1f}, 38% level {lvl:,.1f}\nData: {source}\n"
           f"Alert only. Check the chart before you trade.")
    send(msg); print(msg)


if __name__ == "__main__":
    main()
