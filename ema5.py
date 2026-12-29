"""5 EMA study on Bitcoin. Alerts only, never places trades.

Separate from the BTC 38% bot and the LSFVG study. Rules from the video
("5 EMA The only Trading Strategy You Need", POWER OF STOCKS, English subtitles).
FROM THE VIDEO
  1. One indicator: 5 EMA on the close. SELL on the 5-minute chart, BUY on the 15-minute chart.
  2. Alert candle (sell): a candle that closes completely above the 5 EMA. No part of it, body or
     wick, touches the line. (Buy: completely below it.)
  3. Entry (sell): price breaks the LOW of the alert candle, from the next candle onwards. If the
     next candle does not break it and is itself completely above the EMA, it becomes the new
     alert candle. (Buy: break of the HIGH.)
  4. Stop loss: the other end of the alert candle (its high for a sell, its low for a buy).
  5. Target: 1:3 (he speaks of 1:3, 1:4, 1:5; "I give 10 rupees, I take 30").
  6. At most 3-4 trades a day. No opposite trade while one is running.
  7. Range shift: once the previous swing low breaks, look for 5-minute sells on the pullback.
     Once the previous swing high breaks, look for 15-minute buys on the pullback. These are the
     trades he takes in full size; the others he takes small.
  8. Daily-chart gaps as support/resistance: not used here, Bitcoin perpetual trades nonstop.
WHAT IS SENT (SCOPE)
  "top"   (since 30 Dec) only a 5-minute sell at a top: the highest price of the last TOP_HOURS hours was
          made by the alert candles themselves, or at most TOP_NEAR candles before the first of them.
          No buys, no sells in the middle of a range.
  "shift" the range-shift trades of rule 7.    "all"  every 5 EMA trade.
  One setup message per top: when the alert candle moves up, that message is updated in place, silently.
FILLED IN (named settings below, changeable in ema5.yml without touching the code)
  TOP_HOURS, TOP_NEAR, HOLD, SHIFT_TF, SHIFT_SWING, SCOPE, DAY_START, MIN_SL_PCT, and that a touch of the level is the entry.
Run modes:
  python ema5.py              live loop (GitHub Actions), RUN_MINUTES long
  python ema5.py backtest     replay the last BT_DAYS days, printed to the log only
Secrets: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (the owner's own chat only; no friends' group copy).
"""
import html, json, os, re, sys, time, uuid, urllib.error, urllib.request

E = os.getenv
SYMBOL = E("SYMBOL", "BTCUSDT")
CFG = dict(
    EMA_LEN=int(E("EMA_LEN", 5)),
    SELL_TF=int(E("SELL_TF", 5)),            # minutes, chart for sells
    BUY_TF=int(E("BUY_TF", 15)),             # minutes, chart for buys
    RR=float(E("RR", 3)),                    # target = RR x risk
    MAX_TRADES=int(E("MAX_TRADES", 4)),      # trades per day, 0 = no limit
    DAY_START=int(E("DAY_START", 9)),        # hour (IST) at which that count starts again
    MIN_SL_PCT=float(E("MIN_SL_PCT", 0)),    # skip alert candles smaller than this % of price, 0 = take all
    HOLD=int(E("HOLD", 0)),                  # candles an alert candle stays valid, 0 = until broken or replaced
    SHIFT_TF=int(E("SHIFT_TF", 15)),         # chart used to see the range shift
    SHIFT_SWING=int(E("SHIFT_SWING", 5)),    # swing high/low = extreme of this many candles on each side
    SCOPE=E("SCOPE", "top"),                 # "top" = only sells at a top, "shift" = range-shift trades, "all" = every trade
    TOP_HOURS=float(E("TOP_HOURS", 24)),     # a top = the highest price of this many hours
    TOP_NEAR=int(E("TOP_NEAR", 3)),          # it may be this many candles older than the first alert candle
)
FEE_PCT = float(E("FEE_PCT", 0.05))          # Binance USD-M taker fee per side, % (backtest "after fees" only)
POLL_SEC = int(E("POLL_SEC", 20))
STALE_MIN = int(E("STALE_MIN", 10))          # never send a setup/entry older than this
STATE_FILE = E("STATE_FILE", "ema5_state.json")
KEEP = 160                                   # closed candles kept per chart (more where TOP_HOURS needs it)
MIN = 60000


# ---------------------------------------------------------------- data (Binance BTCUSDT perpetual, 1m)
def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ema5-alert-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def klines(start=None, limit=1500):
    errs = []
    for host in ("www.binance.com", "fapi.binance.com"):
        try:
            d = get_json(f"https://{host}/fapi/v1/klines?symbol={SYMBOL}&interval=1m&limit={limit}"
                         + (f"&startTime={start}" if start is not None else ""))
            return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d]
        except Exception as ex:
            errs.append(f"{host}: {ex}")
    raise RuntimeError("; ".join(errs))


def history(start):
    """All 1m candles from start (ms) to now, the last one still forming."""
    out = []
    while True:
        rows = klines(start, 1500)
        rows = [r for r in rows if not out or r[0] > out[-1][0]]
        out += rows
        if not rows or out[-1][0] + MIN > time.time() * 1000: return out
        start = out[-1][0] + MIN
        time.sleep(0.3)


# ---------------------------------------------------------------- engine
class Engine:
    """Fed with 1-minute candles (the newest may still be forming and be fed again and again).
    Builds the 5m/15m candles itself. Collects events: (ts, kind, trade_or_alert)."""

    def __init__(self, cfg=None, strict=False):
        self.cfg = dict(CFG); self.cfg.update(cfg or {})
        self.strict = strict                 # backtest: count an unclear entry minute as a loss
        c = self.cfg
        self.tfs = sorted({c["SELL_TF"], c["BUY_TF"], c["SHIFT_TF"]})
        self.keep = {str(tf): max(KEEP, int(c["TOP_HOURS"] * 60 / tf) + 5) for tf in self.tfs}
        self.last = None                     # newest minute seen: [t, high, low]
        self.cur = {str(tf): None for tf in self.tfs}      # candle being built
        self.bars = {str(tf): [] for tf in self.tfs}       # closed candles [t,o,h,l,c,ema]
        self.alert = {"SHORT": None, "LONG": None}
        self.trade = None
        self.bias = None                     # last range shift: SHORT (swing low broke) / LONG
        self.bias_t = None
        self.swing = {"hi": None, "lo": None}
        self.day, self.day_n = None, 0
        self.trades, self.events = [], []
        self.n_alerts = 0

    # ---- persistence
    def dump(self):
        d = {k: getattr(self, k) for k in ("last", "cur", "bars", "alert", "trade", "bias", "bias_t", "swing",
                                           "day", "day_n", "n_alerts")}
        d["trades"] = self.trades[-50:]
        return d

    def load(self, d):
        for k, v in d.items(): setattr(self, k, v)
        if self.trade:                       # keep the open trade and the list entry the same object
            for x in self.trades:
                if x["t"] == self.trade["t"] and x["side"] == self.trade["side"]: self.trade = x

    # ---- feeding
    def feed(self, row):
        t, o, h, l, c = row
        if self.last and t < self.last[0]: return
        new_min = not self.last or t > self.last[0]
        if new_min:
            for tf in self.tfs:
                b = self.cur[str(tf)]
                if b and t // (tf * MIN) != b[0] // (tf * MIN): self._closed(tf)
            hi, lo = h, l
            self.last = [t, h, l]
            d = int((t + 19800000 - self.cfg["DAY_START"] * 3600000) // 86400000)
            if d != self.day: self.day, self.day_n = d, 0
        else:
            hi = h if h > self.last[1] else None         # only what is new since the last look
            lo = l if l < self.last[2] else None
            self.last = [t, max(h, self.last[1]), min(l, self.last[2])]
        for tf in self.tfs:
            k = str(tf); b = self.cur[k]
            if b is None: self.cur[k] = [t // (tf * MIN) * tf * MIN, o, h, l, c]
            else: b[2], b[3], b[4] = max(b[2], h), min(b[3], l), c
        self._price(t, o, hi, lo, c, new_min)
        for side, al in self.alert.items():
            if al and not al["announced"] and self._ready(side):
                al["announced"] = True
                self.events.append((t, "SETUP", dict(al)))

    def _closed(self, tf):
        k = str(tf); b = self.cur[k]; self.cur[k] = None
        bars, n = self.bars[k], self.cfg["EMA_LEN"]
        a = 2 / (n + 1)
        ema = b[4] if not bars else bars[-1][5] + a * (b[4] - bars[-1][5])
        bars.append(b + [ema])
        if len(bars) > self.keep[k]: del bars[0]
        if tf == self.cfg["SHIFT_TF"]: self._structure(bars)
        if tf == self.cfg["SELL_TF"]: self._alert("SHORT", tf, bars)
        if tf == self.cfg["BUY_TF"]: self._alert("LONG", tf, bars)

    def _structure(self, bars):
        n = self.cfg["SHIFT_SWING"]
        b = bars[-1]
        if self.swing["lo"] is not None and b[4] < self.swing["lo"]:
            self.bias, self.bias_t, self.swing["lo"] = "SHORT", b[0], None
        if self.swing["hi"] is not None and b[4] > self.swing["hi"]:
            self.bias, self.bias_t, self.swing["hi"] = "LONG", b[0], None
        if len(bars) >= 2 * n + 1:
            m, near = bars[-1 - n], bars[-1 - 2 * n:-1 - n] + bars[-n:]
            if m[2] > max(x[2] for x in near) and b[4] < m[2]: self.swing["hi"] = m[2]
            if m[3] < min(x[3] for x in near) and b[4] > m[3]: self.swing["lo"] = m[3]

    def _alert(self, side, tf, bars):
        if len(bars) < 3 * self.cfg["EMA_LEN"]: return
        t, o, h, l, c, ema = bars[-1]
        if (l > ema) if side == "SHORT" else (h < ema):
            entry, sl = (l, h) if side == "SHORT" else (h, l)
            risk = abs(entry - sl)
            if risk <= entry * self.cfg["MIN_SL_PCT"] / 100:
                self.alert[side] = None; return
            old = self.alert[side]
            tp = entry - self.cfg["RR"] * risk if side == "SHORT" else entry + self.cfg["RR"] * risk
            run = old["run"] if old else t
            self.alert[side] = dict(side=side, tf=tf, t=t, close_t=t + tf * MIN, entry=entry, sl=sl, tp=tp, risk=risk,
                                    run=run, announced=False, top=side == "SHORT" and self._at_top(run, t, tf, bars))
            self.n_alerts += 1
        elif self.alert[side] and self.cfg["HOLD"] and t - self.alert[side]["t"] >= self.cfg["HOLD"] * tf * MIN:
            self.alert[side] = None

    def _at_top(self, run, t, tf, bars):
        """Was the highest price of the last TOP_HOURS made by these alert candles (or just before them)?"""
        since = t - self.cfg["TOP_HOURS"] * 3600000
        if bars[0][0] > since: return False                # not enough candles yet to say
        R = [b for b in bars if b[0] > since]
        return max(R, key=lambda b: (b[2], b[0]))[0] >= run - self.cfg["TOP_NEAR"] * tf * MIN

    def _ready(self, side):
        """May this side's alert candle be traded right now?"""
        c = self.cfg
        if self.trade: return False                       # one trade at a time, no opposite trade
        if c["MAX_TRADES"] and self.day_n >= c["MAX_TRADES"]: return False
        if c["SCOPE"] == "top": return side == "SHORT" and bool(self.alert[side]) and self.alert[side].get("top", False)
        return c["SCOPE"] == "all" or self.bias == side

    def _price(self, t, o, hi, lo, c, new_min):
        if self.trade:
            self._manage(self.trade, t, hi, lo)
            closed_now = self.trade is None
        else:
            closed_now = False
        for side in (("LONG", "SHORT") if self.bias == "LONG" else ("SHORT", "LONG")):
            al = self.alert[side]
            if not al: continue
            sh = side == "SHORT"
            if not ((lo is not None and lo < al["entry"]) if sh else (hi is not None and hi > al["entry"])): continue
            ready = self._ready(side)
            self.alert[side] = None                       # broken: used up either way
            if closed_now or not ready: continue
            fill = al["entry"]
            if new_min: fill = min(fill, o) if sh else max(fill, o)
            tr = dict(al, fill=fill, fill_t=t, shift=self.bias == side, state="active", end_t=None, r=None,
                      mfe=0.0, unclear=False, told=False)
            tr["risk"] = abs(fill - tr["sl"])
            tr["tp"] = fill - self.cfg["RR"] * tr["risk"] if sh else fill + self.cfg["RR"] * tr["risk"]
            self.trades.append(tr); self.trade = tr; self.day_n += 1
            self.events.append((t, "ENTRY", tr))
            # rest of the same minute
            back = (hi is not None and hi >= tr["sl"]) if sh else (lo is not None and lo <= tr["sl"])
            if back:
                tr["unclear"] = True
                if self.strict or ((c >= tr["sl"]) if sh else (c <= tr["sl"])):
                    self._end(tr, t, "sl"); return
            if (lo is not None and lo <= tr["tp"]) if sh else (hi is not None and hi >= tr["tp"]): self._end(tr, t, "tp")
            return

    def _manage(self, tr, t, hi, lo):
        sh = tr["side"] == "SHORT"
        adverse, good = (hi, lo) if sh else (lo, hi)
        if adverse is not None and ((adverse >= tr["sl"]) if sh else (adverse <= tr["sl"])):
            self._end(tr, t, "sl"); return
        if good is not None:
            tr["mfe"] = max(tr["mfe"], ((tr["fill"] - good) if sh else (good - tr["fill"])) / tr["risk"])
            if (good <= tr["tp"]) if sh else (good >= tr["tp"]): self._end(tr, t, "tp")

    def _end(self, tr, t, state):
        tr["state"], tr["end_t"] = state, t
        tr["r"] = self.cfg["RR"] if state == "tp" else -1.0
        self.trade = None
        self.events.append((t, state.upper(), tr))


# ---------------------------------------------------------------- texts (short, trade-only)
def when(ms):
    g = time.gmtime(ms / 1000 + 19800)
    return f"{g.tm_mday} {time.strftime('%b', g)}, " + time.strftime("%I:%M %p", g).lstrip("0")


def fmt(x): return f"{x:,.1f}"
def name(s): return f"{when(s['t'])}, {s['tf']}m {s['side'].title()}"
def word(s): return "SELL" if s["side"] == "SHORT" else "BUY"
def dot(s): return "🔴" if s["side"] == "SHORT" else "🟢"


def setup_text(s, rr):
    sh = s["side"] == "SHORT"
    return (f"{dot(s)} <b>5 EMA setup: BTC {word(s)}{' AT THE TOP' if s.get('top') else ''}</b>\n{name(s)}\n\n"
            f"{'Sell below' if sh else 'Buy above'}: <b>{fmt(s['entry'])}</b>\n"
            f"SL: <b>{fmt(s['sl'])}</b>\n"
            f"TP: <b>{fmt(s['tp'])}</b> (1:{rr:g})"
            + (f"\n\nUpdated {when(s['close_t']).split(', ')[1]}: moved to the new candle." if s.get("moved_told") else ""))


def entry_text(s):
    return (f"✅ <b>5 EMA ENTRY: BTC {word(s)}</b> {dot(s)}\n{name(s)}\n\n"
            f"Entry {fmt(s['fill'])} · SL {fmt(s['sl'])} · TP {fmt(s['tp'])}")


def end_text(s):
    win = s["state"] == "tp"
    return (f"{'🏁' if win else '❌'} <b>5 EMA {'TP HIT' if win else 'SL HIT'}: BTC {word(s)}</b>\n"
            f"{name(s)}\n{s['r']:+g}R at {when(s['end_t'])}")


def plain(text): return html.unescape(re.sub(r"<[^>]+>", "", text))


# ---------------------------------------------------------------- chart
def chart_png(s, bars, rr, n=60):
    try:
        import io
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
        from matplotlib.ticker import FuncFormatter
        R = bars[-n:]
        up, dn, bg, grid, txt, gold = "#0ecb81", "#f6465d", "#161a1e", "#2b3139", "#b7bdc6", "#f0b90b"
        fig, ax = plt.subplots(figsize=(11, 6.2), dpi=110)
        fig.patch.set_facecolor(bg); ax.set_facecolor(bg)
        for k, (t, o, h, l, c, e) in enumerate(R):
            col = up if c >= o else dn
            ax.vlines(k, l, h, color=col, lw=1, zorder=3)
            ax.add_patch(Rectangle((k - .31, min(o, c)), .62, max(abs(c - o), (h - l) * .02 + 1e-9), color=col, zorder=4))
        ax.plot(range(len(R)), [r[5] for r in R], color=gold, lw=1.6, zorder=5)
        xr = len(R) + 11
        ax.text(len(R) + .2, R[-1][5], "5 EMA", color=gold, fontsize=9, fontweight="bold", va="center", zorder=8)
        ka = next((k for k, r in enumerate(R) if r[0] == s["t"]), len(R) - 1)
        sh = s["side"] == "SHORT"
        a = R[ka]
        ax.add_patch(Rectangle((ka - .75, a[3]), 1.5, a[2] - a[3], fill=False, ec="#ffffff", lw=1.5, zorder=7))
        ax.annotate("Alert candle", (ka, a[2] if sh else a[3]), xytext=(0, 14 if sh else -22), textcoords="offset points",
                    ha="center", color="#ffffff", fontsize=9.5, fontweight="bold", zorder=8)
        ys = [r[2] for r in R] + [r[3] for r in R] + [s["entry"], s["sl"], s["tp"]]
        lo, hi = min(ys), max(ys); pad = (hi - lo) * .08
        gap, at = (hi - lo) * .042, None                 # keep the labels apart when the stop is tiny
        for lab, p, col in sorted((("Entry", s["entry"], "#1e90ff"), ("SL", s["sl"], dn), (f"TP 1:{rr:g}", s["tp"], up)),
                                  key=lambda x: x[1]):
            at = p if at is None else max(p, at + gap)
            ax.hlines(p, ka, xr - 4.5, color=col, lw=1.4, zorder=6)
            ax.text(xr - 4.2, at, f"{lab}  {fmt(p)}", color=col, fontsize=9.5, va="center", fontweight="bold", zorder=8)
        ax.set_ylim(lo - pad, hi + pad); ax.set_xlim(-1, xr + 5)
        ax.yaxis.tick_right(); ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
        ticks = list(range(0, len(R), max(1, len(R) // 8)))
        ax.set_xticks(ticks)
        ax.set_xticklabels([time.strftime("%d %b\n%I:%M %p", time.gmtime(R[k][0] / 1000 + 19800)) for k in ticks])
        ax.tick_params(colors=txt, labelsize=8.5)
        for sp in ax.spines.values(): sp.set_color(grid)
        ax.grid(color=grid, lw=.5)
        ax.set_title(f"BTCUSDT.P {s['tf']}m  ·  5 EMA {word(s)}  ·  {name(s)}", color="#eaecef", fontsize=11.5, loc="left")
        fig.text(.01, .01, "Binance perpetual candles · times in IST · drawn by your 5 EMA study", color="#5e6673", fontsize=8)
        fig.tight_layout(rect=(0, .02, 1, 1))
        buf = io.BytesIO(); fig.savefig(buf, format="png", facecolor=bg); plt.close(fig)
        return buf.getvalue()
    except Exception as ex:
        print("chart failed:", ex); return None


# ---------------------------------------------------------------- telegram + state
def tg(method, fields, photo=None):
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"
    b = uuid.uuid4().hex
    body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
    if photo:
        body += (f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="chart.png"\r\n'
                 f"Content-Type: image/png\r\n\r\n").encode() + photo + b"\r\n"
    body += f"--{b}--\r\n".encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read().decode())
    except urllib.error.HTTPError as ex:             # never let the token reach the public log
        raise RuntimeError(f"telegram {method}: HTTP {ex.code}") from None
    except Exception as ex:
        raise RuntimeError(f"telegram {method}: {type(ex).__name__}") from None


def send(text, png=None, edit=None):
    """Sends a message and returns [message id, has a photo]. With edit=[id, photo] it updates that one instead (no new
    notification), and sends a new one only if Telegram refuses the update."""
    chat = os.environ["TELEGRAM_CHAT_ID"]            # the owner's own chat only
    if edit and png and edit[1]:
        try:
            media = json.dumps({"type": "photo", "media": "attach://photo", "caption": text, "parse_mode": "HTML"})
            tg("editMessageMedia", {"chat_id": chat, "message_id": edit[0], "media": media}, png); return edit
        except Exception as ex: print("update failed, sending a new message:", ex)
    if png:
        try:
            m = tg("sendPhoto", {"chat_id": chat, "caption": text, "parse_mode": "HTML"}, png)
            return [m["result"]["message_id"], True]
        except Exception as ex: print("photo send failed:", ex)
    m = tg("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"})
    return [m["result"]["message_id"], False]


def scope_id(e): return f"{e.cfg['SCOPE']}/{e.cfg['TOP_HOURS']:g}/{e.cfg['TOP_NEAR']}"


def load_state():
    try:
        with open(STATE_FILE) as fh: return json.load(fh)
    except Exception: return None


def save_state(e, told):
    with open(STATE_FILE + ".tmp", "w") as fh: json.dump({"v": 1, "scope": scope_id(e), "engine": e.dump(), "told": told}, fh)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


# ---------------------------------------------------------------- live
def deliver(e, told, fresh, kind, s):
    if kind == "SETUP":
        cur = e.alert[s["side"]]
        if not fresh or not cur or cur["t"] != s["t"]: return False            # already broken or replaced
        before = told.get(s["side"])
        before = before if isinstance(before, dict) and before["run"] == s["run"] else None
        s["moved_told"] = bool(before)
        msg = send(setup_text(s, e.cfg["RR"]), chart_png(s, e.bars[str(s["tf"])], e.cfg["RR"]), before and before["msg"])
        told[s["side"]] = {"run": s["run"], "msg": msg}
    elif kind == "ENTRY":
        if not fresh: return False
        send(entry_text(s)); s["told"] = True
    else:
        if not s["told"]: return False
        send(end_text(s))
    return True


def live():
    end = time.time() + 60 * float(E("RUN_MINUTES", 0))
    e, told, st = Engine(), {}, load_state()
    now = time.time() * 1000
    st = st if st and st.get("v") == 1 and st["engine"]["last"] and now - st["engine"]["last"][0] < 2 * 86400000 else None
    if st and st.get("scope") == scope_id(e):
        e.load(st["engine"]); told = st.get("told") or {}
        print("state restored, last minute", when(e.last[0]), "| open trade:", name(e.trade) if e.trade else "none")
    else:                                            # first run, or the rule for what is sent has changed
        stop = st["engine"]["last"][0] if st else None
        days = max(5, e.cfg["TOP_HOURS"] / 24 + 2)
        for r in history(int(now - days * 86400000) // (15 * MIN) * 15 * MIN):
            if stop and r[0] >= stop: break
            e.feed(r)
        e.events, e.trades, e.trade, e.day_n = [], [], None, 0        # nobody was told about those trades
        for al in e.alert.values():
            if al: al["announced"] = False
        if st and st["engine"]["trade"]:             # a trade that was already sent is followed to its result
            e.trade = st["engine"]["trade"]; e.trades = [e.trade]
        print(f"fresh start, learnt from the last {days:g} days | open trade:", name(e.trade) if e.trade else "none")
    print(f"settings {json.dumps(e.cfg)}")
    n, last_log = 0, 0
    while True:
        try:
            gap = int((time.time() * 1000 - e.last[0]) // MIN) + 3
            rows = history(e.last[0]) if gap > 1400 else klines(e.last[0], max(5, gap))
            for r in rows: e.feed(r)
            now = time.time() * 1000
            evs, e.events = e.events, []
            for ts, kind, s in evs:
                try:
                    if deliver(e, told, now - ts < STALE_MIN * MIN, kind, s): print(when(now), "sent", kind, name(s))
                except Exception as ex:
                    s["tries"] = s.get("tries", 0) + 1
                    print(when(now), "send error:", kind, ex)
                    if s["tries"] < 5: e.events.append((ts, kind, s))          # try again at the next look
            if time.time() - last_log > 1800:
                last_log = time.time()
                print(f"{when(now)} watching. price {fmt(rows[-1][4])}, range shift {e.bias}, trades today {e.day_n}, "
                      f"open: {name(e.trade) if e.trade else 'none'}")
        except Exception as ex:
            print(when(time.time() * 1000), "error:", ex)
        save_state(e, told)
        n += 1
        if time.time() + POLL_SEC > end: break
        time.sleep(POLL_SEC)


# ---------------------------------------------------------------- backtest (log only)
def run_rows(rows, cfg=None):
    e = Engine(cfg, strict=True)
    for r in rows: e.feed(r)
    return e


def stats(trades, days):
    done = [t for t in trades if t["r"] is not None]
    w = [t for t in done if t["r"] > 0]
    net = sum(t["r"] for t in done)
    fees = sum(2 * FEE_PCT / 100 * t["fill"] / t["risk"] for t in done)
    eq = peak = dd = 0.0; streak = worst = 0
    for t in done:
        eq += t["r"]; peak = max(peak, eq); dd = max(dd, peak - eq)
        streak = 0 if t["r"] > 0 else streak + 1; worst = max(worst, streak)
    med = sorted(t["risk"] / t["fill"] * 100 for t in done)[len(done) // 2] if done else 0
    return (f"trades {len(done):4d} ({len(done) / days:4.1f}/day)  wins {len(w):4d}  losses {len(done) - len(w):4d}  "
            f"win% {100 * len(w) / max(1, len(done)):4.1f}  total {net:+7.1f}R  after fees {net - fees:+8.1f}R  "
            f"max DD {dd:5.1f}R  worst losing run {worst:2d}  median SL {med:.3f}% (fees {2 * FEE_PCT / med if med else 0:.2f}R)  "
            f"unclear {sum(t['unclear'] for t in done)}")


def backtest():
    days = int(E("BT_DAYS", 90))
    t0 = int(time.time() * 1000 - (days + 5) * 86400000) // (15 * MIN) * 15 * MIN
    rows = history(t0)[:-1]
    gaps = sum(1 for a, b in zip(rows, rows[1:]) if b[0] - a[0] != MIN)
    cut = rows[-1][0] - days * 86400000
    print(f"{len(rows)} one-minute candles {when(rows[0][0])} to {when(rows[-1][0])}, gaps {gaps}, results count the last {days} days")
    print("settings", json.dumps(CFG))
    v1 = dict(SCOPE="shift")
    runs = [("DEFAULT", {}), ("BEFORE (range shift, buys and sells)", v1)]
    runs += [(f"top of {h} hours", dict(TOP_HOURS=h)) for h in (4, 8, 12, 48, 72)]
    runs += [(f"DEFAULT, top at most {n} candles before", dict(TOP_NEAR=n)) for n in (0, 1, 6)]
    runs += [("DEFAULT, no daily limit", dict(MAX_TRADES=0)), ("DEFAULT, max 2 a day", dict(MAX_TRADES=2))]
    runs += [(f"DEFAULT, stop at least {m}%", dict(MIN_SL_PCT=m)) for m in (0.1, 0.2, 0.3)]
    runs += [(f"DEFAULT, 1:{x}", dict(RR=x)) for x in (2, 4, 5)]
    for label, cfg in runs:
        e = run_rows(rows, cfg)
        T = [t for t in e.trades if t["fill_t"] >= cut]
        print(f"\n== {label}")
        print("  both  ", stats(T, days))
        S = [x[2] for x in e.events if x[1] == "SETUP" and x[0] >= cut]
        tops = len({x["run"] for x in S}); closed = sum(t["r"] is not None for t in T)
        busy = {}
        for t in T: busy[int((t["fill_t"] + 19800000) // 86400000)] = busy.get(int((t["fill_t"] + 19800000) // 86400000), 0) + 1
        print(f"  setups {tops} ({tops / days:.1f}/day), with every moved candle {len(S)} ({len(S) / days:.1f}/day) | notifications a day: "
              f"{(tops + len(T) + closed) / days:.1f} (one per setup) or {(len(S) + len(T) + closed) / days:.1f} (one per candle) | "
              f"days without a trade {days - len(busy)}")
        if label.startswith("BEFORE"):
            print("  sells ", stats([t for t in T if t["side"] == "SHORT"], days))
            print("  buys  ", stats([t for t in T if t["side"] == "LONG"], days))
        if label == "DEFAULT":
            for m in sorted({time.strftime("%Y-%m", time.gmtime(t["fill_t"] / 1000 + 19800)) for t in T}):
                print("   ", m, stats([t for t in T if time.strftime("%Y-%m", time.gmtime(t["fill_t"] / 1000 + 19800)) == m], 30))
            print("  last 20 trades:")
            for t in T[-20:]:
                print(f"    {name(t)}: entry {fmt(t['fill'])} SL {fmt(t['sl'])} TP {fmt(t['tp'])} filled {when(t['fill_t'])} -> "
                      f"{t['state']} {when(t['end_t']) if t['end_t'] else ''} {t['r'] if t['r'] is not None else 'open'}")


if __name__ == "__main__":
    backtest() if sys.argv[1:2] == ["backtest"] else live()
