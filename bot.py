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
  5. Triggered / cancelled (not triggered within 3 candles, or a candle CLOSES past SL first = void),
     then 1:4, 1:5 or SL hit.
Run modes:
  python bot.py                 live loop (GitHub Actions), RUN_MINUTES long
  python bot.py backtest X.csv  replay a 30m CSV (ms,open,high,low,close) and print alerts
Every alert goes out as a picture of the Binance candles with the swing, the Fib levels and
the 38% zone drawn on it (matplotlib), with the alert text as its caption.
Secrets: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, optional TELEGRAM_GROUP_ID (friends' group copy).
"""
import html, io, json, os, re, sys, time, uuid, urllib.parse, urllib.request

FIB = 0.382
ZZ_PCT = float(os.getenv("ZZ_PCT", 1.2)) / 100     # swing turn size (zigzag)
MIN_LEG = float(os.getenv("MIN_LEG", 3.0)) / 100   # smallest A->B leg watched
CLOSE_SWINGS = os.getenv("CLOSE_SWINGS", "1") == "1"   # also find swings on candle CLOSES (Sam, 14 Dec)
MIN_LEG_CLOSE = float(os.getenv("MIN_LEG_CLOSE", 1.8)) / 100   # smallest close-to-close leg watched
CLOSE_BODY_X = float(os.getenv("CLOSE_BODY_X", 1.25))   # close swings: hammer wick >= this x body (wick swings: 1.5)
CLOSE_FRESH_TOL = float(os.getenv("CLOSE_FRESH_TOL", 0.1)) / 100   # close swings: hammer may sit this close under the pullback high
MAJOR_BARS = int(os.getenv("MAJOR_BARS", 47))      # lookback for the "major" swing
HU_PCT = float(os.getenv("HU_PCT", 0.3)) / 100     # heads-up distance from the zone
EXPIRY = 3                                          # candles for entry to trigger
CROSS_PCT = float(os.getenv("CROSS_PCT", 0.05)) / 100  # entry counts only when a candle CLOSES this far past it
SWEEP_LOOK = 6
FRESH_REQ = os.getenv("FRESH_REQ", "1") == "1"   # hammer must make a fresh high (short) / low (long) of the pullback
NOISE_MAX = int(os.getenv("NOISE_MAX", 3))         # max earlier pullback candles allowed to trade in the 38% zone
READABLE_NAMES = os.getenv("READABLE_NAMES", "1") == "1"  # name trades "16 Dec, 5:30 PM, 1H Short" (Sam, 16 Dec)
VOID_ON_CLOSE = os.getenv("VOID_ON_CLOSE", "1") == "1"  # void needs a candle CLOSE past the hammer low/high, not a wick
TREND_RULE = os.getenv("TREND_RULE", "1") == "1"   # skip setups against the trend (Sam, 21 Dec): see trend_check()
TREND_EMA = int(os.getenv("TREND_EMA", 50))     # trend average: this many candles (EMA of closes), same timeframe
TREND_LOOK = int(os.getenv("TREND_LOOK", 48))   # lower high / higher low: compared with this many candles before the swing start
SIDEWAYS_OK = os.getenv("SIDEWAYS_OK", "1") == "1"   # option 1 (Sam, 22 Dec): let a long sideways pullback that ends in a sharp move into the zone through
SW_MIN_BARS = int(os.getenv("SW_MIN_BARS", 8))          # pullback candles incl. the hammer
SW_LAST_SHARE = float(os.getenv("SW_LAST_SHARE", 50)) / 100   # last 3 candles make at least this share of the pullback move
SHADOW_LOG = os.getenv("SHADOW_LOG", "1") == "1"     # other not-clean setups: tracked silently in shadow_log.csv, no Telegram alert (Sam, 22 Dec)
SHADOW_FILE = os.getenv("SHADOW_FILE", "shadow_log.csv")
ORDER_LINE = os.getenv("ORDER_LINE", "1") == "1"
EXIT_BE = os.getenv("EXIT_BE", "1") == "1"         # Sam, 22 Dec: aim for 1:5; at 1:3 move the stop to +1R
BE_AT = float(os.getenv("BE_AT", 3))                 # R reached that moves the stop
BE_TO = float(os.getenv("BE_TO", 1))                 # where the stop goes, in R
TOUCH_TRACK = os.getenv("TOUCH_TRACK", "1") == "1"   # Sam, 26 Dec: also follow a resting stop order filled on the first touch   # Sam, 22 Dec: values to type into a Binance stop order (text only)
FC_PROB = os.getenv("FC_PROB", "1") == "1"   # show measured false-cross / failed-entry odds in alerts (Sam, 22 Dec)
CLEAN_RETRACE = os.getenv("CLEAN_RETRACE", "1") == "1"   # pullback must be clean: solid bodies, no wicky chop (Sam, 16 Dec, S161530)
RQ_BODY = float(os.getenv("RQ_BODY", 35)) / 100   # pullback candles: average body at least this share of the candle
RQ_EFF = float(os.getenv("RQ_EFF", 25)) / 100     # pullback: net move at least this share of the candles' total size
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


def day_time(ms):
    g = time.gmtime(ms / 1000 + 19800)
    return time.strftime("%d %b %Y (%a)", g), time.strftime("%I:%M %p", g) + " IST"


def when(ms, what="Candle"):
    d, t = day_time(ms)
    return f"📅 Date: <b>{d}</b>\n🕐 {what}: <b>{t}</b>"


def plain(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text))


class Engine:
    """Replays candles one by one; emits (bar_ts, key, kind, text) events."""

    def __init__(self, tf):
        self.tf = tf
        self.bar_ms = 1800000 if tf == "30m" else 3600000
        self.R = []
        self.piv = []          # confirmed zigzag pivots: (idx, 'H'|'L')
        self.mode, self.ext = None, None
        self.pivc = []         # zigzag pivots on candle closes: (idx, 'H'|'L')
        self.cmode, self.cext = None, None
        self.setups = []       # pending/active setups
        self.legcount = {}     # leg id -> setups made
        self.skipped = []      # (t, side, fresh, noise) setups dropped by the fresh/chop rule
        self.hu = {}           # leg id -> zone level of last heads-up
        self.shadow_ids = set()  # shadow setups: tracked, never alerted
        self.shadow_all = []
        self.shadow_legcount = {}
        self.events = []
        self.ema = []          # moving average of closes, for the trend rule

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

    # zigzag on candle closes (swings drawn on closing prices)
    def _zzc(self, i):
        c = self.R[i][4]
        if self.cmode is None:
            self.cmode, self.cext = "up", i; return
        if self.cmode == "up":
            if c >= self.R[self.cext][4]: self.cext = i
            elif c <= self.R[self.cext][4] * (1 - ZZ_PCT):
                self.pivc.append((self.cext, "H")); self.cmode, self.cext = "down", i
        else:
            if c <= self.R[self.cext][4]: self.cext = i
            elif c >= self.R[self.cext][4] * (1 + ZZ_PCT):
                self.pivc.append((self.cext, "L")); self.cmode, self.cext = "up", i

    def legs(self, i):
        """Active legs at closed bar i. Returns list of dicts."""
        R, out = self.R, []
        for basis in (("wick", "close") if CLOSE_SWINGS else ("wick",)):
            cl = basis == "close"
            hi, lo = (4, 4) if cl else (2, 3)          # price used for highs / lows
            piv, minleg = (self.pivc, MIN_LEG_CLOSE) if cl else (self.piv, MIN_LEG)
            for side in ("LONG", "SHORT"):
                typ = "L" if side == "LONG" else "H"
                cands = []
                for j, tp in reversed(piv):
                    if tp != typ or i - j > 200: continue
                    seg = R[j:i + 1]
                    if side == "LONG":
                        if min(r[lo] for r in seg) < R[j][lo]: continue      # A broken
                        b = max(range(j + 1, i + 1), key=lambda k: R[k][hi]) if i > j else None
                        if b is None: continue
                        size = (R[b][hi] - R[j][lo]) / R[j][lo]
                    else:
                        if max(r[hi] for r in seg) > R[j][hi]: continue
                        b = min(range(j + 1, i + 1), key=lambda k: R[k][lo]) if i > j else None
                        if b is None: continue
                        size = (R[j][hi] - R[b][lo]) / R[j][hi]
                    # invalid once a candle closes clearly through the 38% level (BREAK_PCT past it)
                    deep = (R[b][hi] - (FIB + BREAK) * (R[b][hi] - R[j][lo])) if side == "LONG" else (R[b][lo] + (FIB + BREAK) * (R[j][hi] - R[b][lo]))
                    gone = any((r[4] < deep) if side == "LONG" else (r[4] > deep) for r in R[b + 1:i + 1])
                    if size >= minleg and b - j >= 3 and not gone:
                        cands.append((j, b, size))
                if not cands: continue
                picks = {cands[0][0]: ("recent", cands[0])}          # most recent swing
                inwin = [c for c in cands if i - c[0] <= MAJOR_BARS]
                if inwin:
                    big = max(inwin, key=lambda c: c[2])
                    if big[0] not in picks: picks[big[0]] = ("major", big)
                for j, (name, (a, b, size)) in picks.items():
                    out.append(self._leg(side, a, b, name + (" (on closes)" if cl else ""), i, cl))
        # drop a leg whose zone duplicates another's
        uniq = []
        for L in out:
            if L and not any(u["side"] == L["side"] and abs(u["lvl"] - L["lvl"]) / L["lvl"] < 0.0015 for u in uniq):
                uniq.append(L)
        return uniq

    def _leg(self, side, a, b, name, i, cl=False):
        R = self.R
        if cl:   # swing drawn on candle closes
            A, B = R[a][4], R[b][4]
            lw = B - FIB * (B - A) if side == "LONG" else B + FIB * (A - B)
            deep = B - 0.618 * (B - A) if side == "LONG" else B + 0.618 * (A - B)
            return dict(side=side, a=a, b=b, A=A, B=B, lvl=lw, zlo=lw, zhi=lw, deep=deep, name=name,
                        basis="close", id=f"{self.tf}:{side}:C:{R[a][0]}")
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

    def _emit(self, ts, key, kind, text, ctx=None):
        if self.shadow_ids and any(sid in key for sid in self.shadow_ids):
            return              # shadow setup: no alert
        self.events.append((ts, key, kind, text, ctx))

    def _touch(self, s, t, h, l):
        long_ = s["side"] == "LONG"
        if not s.get("touched"):
            if s["state"] != "pending": return
            if not ((h >= s["entry"]) if long_ else (l <= s["entry"])): return
            s["touched"], s["tstate"], s["tstop"], s["tt"] = True, "open", s["sl"], t
            # same candle: the order of touch and stop is unknown, so count the stop (conservative)
            if (l <= s["sl"]) if long_ else (h >= s["sl"]):
                self._tclose(s, t, "sl")
            return
        if s.get("tstate") != "open": return
        if s["state"] == "active":          # a clean close came: the normal alerts take over
            s["tstate"] = "handed"; return
        d = abs(s["entry"] - s["sl"])
        best = ((h - s["entry"]) if long_ else (s["entry"] - l)) / d if d else 0
        stop = s["tstop"]
        if (l <= stop) if long_ else (h >= stop):
            self._tclose(s, t, "be1" if s.get("tmoved") else "sl"); return
        if (h >= s["tp"][1]) if long_ else (l <= s["tp"][1]):
            self._tclose(s, t, "tp5"); return
        if EXIT_BE and not s.get("tmoved") and best >= BE_AT:
            lvl, ns = be_levels(s)
            s["tmoved"], s["tstop"] = True, ns     # applies from the next candle
            self._emit(t, f"TMOVE:{s['id']}", "MOVE",
                       f"{self._sh(s, '🔒 <b>MOVE YOUR STOP TO +1R NOW</b>')}\n\n{when(t)}\n\n"
                       f"Price reached 1:{BE_AT:g} at <b>{f(lvl)}</b>.\n"
                       f"▶️ Move your stop loss to <b>{f(ns)}</b> (+{BE_TO:g}R). Target stays 1:5 at {f(s['tp'][1])}.\n"
                       f"{touch_note(s)}\n<i>Alert only. No order is changed.</i>", s["ctx"])

    def _tclose(self, s, t, how):
        s["tstate"] = how
        head, line = {
            "sl": ("🛑 <b>STOP LOSS HIT</b>", f"Price reached the stop loss <b>{f(s['sl'])}</b> (-1R)."),
            "be1": ("🔒 <b>CLOSED AT +1R</b>", f"Price came back to the moved stop <b>{f(s['tstop'])}</b> after reaching 1:{BE_AT:g}. Trade closed at <b>+{BE_TO:g}R</b>."),
            "tp5": ("🏆 <b>TARGET 1:5 HIT</b>", f"1:5 target <b>{f(s['tp'][1])}</b> reached (+5R)."),
        }[how]
        self._emit(t, f"T{how.upper()}:{s['id']}", how.upper(),
                   f"{self._sh(s, head)}\n\n{when(t)}\n\n{line}\n{touch_note(s)}", s["ctx"])

    def _lctx(self, L):
        return dict(tf=self.tf, side=L["side"], a_t=self.R[L["a"]][0], b_t=self.R[L["b"]][0],
                    A=L["A"], B=L["B"], zlo=L["zlo"], zhi=L["zhi"], name=L["name"])

    def _sh(self, s, word):
        """Header of a message about an existing setup."""
        return (f"{word}\n{s['dot']} <b>{s['side']} · BTC {s['tag']}</b> {s['dot']}\n"
                f"{tline(s)}")

    def step(self, bar, closed=True):
        """Feed one candle. closed=False: forming candle, touch events only."""
        if closed:
            self.R.append(bar); i = len(self.R) - 1
            _k = 2 / (TREND_EMA + 1); _p = self.ema[-1] if self.ema else bar[4]
            self.ema.append(_p + _k * (bar[4] - _p))
            self._zz(i)
            if CLOSE_SWINGS: self._zzc(i)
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
                dot = "🟢" if L["side"] == "LONG" else "🔴"
                self._emit(t, key, "HEADSUP",
                           f"👀 <b>HEADS-UP · BTC {tag}</b>\n{dot} <b>{L['side']} side</b> {dot}\n\n"
                           f"{when(t)}\n\n"
                           f"Price is near your 38% zone.\n\n"
                           f"📏 38% zone: <b>{f(L['zlo'])} - {f(L['zhi'])}</b>\n"
                           f"📐 Swing: {f(L['A'])} → {f(L['B'])}\n"
                           f"      ({ist(self.R[L['a']][0])} → {ist(self.R[L['b']][0])})\n\n"
                           f"🔎 Watch for a hammer {'closing above' if L['side']=='LONG' else 'closing below'} the zone.\n"
                           f"⏳ <b>Not a trade yet.</b> A setup alert with entry and SL comes only if a hammer forms.",
                           self._lctx(L))

        # 1b) a resting stop order fills on the first touch of the entry (Sam, 26 Dec): follow that
        #     position for the 1:3 stop move and its result, even before (or without) a clean close.
        if TOUCH_TRACK:
            for s in self.setups:
                if not s.get("shadow"): self._touch(s, t, h, l)

        # 2) pending setups: trigger / void / cancel, then results
        for s in self.setups:
            if s["done"]: continue
            if s["state"] == "pending":
                buf = s["entry"] * CROSS_PCT
                if s["side"] == "LONG":
                    touch, hit_sl, clean = h >= s["entry"], l <= s["sl"], c >= s["entry"] + buf
                    shut = c < s["sl"]
                else:
                    touch, hit_sl, clean = l <= s["entry"], h >= s["sl"], c <= s["entry"] - buf
                    shut = c > s["sl"]
                clean = closed and clean
                # Sam (13 Dec): void = a candle CLOSES past the hammer low (long) / high (short)
                # before any clean close past the entry. A wick through it alone doesn't void.
                if VOID_ON_CLOSE: hit_sl = closed and shut
                if hit_sl and not clean:
                    s["state"] = "void"; s["done"] = True
                    side_w = "below the hammer low" if s["side"] == "LONG" else "above the hammer high"
                    why = (f"A candle closed at <b>{f(c)}</b>, {side_w} ({f(s['sl'])}), before any candle "
                           f"closed cleanly past the entry {f(s['entry'])}." if VOID_ON_CLOSE else
                           f"Stop loss {f(s['sl'])} was hit before any candle closed cleanly past the entry {f(s['entry'])}.")
                    self._emit(t, f"VOID:{s['id']}", "VOID",
                               f"{self._sh(s, '⚪ <b>VOID, NO TRADE</b>')}\n\n{when(t + self.bar_ms, 'Candle closed') if VOID_ON_CLOSE else when(t)}\n\n"
                               f"{why}", s["ctx"])
                    continue
                if clean:
                    s["state"] = "active"
                    word = "above" if s["side"] == "LONG" else "below"
                    self._emit(t, f"TRIG:{s['id']}", "TRIGGER",
                               f"{self._sh(s, '✅ <b>ENTRY CONFIRMED</b>')}\n\n{when(t + self.bar_ms, 'Candle closed')}\n\n"
                               f"The candle closed at <b>{f(c)}</b>, cleanly {word} the entry {f(s['entry'])}.\n"
                               f"<b>▶️ Your call: enter manually if you like it.</b>\n\n"
                               f"🛑 Stop loss: {f(s['sl'])}\n🎯 Target 1:4: {f(s['tp'][0])}\n🏆 Target 1:5: {f(s['tp'][1])}\n"
                               f"{be_line(s)}".rstrip("\n") +
                               f"{fc_entry(s, c)}",
                               s["ctx"])
                elif closed:
                    if touch:
                        word = "above" if s["side"] == "LONG" else "below"
                        ext = h if s["side"] == "LONG" else l
                        self._emit(t, f"FAKE:{s['id']}:{t}", "FAKE",
                                   f"{self._sh(s, '⚠️ <b>FALSE CROSS, NOT AN ENTRY</b>')}\n\n{when(t + self.bar_ms, 'Candle closed')}\n\n"
                                   f"Price went {word} the entry {f(s['entry'])} (to {f(ext)}) but the candle "
                                   f"closed back at {f(c)}.\nStill waiting for a clean close {word} {f(s['entry'])}."
                                   + ("\n📌 A stop order resting at the entry has likely filled; the bot follows it for the 1:3 stop move." if TOUCH_TRACK else "")
                                   + f"{fc_after_fake()}", s["ctx"])
                        s["fakes"] = s.get("fakes", 0) + 1
                    s["age"] += 1
                    if s["age"] >= EXPIRY:
                        s["state"] = "cancelled"; s["done"] = True
                        self._emit(t, f"CXL:{s['id']}", "CANCEL",
                                   f"{self._sh(s, '❌ <b>CANCELLED, NO TRADE</b>')}\n\n{when(t)}\n\n"
                                   f"No candle closed cleanly past the entry {f(s['entry'])} within 3 candles.", s["ctx"])
                    continue
                else:
                    continue
            if s["state"] == "active":
                long_ = s["side"] == "LONG"
                d = abs(s["entry"] - s["sl"])
                stop = s.get("stop", s["sl"])
                best = ((h - s["entry"]) if long_ else (s["entry"] - l)) / d if d else 0
                sl_hit = (l <= stop) if long_ else (h >= stop)
                tp_hit = [h >= x for x in s["tp"]] if long_ else [l <= x for x in s["tp"]]
                if sl_hit and s.get("moved"):
                    s["state"] = "be1"; s["done"] = True
                    self._emit(t, f"BE:{s['id']}", "BE",
                               f"{self._sh(s, '🔒 <b>CLOSED AT +1R</b>')}\n\n{when(t)}\n\n"
                               f"Price came back to the moved stop <b>{f(stop)}</b> after reaching 1:{BE_AT:g}. "
                               f"Trade closed at <b>+{BE_TO:g}R</b>.", s["ctx"])
                    continue
                if sl_hit and not s["tp4"]:
                    s["state"] = "sl"; s["done"] = True
                    self._emit(t, f"SL:{s['id']}", "SL",
                               f"{self._sh(s, '🛑 <b>STOP LOSS HIT</b>')}\n\n{when(t)}\n\n"
                               f"Stopped out at <b>{f(s['sl'])}</b> (-1R).", s["ctx"])
                    continue
                if tp_hit[0] and not s["tp4"]:
                    s["tp4"] = True
                    self._emit(t, f"TP4:{s['id']}", "TP4",
                               f"{self._sh(s, '🎯 <b>1:4 REACHED</b>')}\n\n{when(t)}\n\n"
                               f"Price reached 1:4 at <b>{f(s['tp'][0])}</b>.\n"
                               f"Still running for 1:5 at {f(s['tp'][1])}"
                               + (f", with the stop at +{BE_TO:g}R ({f(be_levels(s)[1])})." if EXIT_BE else "."),
                               s["ctx"])
                if tp_hit[1]:
                    s["state"] = "tp5"; s["done"] = True
                    self._emit(t, f"TP5:{s['id']}", "TP5",
                               f"{self._sh(s, '🏆 <b>TARGET 1:5 HIT</b>')}\n\n{when(t)}\n\n"
                               f"1:5 target <b>{f(s['tp'][1])}</b> reached (+5R).", s["ctx"])
                elif not EXIT_BE and s["tp4"] and sl_hit:
                    s["state"] = "tp4"; s["done"] = True   # old rule: back to SL after 1:4 counted as 1:4 booked
                elif EXIT_BE and not s.get("moved") and best >= BE_AT:
                    lvl, ns = be_levels(s)
                    s["moved"] = True; s["stop"] = ns      # applies from the next candle
                    if not s.get("tmoved"): self._emit(t, f"MOVE:{s['id']}", "MOVE",
                               f"{self._sh(s, '🔒 <b>MOVE YOUR STOP TO +1R NOW</b>')}\n\n{when(t)}\n\n"
                               f"Price reached 1:{BE_AT:g} at <b>{f(lvl)}</b>.\n"
                               f"▶️ Move your stop loss to <b>{f(ns)}</b> (+{BE_TO:g}R). Target stays 1:5 at {f(s['tp'][1])}.\n"
                               f"<i>Alert only. No order is changed.</i>", s["ctx"])
        if not closed:
            return

        # 3) new setup on the closed candle
        rng = h - l
        if rng <= 0: return
        body = abs(c - o)
        lw_, uw_ = min(o, c) - l, h - max(o, c)
        for L in prev_legs:
            if self.legcount.get(L["id"], 0) >= MAX_SETUPS_PER_LEG: continue
            if any(not s["done"] and s["leg"] == L["id"] and not s.get("shadow") for s in self.setups): continue
            if any(s["t"] == t and s["side"] == L["side"] and not s.get("shadow") for s in self.setups): continue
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
            if not shape and L.get("basis") == "close":
                bx = CLOSE_BODY_X
                shape = ((lw_ >= bx * body and lw_ >= 0.45 * rng and uw_ <= 0.35 * rng) if L["side"] == "LONG"
                         else (uw_ >= bx * body and uw_ >= 0.45 * rng and lw_ <= 0.35 * rng))
            if not (shape and at_zone): continue
            pb = self.R[L["b"] + 1:i]
            ftol = CLOSE_FRESH_TOL if L.get("basis") == "close" else 0
            if L["side"] == "LONG":
                fresh = all(l < r[3] * (1 + ftol) for r in pb)
            else:
                fresh = all(h > r[2] * (1 - ftol) for r in pb)
            pad = L["zhi"] * 0.001
            noise = sum(1 for r in pb if r[3] <= L["zhi"] + pad and r[2] >= L["zlo"] - pad)
            if FRESH_REQ and (not fresh or noise > NOISE_MAX):
                self.skipped.append((t, L["side"], fresh, noise))
                continue
            rq = retrace_quality(pb, L["side"])
            clean = rq["n"] == 0 or (rq["body"] >= RQ_BODY and rq["eff"] >= RQ_EFF)
            sideways, shadow = False, False
            if CLEAN_RETRACE and not clean:
                if SIDEWAYS_OK and sharp_end(self, L, i, h, l, rq):
                    sideways = True
                elif SHADOW_LOG:
                    shadow = True
                    if (self.shadow_legcount.get(L["id"], 0) >= MAX_SETUPS_PER_LEG or
                            any(not s["done"] and s["leg"] == L["id"] and s.get("shadow") for s in self.setups) or
                            any(s["t"] == t and s["side"] == L["side"] and s.get("shadow") for s in self.setups)):
                        continue
                else:
                    self.skipped.append((t, L["side"], fresh, f"{noise}, pullback not clean "
                                         f"(bodies {rq['body']:.0%}, straight {rq['eff']:.0%})"))
                    continue
            tr = trend_check(self, L, i, c)
            if TREND_RULE and not tr["ok"]:
                self.skipped.append((t, L["side"], fresh, f"{noise}, against the trend ({tr['why']})"))
                continue
            imp_bars, pb_bars = L["b"] - L["a"], i - L["b"]
            imp_move, pb_move = abs(L["B"] - L["A"]), abs(L["B"] - (l if L["side"] == "LONG" else h))
            slow = pb_bars > 0 and (pb_move / pb_bars) <= (imp_move / max(imp_bars, 1))
            if shadow:
                self.shadow_legcount[L["id"]] = self.shadow_legcount.get(L["id"], 0) + 1
            else:
                self.legcount[L["id"]] = self.legcount.get(L["id"], 0) + 1
            sid = f"{L['id']}:{t}"
            if shadow: self.shadow_ids.add(sid)
            code = ("L" if L["side"] == "LONG" else "S") + time.strftime("%d%H%M", time.gmtime(t / 1000 + 19800)) + ("" if self.tf == "30m" else "h")
            g = time.gmtime(t / 1000 + 19800)
            title = (f"{g.tm_mday} {time.strftime('%b', g)}, {time.strftime('%I:%M %p', g).lstrip('0')}, "
                     f"{'30m' if self.tf == '30m' else '1H'} {'Long' if L['side'] == 'LONG' else 'Short'}") if READABLE_NAMES else None
            dot = "🟢" if L["side"] == "LONG" else "🔴"
            label = f"{dot} {tag} {L['side']} #{code}"
            ctx = dict(self._lctx(L), entry=entry, sl=sl, tp=tp, t=t)
            s = dict(id=sid, leg=L["id"], side=L["side"], entry=entry, sl=sl, tp=tp, age=0,
                     state="pending", done=False, tp4=False, label=label, t=t,
                     A=L["A"], B=L["B"], zlo=L["zlo"], zhi=L["zhi"], code=code, title=title,
                     dot=dot, tag=tag, ctx=ctx, sweep=sweep, slow=slow, name=L["name"], fresh=fresh, noise=noise, rq=rq,
                     tr=tr, sideways=sideways, shadow=shadow)
            if shadow: self.shadow_all.append(s)
            else:   # a real alert on the same candle replaces a shadow copy of it
                dup = [x for x in self.shadow_all if x["t"] == t and x["side"] == L["side"]]
                if dup:
                    self.shadow_all = [x for x in self.shadow_all if x not in dup]
                    self.setups = [x for x in self.setups if x not in dup]
            self.setups.append(s)
            self._emit(t, f"SET:{sid}", "SETUP", setup_text(s), ctx)
        self.setups = [s for s in self.setups if not s["done"] or s["t"] > t - 50 * self.bar_ms or s.get("tstate") == "open"]


# Measured on the bot's own rules replayed on Binance BTCUSDT, 11 Oct - 21 Dec 2026 (30m + 1H), Sam 22 Dec.
# A false cross = a candle goes past the entry but does not close at least 0.05% past it.
FC = dict(since="11 Oct", setups=79, fake_setups=28, fake_void=14, fake_entered=9, fake_entered_failed=6,
          entries=42, entries_failed=23,
          dist=[(0.3, 3, 7), (1.0, 11, 16), (None, 3, 10)])   # close past entry in R: (up to, failed, of) with no false cross first


def fc_setup():
    if not FC_PROB: return ""
    p = round(FC["fake_setups"] / FC["setups"] * 100)
    return (f"🎲 False-cross chance: about {p}% ({FC['fake_setups']} of {FC['setups']} setups since {FC['since']} "
            f"had one in the first 3 candles)\n")


def fc_after_fake():
    if not FC_PROB: return ""
    return (f"\n\n🎲 After a false cross (since {FC['since']}): {FC['fake_void']} of {FC['fake_setups']} setups went void, "
            f"{FC['fake_entered']} still triggered, and {FC['fake_entered_failed']} of those {FC['fake_entered']} "
            f"hit the stop loss before 1:4.")


def fc_entry(s, c):
    if not FC_PROB: return ""
    if s.get("fakes"):
        bad, n, why = FC["fake_entered_failed"], FC["fake_entered"], "entries that came after a false cross"
    else:
        d = abs(c - s["entry"]) / max(abs(s["entry"] - s["sl"]), 1e-9)
        lo = 0
        for top, bad, n in FC["dist"]:
            if top is None or d < top: break
            lo = top
        why = (f"entries whose candle closed {lo:g}-{top:g}R past the entry" if top is not None and lo else
               f"entries whose candle closed under {top:g}R past the entry" if top is not None else
               f"entries whose candle closed over {lo:g}R past the entry")
    p = round(bad / n * 100)
    return (f"\n\n🎲 Chance this entry fails (stop loss before 1:4): about {p}%. "
            f"Since {FC['since']}, {bad} of {n} {why} hit the stop first (small sample).")


def sharp_end(e, L, i, h, l, rq):
    """Option 1 (Sam, 22 Dec, from his 19 Dec 11 PM 30m long): a long, mostly sideways pullback that ends
    in one sharp move into the zone passes the clean-pullback rule."""
    long_ = L["side"] == "LONG"
    if i - L["b"] < SW_MIN_BARS or rq["eff"] >= RQ_EFF: return False
    last3 = e.R[max(L["b"] + 1, i - 2):i + 1]
    fin = (max(r[2] for r in last3) - l) if long_ else (h - min(r[3] for r in last3))
    tot = abs(L["B"] - (l if long_ else h))
    return tot > 0 and fin / tot >= SW_LAST_SHARE


def touch_note(s):
    word = {"pending": "No candle has closed past the entry yet",
            "cancelled": "The setup was cancelled (no clean close in 3 candles)",
            "void": "The setup went void"}.get(s["state"], "")
    return (f"📌 For a stop order filled when price touched the entry {f(s['entry'])}"
            + (f". {word}, so this alert is only for that order." if word else "."))


def be_levels(s):
    """(price at 1:BE_AT, stop at +BE_TO R)."""
    d = s["entry"] - s["sl"]      # positive for longs, negative for shorts
    return s["entry"] + BE_AT * d, s["entry"] + BE_TO * d


def be_line(s):
    if not EXIT_BE: return ""
    lvl, ns = be_levels(s)
    return f"🔒 At 1:{BE_AT:g} ({f(lvl)}): move the stop to +{BE_TO:g}R ({f(ns)}), aim for 1:5\n"


def order_line(s):
    """Order-ready values for a Binance USD-M BTCUSDT stop order. Text only: the bot places no order."""
    if not ORDER_LINE: return ""
    side = "Buy / Long" if s["side"] == "LONG" else "Sell / Short"
    return (f"📲 <b>Binance order (USDⓈ-M BTCUSDT, if you want it waiting):</b>\n"
            f"{side} · Stop Market · Trigger <code>{s['entry']:.1f}</code> (Last price)\n"
            + (f"TP <code>{s['tp'][1]:.1f}</code> (1:5) · SL <code>{s['sl']:.1f}</code> · size: your choice\n"
               f"At 1:{BE_AT:g} move the SL to <code>{be_levels(s)[1]:.1f}</code> (+{BE_TO:g}R); the bot tells you when.\n"
               if EXIT_BE else
               f"TP <code>{s['tp'][0]:.1f}</code> (1:4) · SL <code>{s['sl']:.1f}</code> · size: your choice\n")
            + "It fills on a touch, not a candle close, so a false cross can trigger it. "
            "Cancel it if 3 candles pass with no entry.\n\n")


def sideways_line(s):
    if not s.get("sideways"): return ""
    return "↘️ Pullback: long and sideways, then one sharp move into the zone (allowed since 22 Dec, like your 19 Dec long)\n"


SHADOW_COLS = ["Name", "Timeframe", "Side", "Hammer time (IST)", "Entry", "Stop loss", "Target 1:4", "Target 1:5",
               "Swing from", "Swing to", "Pullback bodies", "Pullback straight", "Status", "Result (R)", "Source", "Updated (IST)"]
SHADOW_WORDS = {"pending": "waiting for entry", "active": "triggered, running", "cancelled": "cancelled, no trade",
                "void": "void, no trade", "sl": "stop loss hit", "tp4": "1:4 hit, then back to stop", "tp5": "1:5 hit",
                "be1": "closed at +1R (stop moved at 1:3)"}


def shadow_row(s, tf, src):
    st = s["state"]
    word = SHADOW_WORDS.get(st, st)
    if st == "active" and s.get("moved"): word = "running for 1:5, stop at +1R"
    if st == "active" and s.get("tp4"): word = "1:4 reached, running for 1:5" + (", stop at +1R" if s.get("moved") else "")
    res = {"tp5": 5, "be1": BE_TO, "tp4": 4, "sl": -1, "cancelled": 0, "void": 0}.get(st, "")
    g = time.gmtime(s["t"] / 1000 + 19800)
    return [s.get("title") or s["code"], "30m" if tf == "30m" else "1H", s["side"].title(),
            time.strftime("%d %b %Y %I:%M %p", g), round(s["entry"]), round(s["sl"]), round(s["tp"][0]), round(s["tp"][1]),
            round(s["A"]), round(s["B"]), f"{s['rq']['body']:.0%}", f"{s['rq']['eff']:.0%}", word, res, src,
            time.strftime("%d %b %Y %I:%M %p", time.gmtime(time.time() + 19800))]


def write_shadow(engines, src="live", path=None):
    """Merge shadow setups into the CSV that the journal's Shadow tab reads. Rows are keyed by name."""
    import csv
    path = path or SHADOW_FILE
    rows = {}
    if os.path.exists(path):
        with open(path, newline="") as fh:
            for r in list(csv.reader(fh))[1:]:
                if r: rows[(r[0], r[1])] = r
    changed = False
    for tf, e in engines:
        for s in e.shadow_all:
            new = shadow_row(s, tf, src)
            k = (new[0], new[1])
            old = rows.get(k)
            if old: new[14] = old[14]
            if old is None or old[:14] != new[:14]:
                rows[k] = new; changed = True
    if changed or not os.path.exists(path):
        def when(r):
            try: return time.mktime(time.strptime(r[3], "%d %b %Y %I:%M %p"))
            except ValueError: return 0
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh); w.writerow(SHADOW_COLS)
            for r in sorted(rows.values(), key=when): w.writerow(r)
    return changed


def trend_check(e, L, i, c):
    """Trend rule (Sam, 21 Dec, from his winning vs losing trades). A setup goes with the trend when
    the hammer closes on the trade's side of the moving average (short below, long above), or the
    swing started from a lower high (short) / higher low (long) vs the candles before it."""
    short = L["side"] == "SHORT"
    ema = e.ema[i] if i < len(e.ema) else None
    ema_ok = ema is not None and (c < ema if short else c > ema)
    prev = e.R[max(0, L["a"] - TREND_LOOK):L["a"]]
    ref = (max(r[2] for r in prev) if short else min(r[3] for r in prev)) if prev else None
    st_ok = ref is not None and (L["A"] < ref if short else L["A"] > ref)
    side = "below" if short else "above"
    word = "lower high" if short else "higher low"
    if ema_ok:
        why = f"yes, close {side} the {TREND_EMA}-candle average {f(ema)}"
    elif st_ok:
        why = f"yes, swing starts from a {word} ({f(L['A'])} vs {f(ref)})"
    else:
        why = (f"no, close not {side} the {TREND_EMA}-candle average" + (f" {f(ema)}" if ema is not None else "") +
               f" and the swing start is not a {word}")
    return dict(ok=ema_ok or st_ok or (ema is None and ref is None), why=why)


def retrace_quality(pb, side):
    """How clean the pullback before the hammer is (Sam, 16 Dec): solid bodies, moving the pullback way.
    body = average body / candle size; eff = net move / total size of the candles (1.0 = one straight push)."""
    n = len(pb)
    if n == 0: return dict(n=0, body=1.0, eff=1.0)
    up = side == "SHORT"            # a short's pullback goes up, a long's goes down
    body = sum(abs(r[4] - r[1]) / max(r[2] - r[3], 1e-9) for r in pb) / n
    net = (pb[-1][4] - pb[0][1]) * (1 if up else -1)
    path = sum(r[2] - r[3] for r in pb)
    return dict(n=n, body=round(body, 2), eff=round(net / max(path, 1e-9), 2))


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


def tname(s):
    """Readable trade name, e.g. 16 Dec, 5:30 PM, 1H Short (old code if names are off)."""
    return s.get("title") or s["code"]


def tline(s):
    if s.get("title"):
        return f"🏷 <b>{s['title']}</b>\n<i>ref {s['code']}</i>"
    return f"🆔 <code>{s['code']}</code>"


def setup_text(s, top=None):
    word = "Buy above" if s["side"] == "LONG" else "Sell below"
    sw = "low" if s["side"] == "LONG" else "high"
    return ((top + "\n\n" if top else "") +
            f"{s['dot']}{s['dot']} <b>{s['side']} SETUP · BTC {s['tag']}</b> {s['dot']}{s['dot']}\n"
            f"{tline(s)}\n\n"
            f"{when(s['t'], 'Hammer candle')}\n\n"
            f"<b>▶️ {word}: {f(s['entry'])}</b>\n\n"
            f"🛑 Stop loss: {f(s['sl'])}\n"
            f"🎯 Target 1:4: {f(s['tp'][0])}\n"
            f"🏆 Target 1:5: {f(s['tp'][1])}\n"
            f"{be_line(s)}"
            f"⏳ Entry counts only on a candle close past it, within 3 candles\n\n"
            f"{order_line(s)}"
            f"📐 Swing ({s['name']}): {f(s['A'])} → {f(s['B'])}\n"
            f"📏 38% zone: {f(s['zlo'])} - {f(s['zhi'])}\n"
            f"💧 Sweep of recent {sw}: {'yes' if s['sweep'] else 'no'}\n"
            f"🐢 Slow pullback: {'yes' if s['slow'] else 'no'}\n"
            f"✨ Fresh {sw} on the pullback: {'yes' if s.get('fresh', True) else 'no'}\n"
            f"〰️ Chop at the zone before it: {s.get('noise', 0)} candle(s)\n"
            f"🧹 Pullback candles: bodies {s.get('rq', {}).get('body', 1):.0%}, straight {s.get('rq', {}).get('eff', 1):.0%}\n"
            f"📈 With the trend: {s['tr']['why'] if s.get('tr') else 'not checked'}\n"
            f"{fc_setup()}"
            f"{sideways_line(s)}\n"
            f"❓ <b>Is this a valid setup?</b> Tell Claude <code>valid {tname(s)}</code> or "
            f"<code>not valid {tname(s)}</code> and why (e.g. retracement not visible).\n"
            f"If you trade it: <code>took {tname(s)}</code> / <code>skipped {tname(s)}</code>\n\n"
            f"<i>Alert only. No trade is placed.</i>")


# ---------------------------------------------------------------- chart
FIB_LEVELS = (0, 0.236, 0.382, 0.5, 0.618, 0.786, 1)


def chart_png(ctx, rows30, at_ms=None, after=4, source="Binance BTCUSDT perpetual"):
    """Candles with the swing, Fib levels, 38% zone and (for a setup) entry/SL/targets. PNG bytes or None."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
        from matplotlib.ticker import FuncFormatter
    except Exception as ex:
        print("chart: matplotlib missing:", ex); return None
    try:
        tf = ctx["tf"]
        rows = rows30 if tf == "30m" else to_1h(rows30)
        bar_ms = 1800000 if tf == "30m" else 3600000
        now = time.time() * 1000
        rows = [r for r in rows if r[0] + bar_ms <= now] or rows
        idx = {r[0]: k for k, r in enumerate(rows)}
        a, b = idx.get(ctx["a_t"]), idx.get(ctx["b_t"])
        if a is None or b is None: return None
        ev = len(rows) - 1 if at_ms is None else max([k for k, r in enumerate(rows) if r[0] <= at_ms] or [len(rows) - 1])
        end = min(len(rows) - 1, ev + after)
        start = max(0, a - 12)
        if end - start > 230: start = max(0, a - 3)
        R = rows[start:end + 1]
        X = lambda k: k - start
        up, dn, bg, grid, txt = "#0ecb81", "#f6465d", "#161a1e", "#2b3139", "#b7bdc6"
        fig, ax = plt.subplots(figsize=(11, 6.4), dpi=110)
        fig.patch.set_facecolor(bg); ax.set_facecolor(bg)
        w = 0.62
        for k, (t, o, h, l, c) in enumerate(R):
            col = up if c >= o else dn
            ax.vlines(k, l, h, color=col, lw=0.9, zorder=3)
            ax.add_patch(Rectangle((k - w / 2, min(o, c)), w, max(abs(c - o), (h - l) * 0.02 + 0.5),
                                   color=col, zorder=4))
        A, B, side = ctx["A"], ctx["B"], ctx["side"]
        xr = len(R) + 9
        xa, xb = X(a), X(b)
        # Fib levels from the swing start to the right edge
        for r in FIB_LEVELS:
            p = B - r * (B - A)
            key = r == 0.382
            ax.hlines(p, xa, xr - 7, color="#f0b90b" if key else "#5e6673", lw=1.6 if key else 0.8,
                      ls="-" if key or r in (0, 1) else "--", zorder=2)
            ax.text(xr - 6.6, p, f"{r:g}  {f(p)}", color="#f0b90b" if key else txt, va="center",
                    fontsize=9, fontweight="bold" if key else "normal")
        ax.add_patch(Rectangle((xa, ctx["zlo"]), xr - 7 - xa, max(ctx["zhi"] - ctx["zlo"], 1),
                               color="#f0b90b", alpha=0.22, zorder=1))
        # swing line and points
        ax.plot([xa, xb], [A, B], color="#ffffff", lw=1.2, ls=":", zorder=5)
        lo_hi = ("Swing low", "Swing high") if side == "LONG" else ("Swing high", "Swing low")
        for x, p, name, below in ((xa, A, lo_hi[0], side == "LONG"), (xb, B, lo_hi[1], side != "LONG")):
            ax.scatter([x], [p], s=40, color="#ffffff", zorder=6)
            ax.annotate(f"{name}\n{f(p)}", (x, p), xytext=(0, -26 if below else 16), textcoords="offset points",
                        ha="center", color="#ffffff", fontsize=9, fontweight="bold")
        ys = [r[3] for r in R] + [r[2] for r in R]
        if "entry" in ctx:
            xh = X(idx.get(ctx["t"], a))
            levels = [("Entry", ctx["entry"], "#1e90ff"), ("SL", ctx["sl"], dn),
                      ("1:4", ctx["tp"][0], up), ("1:5", ctx["tp"][1], up)]
            for name, p, col in levels:
                ax.hlines(p, xh, xr - 7, color=col, lw=1.3, zorder=5)
                ax.text(xh - 0.8, p, f"{name} {f(p)}", color=col, fontsize=8.5, va="center", ha="right",
                        fontweight="bold", zorder=7,
                        bbox=dict(facecolor=bg, edgecolor=col, boxstyle="round,pad=0.25", lw=0.8))
                ys.append(p)
            hl = rows[idx.get(ctx["t"], a)]
            yarrow = hl[3] if side == "LONG" else hl[2]
            ax.annotate("Hammer", (xh, yarrow), xytext=(0, -38 if side == "LONG" else 34), textcoords="offset points",
                        ha="center", color="#ffffff", fontsize=9,
                        arrowprops=dict(arrowstyle="->", color="#ffffff"))
        if at_ms is not None and (ctx.get("t") is None or X(ev) != X(idx.get(ctx.get("t"), -1))):
            ax.axvline(X(ev), color="#848e9c", lw=0.8, ls="--", zorder=1)
        ys += [B - r * (B - A) for r in FIB_LEVELS]
        lo, hi = min(ys), max(ys); pad = (hi - lo) * 0.07
        ax.set_ylim(lo - pad, hi + pad); ax.set_xlim(-1, xr)
        ax.yaxis.tick_right(); ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
        step = max(1, len(R) // 8)
        ticks = list(range(0, len(R), step))
        ax.set_xticks(ticks)
        ax.set_xticklabels([time.strftime("%d %b\n%I:%M %p", time.gmtime(R[k][0] / 1000 + 19800)) for k in ticks])
        ax.tick_params(colors=txt, labelsize=8)
        for sp in ax.spines.values(): sp.set_color(grid)
        ax.grid(color=grid, lw=0.5)
        dot = "LONG" if side == "LONG" else "SHORT"
        ax.set_title(f"BTCUSDT {'30m' if tf == '30m' else '1H'}  ·  {dot}  ·  swing {f(A)} → {f(B)}  ·  38% zone {f(ctx['zlo'])} - {f(ctx['zhi'])}",
                     color="#eaecef", fontsize=11, loc="left")
        fig.text(0.01, 0.01, f"{source} candles · times in IST · drawn by your 38% bot", color="#5e6673", fontsize=8)
        fig.tight_layout(rect=(0, 0.02, 1, 1))
        buf = io.BytesIO(); fig.savefig(buf, format="png", facecolor=bg); plt.close(fig)
        return buf.getvalue()
    except Exception as ex:
        print("chart error:", ex); return None


# ---------------------------------------------------------------- telegram + state
def tg(method, fields, photo=None):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/{method}"
    if photo is None:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode())
    else:
        bnd = uuid.uuid4().hex
        body = b""
        for k, v in fields.items():
            body += f"--{bnd}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        body += (f"--{bnd}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"chart.png\"\r\n"
                 f"Content-Type: image/png\r\n\r\n").encode() + photo + f"\r\n--{bnd}--\r\n".encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={bnd}"})
    urllib.request.urlopen(req, timeout=30).read()


def for_group(text):
    # Friends' group copy: same alert, without Sam's "valid / took CODE" questions.
    return re.sub(r"❓ <b>Is this a valid setup\?</b>.*?\n\n(?=<i>Alert only)", "", text, flags=re.S)


def send(text, png=None):
    send_to(os.environ["TELEGRAM_CHAT_ID"], text, png)
    group = os.getenv("TELEGRAM_GROUP_ID", "").strip()
    if group:
        try:
            send_to(group, for_group(text), png)
        except Exception as ex:
            print("group send failed:", ex)


def send_to(chat, text, png=None):
    if png:
        try:
            if len(plain(text)) <= 1000:
                tg("sendPhoto", {"chat_id": chat, "caption": text, "parse_mode": "HTML"}, png); return
            tg("sendPhoto", {"chat_id": chat}, png)
        except Exception as ex:
            print("photo send failed:", ex)
    try:
        tg("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"})
    except Exception as ex:
        print("html send failed, sending plain:", ex)
        tg("sendMessage", {"chat_id": chat, "text": plain(text)})


def load_state():
    try:
        with open(STATE_FILE) as fh: return json.load(fh)
    except Exception:
        return {"since": None, "sent": []}


def save_state(st):
    st["sent"] = st["sent"][-800:]
    with open(STATE_FILE, "w") as fh: json.dump(st, fh)


STATE_WORDS = {"pending": "waiting for entry", "active": "triggered, running", "cancelled": "cancelled (no entry in 3 candles)",
               "void": "void (closed past hammer low/high before entry)", "sl": "SL hit (-1R)", "tp4": "1:4 hit (+4R)", "tp5": "1:5 hit (+5R)",
               "be1": "closed at +1R (stop moved at 1:3)"}


def recap(rows30, source, hours=24):
    """Setups of the last `hours`, recalculated on the current data source, each with its chart."""
    cutoff = time.time() * 1000 - hours * 3600000
    items = []
    for tf in TFS:
        e = run_engine(tf, rows30, forming=False)
        for s in e.setups:
            if s["t"] >= cutoff: items.append(s)
        for t, sd, fr, n in e.skipped:
            if t >= cutoff: print(f"skipped {tf} {sd} {day_time(t)}: fresh={fr} chop={n}")
    items.sort(key=lambda s: s["t"])
    send(f"📋 <b>Setups of the last {hours} hours</b>\n\n"
         f"Data: {source}\n"
         + (f"{len(items)} setup(s) follow, each with its chart." if items else "No setups in this time."))
    for s in items:
        st = STATE_WORDS.get(s["state"], s["state"])
        if s["state"] == "active" and s.get("moved"): st = "running for 1:5, stop at +1R"
        text = setup_text(s).replace("<i>Alert only. No trade is placed.</i>", f"📊 <b>Now: {st}</b>")
        send(text, chart_png(s["ctx"], rows30, s["t"], after=12, source=source))


def watching(rows30, source):
    """Text of what the bot watches, plus the 30m legs to draw."""
    lines, legs = [], []
    for tf in TFS:
        e = run_engine(tf, rows30, forming=False)
        for L in e.legs(len(e.R) - 1):
            tag = "30m" if tf == "30m" else "1H"
            dot = "🟢" if L["side"] == "LONG" else "🔴"
            lines.append(f"{dot} <b>{tag} {L['side'].lower()}</b>\n"
                         f"      📐 Swing {f(L['A'])} → {f(L['B'])}\n"
                         f"      📏 38% zone <b>{f(L['zlo'])} - {f(L['zhi'])}</b>")
            if tf == "30m": legs.append(e._lctx(L))
    price = rows30[-1][4]
    d, t = day_time(time.time() * 1000)
    text = (f"✅ <b>BTC 38% bot is working</b>\n\n📅 {d}\n🕐 {t}\n💰 Price: <b>{f(price)}</b>\n"
            f"📡 Data: {source}\n\n"
            + ("<b>Watching now:</b>\n\n" + "\n\n".join(lines) if lines else "No 38% swing to watch right now."))
    return text, legs


def live():
    st = load_state()
    end = time.time() + 60 * float(os.getenv("RUN_MINUTES", 0))
    first = True
    while True:
        try:
            source, rows = fetch()
            if os.getenv("TEST_RUN") == "true":
                text, legs = watching(rows, source)
                send(text)
                for L in legs:
                    send(f"{'🟢' if L['side']=='LONG' else '🔴'} <b>30m {L['side'].lower()} swing now watched</b>\n"
                         f"📏 38% zone {f(L['zlo'])} - {f(L['zhi'])}", chart_png(L, rows, source=source))
                recap(rows, source); return
            now = time.time() * 1000
            since = max(st["since"] or 0, now - 90 * 60000)   # never send stale alerts
            sent = set(st["sent"])
            engines = []
            for tf in TFS:
                e = run_engine(tf, rows)
                engines.append((tf, e))
                for ts, key, kind, text, ctx in e.events:
                    bar_ms = e.bar_ms
                    if key in sent or ts + bar_ms < since: continue
                    send(text, chart_png(ctx, rows, ts, source=source) if ctx else None)
                    print(ist(ts), kind, key); sent.add(key); st["sent"].append(key)
            if SHADOW_LOG:
                try:
                    if write_shadow(engines): print("shadow log updated")
                except Exception as ex:
                    print("shadow log error:", ex)
            if first:
                print(plain(watching(rows, source)[0])); first = False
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
        for ts, key, kind, text, ctx in e.events:
            text = plain(text)
            print(tf, ist(ts), kind, "|", " / ".join(x for x in text.splitlines() if x)[:160] if not os.getenv("BT_FULL") else text)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "backtest":
        backtest(sys.argv[2])
    else:
        live()
