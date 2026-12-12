"""BTC Fib 38% alert bot (alerts only, never places trades).

Watches BTCUSDT on 30m and 1H, the way Sam trades it:
  1. Swing: the latest impulse leg (A -> B). Long: swing low A to the highest high since.
     Two legs are watched: the most recent swing ("recent") and the biggest unbroken
     swing of the last 24 candles x 2 ("major"); often they are the same.
  2. 38% zone: Fib 38.2% drawn on wicks and on candle bodies; the zone sits between the two.
  3. Heads-up when price comes within HU_PCT of the zone (once per swing and zone).
  4. Setup when a hammer closes at the zone (long: wick into the zone, close above the
     38% level; short: mirror). Buy above hammer high, SL at its low, targets 1:4 and 1:5.
     Tags: liquidity sweep (wick took out the last 6 candles' low) and slow pullback.
  5. Triggered / cancelled (not triggered within 3 candles, or SL hit first = void),
     then 1:4, 1:5 or SL hit.
Run modes:
  python bot.py                 live loop (GitHub Actions), RUN_MINUTES long
  python bot.py backtest X.csv  replay a 30m CSV (ms,open,high,low,close) and print alerts
Secrets: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
"""
import json, os, sys, time, urllib.parse, urllib.request

FIB = 0.382
ZZ_PCT = float(os.getenv("ZZ_PCT", 1.2)) / 100     # swing turn size (zigzag)
MIN_LEG = float(os.getenv("MIN_LEG", 3.0)) / 100   # smallest A->B leg watched
MAJOR_BARS = int(os.getenv("MAJOR_BARS", 47))      # lookback for the "major" swing
HU_PCT = float(os.getenv("HU_PCT", 0.3)) / 100     # heads-up distance from the zone
EXPIRY = 3                                          # candles for entry to trigger
SWEEP_LOOK = 6
BREAK = float(os.getenv("BREAK", 0.1))  # leg dropped once a candle closes past the 48% level
MAX_SETUPS_PER_LEG = 2
RR = (4, 5)
TFS = [x for x in os.getenv("TFS", "30m,1h").split(",") if x]
HU_TFS = os.getenv("HU_TFS", "30m").split(",")   # heads-ups only from these (avoids doubles)
STATE_FILE = os.getenv("STATE_FILE", "state.json")
POLL_SEC = int(os.getenv("POLL_SEC", 60))


# ---------------------------------------------------------------- data
def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "btc-alert-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def src_binance_perp():
    d = get_json("https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=30m&limit=1000")
    return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d]


def src_binance_perp_www():
    d = get_json("https://www.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=30m&limit=1000")
    return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d]


def src_binance():
    d = get_json("https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=30m&limit=1000")
    return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d]


def src_okx():
    d = get_json("https://www.okx.com/api/v5/market/candles?instId=BTC-USDT-SWAP&bar=30m&limit=300")["data"]
    return sorted((int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d)


# Binance BTCUSDT perpetual first (same as Sam's BTCUSDT.P chart), Binance spot as backup.
SOURCES = [("Binance BTCUSDT perpetual", src_binance_perp), ("Binance BTCUSDT perpetual (www)", src_binance_perp_www),
           ("Binance BTCUSDT spot", src_binance),
           ("OKX BTC-USDT perp", src_okx)]
_SKIP = set()   # a source refused by this runner (e.g. HTTP 451) is not retried in this run


def fetch():
    errs = []
    for name, fn in SOURCES:
        if name in _SKIP: continue
        try:
            rows = fn()
            if len(rows) > 200:
                if errs: print("data: skipped", "; ".join(errs))
                return name, rows
            errs.append(f"{name}: only {len(rows)} candles")
        except Exception as e:
            errs.append(f"{name}: {e}")
            if getattr(e, "code", None) in (403, 451): _SKIP.add(name)
    if errs: print("data:", "; ".join(errs))
    raise RuntimeError("; ".join(errs))


def to_1h(rows):
    out = []
    for i in range(len(rows) - 1):
        t = rows[i][0]
        if t % 3600000 == 0 and rows[i + 1][0] == t + 1800000:
            a, b = rows[i], rows[i + 1]
            out.append((t, a[1], max(a[2], b[2]), min(a[3], b[3]), b[4]))
    if rows and rows[-1][0] % 3600000 == 0:       # forming hour with one half done
        a = rows[-1]; out.append((a[0], a[1], a[2], a[3], a[4]))
    return out


# ---------------------------------------------------------------- engine
def ist(ms):
    return time.strftime("%d %b %I:%M %p", time.gmtime(ms / 1000 + 5.5 * 3600))


def f(x):
    return f"{x:,.0f}"


class Engine:
    """Replays candles one by one; emits (bar_ts, key, kind, text) events."""

    def __init__(self, tf):
        self.tf = tf
        self.bar_ms = 1800000 if tf == "30m" else 3600000
        self.R = []
        self.piv = []          # confirmed zigzag pivots: (idx, 'H'|'L')
        self.mode, self.ext = None, None
        self.setups = []       # pending/active setups
        self.legcount = {}     # leg id -> setups made
        self.hu = {}           # leg id -> zone level of last heads-up
        self.events = []

    # zigzag on closed bars
    def _zz(self, i):
        t, o, h, l, c = self.R[i]
        if self.mode is None:
            self.mode, self.ext = "up", i; return
        if self.mode == "up":
            if h >= self.R[self.ext][2]: self.ext = i
            elif l <= self.R[self.ext][2] * (1 - ZZ_PCT):
                self.piv.append((self.ext, "H")); self.mode, self.ext = "down", i
        else:
            if l <= self.R[self.ext][3]: self.ext = i
            elif h >= self.R[self.ext][3] * (1 + ZZ_PCT):
                self.piv.append((self.ext, "L")); self.mode, self.ext = "up", i

    def legs(self, i):
        """Active legs at closed bar i. Returns list of dicts."""
        R, out = self.R, []
        for side in ("LONG", "SHORT"):
            typ = "L" if side == "LONG" else "H"
            cands = []
            for j, tp in reversed(self.piv):
                if tp != typ or i - j > 200: continue
                seg = R[j:i + 1]
                if side == "LONG":
                    if min(r[3] for r in seg) < R[j][3]: continue      # A broken
                    b = max(range(j + 1, i + 1), key=lambda k: R[k][2]) if i > j else None
                    if b is None: continue
                    size = (R[b][2] - R[j][3]) / R[j][3]
                else:
                    if max(r[2] for r in seg) > R[j][2]: continue
                    b = min(range(j + 1, i + 1), key=lambda k: R[k][3]) if i > j else None
                    if b is None: continue
                    size = (R[j][2] - R[b][3]) / R[j][2]
                # invalid once a candle closes clearly through the 38% level (BREAK_PCT past it)
                deep = (R[b][2] - (FIB + BREAK) * (R[b][2] - R[j][3])) if side == "LONG" else (R[b][3] + (FIB + BREAK) * (R[j][2] - R[b][3]))
                gone = any((r[4] < deep) if side == "LONG" else (r[4] > deep) for r in R[b + 1:i + 1])
                if size >= MIN_LEG and b - j >= 3 and not gone:
                    cands.append((j, b, size))
            if not cands: continue
            picks = {cands[0][0]: ("recent", cands[0])}          # most recent swing
            inwin = [c for c in cands if i - c[0] <= MAJOR_BARS]
            if inwin:
                big = max(inwin, key=lambda c: c[2])
                if big[0] not in picks: picks[big[0]] = ("major", big)
            for j, (name, (a, b, size)) in picks.items():
                out.append(self._leg(side, a, b, name, i))
        # drop a leg whose zone duplicates another's
        uniq = []
        for L in out:
            if L and not any(u["side"] == L["side"] and abs(u["lvl"] - L["lvl"]) / L["lvl"] < 0.0015 for u in uniq):
                uniq.append(L)
        return uniq

    def _leg(self, side, a, b, name, i):
        R = self.R
        if side == "LONG":
            A, B = R[a][3], R[b][2]
            Ab, Bb = min(R[a][1], R[a][4]), max(R[b][1], R[b][4])
            lw, lb = B - FIB * (B - A), Bb - FIB * (Bb - Ab)
            deep = B - 0.618 * (B - A)
        else:
            A, B = R[a][2], R[b][3]
            Ab, Bb = max(R[a][1], R[a][4]), min(R[b][1], R[b][4])
            lw, lb = B + FIB * (A - B), Bb + FIB * (Ab - Bb)
            deep = B + 0.618 * (A - B)
        return dict(side=side, a=a, b=b, A=A, B=B, lvl=lw, zlo=min(lw, lb), zhi=max(lw, lb),
                    deep=deep, name=name, id=f"{self.tf}:{side}:{R[a][0]}")

    def _emit(self, ts, key, kind, text):
        self.events.append((ts, key, kind, text))

    def step(self, bar, closed=True):
        """Feed one candle. closed=False: forming candle, touch events only."""
        if closed:
            self.R.append(bar); i = len(self.R) - 1
            self._zz(i)
            prev_legs = self.legs(i - 1) if i >= 1 else []
        else:
            i = len(self.R)          # index the bar would get
            prev_legs = self.legs(i - 1) if i >= 1 else []
        t, o, h, l, c = bar
        tag = "30m" if self.tf == "30m" else "1H"

        # 1) heads-up: price nears a zone of legs that existed before this bar
        for L in (prev_legs if self.tf in HU_TFS else []):
            if L["side"] == "LONG":
                near = l <= L["zhi"] * (1 + HU_PCT) and l > L["deep"]
            else:
                near = h >= L["zlo"] * (1 - HU_PCT) and h < L["deep"]
            last = self.hu.get(L["id"])
            if near and (last is None or abs(L["lvl"] - last) / last > 0.005):
                self.hu[L["id"]] = L["lvl"]
                key = f"HU:{L['id']}:{round(L['lvl'])}"
                self._emit(t, key, "HEADSUP",
                           f"👀 BTC {tag} heads-up: price is near your 38% zone ({L['side'].lower()} side)\n"
                           f"Zone {f(L['zlo'])} - {f(L['zhi'])}\n"
                           f"Swing {f(L['A'])} → {f(L['B'])} ({ist(self.R[L['a']][0])} → {ist(self.R[L['b']][0])})\n"
                           f"Watch for a hammer {'closing above' if L['side']=='LONG' else 'closing below'} the zone.")

        # 2) pending setups: trigger / void / cancel, then results
        for s in self.setups:
            if s["done"]: continue
            if s["state"] == "pending":
                if s["side"] == "LONG":
                    hit_e, hit_sl = h >= s["entry"], l <= s["sl"]
                else:
                    hit_e, hit_sl = l <= s["entry"], h >= s["sl"]
                if hit_sl and not hit_e:
                    s["state"] = "void"; s["done"] = closed
                    self._emit(t, f"VOID:{s['id']}", "VOID",
                               f"⚪ {s['label']} void: SL {f(s['sl'])} was hit before entry. No trade.")
                    s["done"] = True; continue
                if hit_e:
                    s["state"] = "active"
                    self._emit(t, f"TRIG:{s['id']}", "TRIGGER",
                               f"✅ {s['label']} TRIGGERED at {f(s['entry'])}\nSL {f(s['sl'])} · 1:4 {f(s['tp'][0])} · 1:5 {f(s['tp'][1])}")
                elif closed:
                    s["age"] += 1
                    if s["age"] >= EXPIRY:
                        s["state"] = "cancelled"; s["done"] = True
                        self._emit(t, f"CXL:{s['id']}", "CANCEL",
                                   f"❌ {s['label']} cancelled: entry {f(s['entry'])} not hit within 3 candles.")
                    continue
                else:
                    continue
            if s["state"] == "active":
                if s["side"] == "LONG":
                    sl_hit, tp_hit = l <= s["sl"], [h >= x for x in s["tp"]]
                else:
                    sl_hit, tp_hit = h >= s["sl"], [l <= x for x in s["tp"]]
                if sl_hit and not s["tp4"]:
                    s["state"] = "sl"; s["done"] = True
                    self._emit(t, f"SL:{s['id']}", "SL", f"🛑 {s['label']} stopped out at {f(s['sl'])} (-1R).")
                    continue
                if tp_hit[0] and not s["tp4"]:
                    s["tp4"] = True
                    self._emit(t, f"TP4:{s['id']}", "TP4", f"🎯 {s['label']} hit 1:4 target {f(s['tp'][0])} (+4R).")
                if tp_hit[1]:
                    s["state"] = "tp5"; s["done"] = True
                    self._emit(t, f"TP5:{s['id']}", "TP5", f"🏆 {s['label']} hit 1:5 target {f(s['tp'][1])} (+5R).")
                elif s["tp4"] and sl_hit:
                    s["state"] = "tp4"; s["done"] = True   # back to SL after 1:4: count as 1:4 booked
        if not closed:
            return

        # 3) new setup on the closed candle
        rng = h - l
        if rng <= 0: return
        body = abs(c - o)
        lw_, uw_ = min(o, c) - l, h - max(o, c)
        for L in prev_legs:
            if self.legcount.get(L["id"], 0) >= MAX_SETUPS_PER_LEG: continue
            if any(not s["done"] and s["leg"] == L["id"] for s in self.setups): continue
            if any(s["t"] == t and s["side"] == L["side"] for s in self.setups): continue
            if L["side"] == "LONG":
                shape = lw_ >= 1.5 * body and lw_ >= 0.45 * rng and uw_ <= 0.35 * rng
                at_zone = l <= L["zhi"] * 1.0005 and c >= L["zlo"] and l > L["deep"]
                sweep = l < min(r[3] for r in self.R[max(0, i - SWEEP_LOOK):i])
                entry, sl = h, l
                tp = [entry + r * (entry - sl) for r in RR]
            else:
                shape = uw_ >= 1.5 * body and uw_ >= 0.45 * rng and lw_ <= 0.35 * rng
                at_zone = h >= L["zlo"] * 0.9995 and c <= L["zhi"] and h < L["deep"]
                sweep = h > max(r[2] for r in self.R[max(0, i - SWEEP_LOOK):i])
                entry, sl = l, h
                tp = [entry - r * (sl - entry) for r in RR]
            if not (shape and at_zone): continue
            imp_bars, pb_bars = L["b"] - L["a"], i - L["b"]
            imp_move, pb_move = abs(L["B"] - L["A"]), abs(L["B"] - (l if L["side"] == "LONG" else h))
            slow = pb_bars > 0 and (pb_move / pb_bars) <= (imp_move / max(imp_bars, 1))
            self.legcount[L["id"]] = self.legcount.get(L["id"], 0) + 1
            sid = f"{L['id']}:{t}"
            code = ("L" if L["side"] == "LONG" else "S") + time.strftime("%d%H%M", time.gmtime(t / 1000 + 19800)) + ("" if self.tf == "30m" else "h")
            label = f"{'🟢' if L['side']=='LONG' else '🔴'} {tag} {L['side']} #{code}"
            s = dict(id=sid, leg=L["id"], side=L["side"], entry=entry, sl=sl, tp=tp, age=0,
                     state="pending", done=False, tp4=False, label=label, t=t,
                     A=L["A"], B=L["B"], zlo=L["zlo"], zhi=L["zhi"], code=code)
            self.setups.append(s)
            word = "Buy above" if L["side"] == "LONG" else "Sell below"
            self._emit(t, f"SET:{sid}", "SETUP",
                       f"{label} setup at your 38% zone\n"
                       f"Hammer candle {ist(t)} IST\n\n"
                       f"{word}: {f(entry)}\nSL: {f(sl)}\n"
                       f"Target 1:4: {f(tp[0])}\nTarget 1:5: {f(tp[1])}\n"
                       f"Valid for the next 3 candles.\n\n"
                       f"Swing {f(L['A'])} → {f(L['B'])} ({L['name']}), zone {f(L['zlo'])} - {f(L['zhi'])}\n"
                       f"Sweep of recent {'low' if L['side']=='LONG' else 'high'}: {'yes' if sweep else 'no'} · "
                       f"Slow pullback: {'yes' if slow else 'no'}\n"
                       f"Alert only. Reply 'took {code}' or 'skipped {code}' so I can learn.")
        self.setups = [s for s in self.setups if not s["done"] or s["t"] > t - 50 * self.bar_ms]


def run_engine(tf, rows30, forming=True):
    rows = rows30 if tf == "30m" else to_1h(rows30)
    bar_ms = 1800000 if tf == "30m" else 3600000
    now = time.time() * 1000
    closed = [r for r in rows if r[0] + bar_ms <= now]
    open_ = [r for r in rows if r[0] + bar_ms > now]
    e = Engine(tf)
    for r in closed: e.step(r, True)
    if forming and open_: e.step(open_[-1], False)
    return e


# ---------------------------------------------------------------- telegram + state
def send(text):
    token = os.environ["TELEGRAM_BOT_TOKEN"]; chat = os.environ["TELEGRAM_CHAT_ID"]
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20).read()


def load_state():
    try:
        with open(STATE_FILE) as fh: return json.load(fh)
    except Exception:
        return {"since": None, "sent": []}


def save_state(st):
    st["sent"] = st["sent"][-800:]
    with open(STATE_FILE, "w") as fh: json.dump(st, fh)


STATE_WORDS = {"pending": "waiting for entry", "active": "triggered, running", "cancelled": "cancelled (no entry in 3 candles)",
               "void": "void (SL hit before entry)", "sl": "SL hit (-1R)", "tp4": "1:4 hit (+4R)", "tp5": "1:5 hit (+5R)"}


def recap_text(rows30, source, hours=24):
    """Setups of the last `hours`, recalculated on the current data source."""
    cutoff = time.time() * 1000 - hours * 3600000
    items = []
    for tf in TFS:
        e = run_engine(tf, rows30, forming=False)
        for s in e.setups:
            if s["t"] < cutoff: continue
            st = STATE_WORDS.get(s["state"], s["state"])
            if s["state"] == "active" and s["tp4"]: st = "1:4 hit, running for 1:5"
            items.append((s["t"], f"{s['label']} (hammer {ist(s['t'])} IST)\n"
                                  f"Swing {f(s['A'])} → {f(s['B'])}, 38% zone {f(s['zlo'])} - {f(s['zhi'])}\n"
                                  f"{'Buy above' if s['side']=='LONG' else 'Sell below'} {f(s['entry'])} · SL {f(s['sl'])}\n"
                                  f"1:4 {f(s['tp'][0])} · 1:5 {f(s['tp'][1])}\nNow: {st}"))
    head = f"📋 Updated prices ({source}): setups of the last {hours} hours\n\n"
    if not items:
        return head + "No setups in the last 24 hours."
    return head + "\n\n".join(t for _, t in sorted(items)) + "\n\nReply 'took CODE' or 'skipped CODE' for each."


def watching_text(rows30, source):
    lines = []
    for tf in TFS:
        e = run_engine(tf, rows30, forming=False)
        for L in e.legs(len(e.R) - 1):
            lines.append(f"{'30m' if tf=='30m' else '1H'} {L['side'].lower()}: swing {f(L['A'])} → {f(L['B'])}, 38% zone {f(L['zlo'])} - {f(L['zhi'])}")
    price = rows30[-1][4]
    return (f"BTC 38% bot is working ✅\nData: {source}, price {f(price)}\n\n"
            + ("Watching now:\n" + "\n".join(lines) if lines else "No 38% swing to watch right now."))


def live():
    st = load_state()
    end = time.time() + 60 * float(os.getenv("RUN_MINUTES", 0))
    first = True
    while True:
        try:
            source, rows = fetch()
            if os.getenv("TEST_RUN") == "true":
                send(watching_text(rows, source)); send(recap_text(rows, source)); return
            now = time.time() * 1000
            since = max(st["since"] or 0, now - 90 * 60000)   # never send stale alerts
            sent = set(st["sent"])
            for tf in TFS:
                e = run_engine(tf, rows)
                for ts, key, kind, text in e.events:
                    bar_ms = e.bar_ms
                    if key in sent or ts + bar_ms < since: continue
                    send(text); print(ist(ts), kind, key); sent.add(key); st["sent"].append(key)
            if first:
                print(watching_text(rows, source)); first = False
            st["since"] = now - 35 * 60000
            save_state(st)
        except Exception as ex:
            print("error:", ex)
            if os.getenv("TEST_RUN") == "true":
                raise
        if time.time() + POLL_SEC > end: break
        time.sleep(POLL_SEC)


def backtest(path):
    rows = []
    for line in open(path):
        p = line.strip().split(",")
        if len(p) == 5: rows.append((int(p[0]), *map(float, p[1:])))
    for tf in TFS:
        e = run_engine(tf, rows, forming=False)
        for ts, key, kind, text in e.events:
            if os.getenv("BT_VERBOSE") or kind != "HEADSUP":
                print(tf, ist(ts), kind, "|", text.splitlines()[0] if not os.getenv("BT_FULL") else text)
            else:
                print(tf, ist(ts), kind, "|", text.splitlines()[1])


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "backtest":
        backtest(sys.argv[2])
    else:
        live()
