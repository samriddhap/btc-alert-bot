"""Liquidity Sweep with Fair Value Gap (LSFVG) study. Alerts only, never places trades.

Separate from the BTC 38% bot. Watches Binance BTCUSDT and XAUUSDT (gold) perpetuals on 30m.
The three checks (from the reel Sam sent, short side; longs are the mirror image):
  1. SWEEP: a candle's wick goes above an earlier swing high (buy-side liquidity, stops of
     breakout traders) and the candle CLOSES back below that high. Don't enter yet.
  2. SHIFT: within SHIFT_BARS candles a candle CLOSES below the last swing low before the
     sweep (market structure shift), without first going above the sweep high.
  3. FVG RETEST: the down move leaves a fair value gap (candle 1 low above candle 3 high).
     Setup alert goes out; entry is a sell when price comes back up into the FVG.
     SL just above the FVG (small risk), target = the sell-side liquidity below
     (the next untouched swing low), with 1:2 and 1:3 shown too.
Every switch below can be changed in lsfvg.yml (env) without touching the code.
Run modes:
  python lsfvg.py                    live loop (GitHub Actions), RUN_MINUTES long
  python lsfvg.py test               one "watching now" message + last-month backtest to Telegram
  python lsfvg.py backtest           last ~30 days for every symbol, printed (and CSVs in out/)
  python lsfvg.py backtest FILE SYM  replay a 30m CSV (ms,open,high,low,close)
Secrets: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (Sam's chat only; no friends' group copy).
"""
import html, io, json, os, re, sys, time, uuid, urllib.parse, urllib.request

E = os.getenv
SYMBOLS = [s for s in E("SYMBOLS", "BTCUSDT,XAUUSDT").split(",") if s]
SWING_LEN = int(E("SWING_LEN", 3))           # a swing high/low = highest/lowest of SWING_LEN candles each side
MSS_LEN = int(E("MSS_LEN", 2))               # smaller swings used for the structure-shift level
LIQ_LOOK = int(E("LIQ_LOOK", 96))            # how far back (candles) a swing high/low counts as liquidity (96 = 2 days)
SHIFT_BARS = int(E("SHIFT_BARS", 12))        # candles after the sweep allowed for the shift (12 = 6 hours)
FVG_MIN_PCT = float(E("FVG_MIN_PCT", 0.05))  # smallest FVG, % of price (BTC ~45 pts, gold ~$2)
RETEST_BARS = int(E("RETEST_BARS", 12))      # candles to wait for price to come back into the FVG
ENTRY_AT = E("ENTRY_AT", "edge")             # "edge" = first touch of the FVG, "mid" = middle of the FVG
SL_AT = E("SL_AT", "fvg")                    # "fvg" = above the candle that opened the FVG, "sweep" = above the sweep wick
SL_BUF_PCT = float(E("SL_BUF_PCT", 0.02))    # extra room beyond the SL level, % of price
MIN_RR = float(E("MIN_RR", 2.0))             # liquidity target must give at least this much reward:risk
RR_FALLBACK = float(E("RR_FALLBACK", 3.0))   # target when no untouched liquidity gives MIN_RR
LIMIT = int(E("LIMIT", 500))                 # candles fetched per check in live mode
POLL_SEC = int(E("POLL_SEC", 60))
STATE_FILE = E("STATE_FILE", "lsfvg_state.json")
BAR = 1800000
NAMES = {"BTCUSDT": "BTC", "XAUUSDT": "Gold"}
LONGNAMES = {"BTCUSDT": "BTC (BTCUSDT perpetual)", "XAUUSDT": "Gold (XAUUSDT perpetual)"}


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "lsfvg-alert-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def _binance(host, sym, limit):
    out, end = [], None
    while len(out) < limit:
        n = min(1500, limit - len(out))
        url = f"https://{host}/fapi/v1/klines?symbol={sym}&interval=30m&limit={n}" + (f"&endTime={end}" if end else "")
        d = get_json(url)
        rows = [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d]
        if not rows: break
        out = rows + [r for r in out if r[0] > rows[-1][0]]
        if len(rows) < n: break
        end = rows[0][0] - 1
    return out


def _okx(sym, limit):
    inst = {"BTCUSDT": "BTC-USDT-SWAP", "XAUUSDT": "XAU-USDT-SWAP"}[sym]
    d = get_json(f"https://www.okx.com/api/v5/market/candles?instId={inst}&bar=30m&limit=300")["data"]
    return sorted((int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in d)


SOURCES = [("Binance perpetual (www)", lambda s, n: _binance("www.binance.com", s, n)),
           ("Binance perpetual", lambda s, n: _binance("fapi.binance.com", s, n)),
           ("OKX perpetual", _okx)]
_SKIP = set()


def fetch(sym, limit=LIMIT):
    errs = []
    for name, fn in SOURCES:
        if (name, sym) in _SKIP: continue
        try:
            rows = fn(sym, limit)
            if len(rows) > 150:
                if errs: print(f"data {sym}: skipped", "; ".join(errs))
                return f"{name} {sym}", rows
            errs.append(f"{name}: only {len(rows)} candles")
        except Exception as e:
            errs.append(f"{name}: {e}")
            if getattr(e, "code", None) in (400, 403, 451): _SKIP.add((name, sym))
    raise RuntimeError(f"{sym}: " + "; ".join(errs))


# ---------------------------------------------------------------- formatting
def day_time(ms):
    g = time.gmtime(ms / 1000 + 19800)
    return time.strftime("%d %b %Y (%a)", g), time.strftime("%I:%M %p", g).lstrip("0") + " IST"


def short_when(ms):
    g = time.gmtime(ms / 1000 + 19800)
    return f"{g.tm_mday} {time.strftime('%b', g)}, " + time.strftime("%I:%M %p", g).lstrip("0")


def fmt(x, sym):
    return f"{x:,.0f}" if sym == "BTCUSDT" else f"{x:,.2f}"


def plain(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def tname(s):
    return f"{short_when(s['t'])}, 30m {NAMES.get(s['sym'], s['sym'])} {s['side'].title()}"


# ---------------------------------------------------------------- engine
class Engine:
    """Replays closed 30m candles of one symbol; collects setups and (ts, key, kind, text, setup) events."""

    def __init__(self, sym, cfg=None):
        self.sym = sym
        c = dict(ENTRY_AT=ENTRY_AT, SL_AT=SL_AT, MIN_RR=MIN_RR)
        c.update(cfg or {})
        self.cfg = c
        self.R = []
        self.hi_liq, self.lo_liq = [], []     # untouched swing highs / lows: [idx, price]
        self.mss_hi, self.mss_lo = [], []     # small swings (idx, price) for the shift level
        self.cands = []                       # sweeps waiting for shift / FVG
        self.setups = []
        self.events = []
        self.nofvg = 0

    def _pivots(self, i):
        R = self.R
        for n, his, los in ((SWING_LEN, self.hi_liq, self.lo_liq), (MSS_LEN, self.mss_hi, self.mss_lo)):
            j = i - n
            if j - n < 0: continue
            others = R[j - n:j] + R[j + 1:i + 1]
            if R[j][2] > max(r[2] for r in others): his.append([j, R[j][2]])
            if R[j][3] < min(r[3] for r in others): los.append([j, R[j][3]])

    def step(self, row):
        self.R.append(row)
        i = len(self.R) - 1
        self._pivots(i)
        self._sweeps(i)
        self._cands(i)
        self._track(i)

    # check 1: liquidity sweep
    def _sweeps(self, i):
        t, o, h, l, c = self.R[i]
        for side, liq in (("SHORT", self.hi_liq), ("LONG", self.lo_liq)):
            took = [lv for lv in liq if i - lv[0] <= LIQ_LOOK and lv[0] < i and
                    (h > lv[1] if side == "SHORT" else l < lv[1])]
            if not took: continue
            for lv in took: liq.remove(lv)
            key = max(took, key=lambda lv: lv[1]) if side == "SHORT" else min(took, key=lambda lv: lv[1])
            if (side == "SHORT" and c >= key[1]) or (side == "LONG" and c <= key[1]):
                continue                                 # closed beyond it: breakout, not a sweep
            mss = self.mss_lo if side == "SHORT" else self.mss_hi
            prior = [p for p in mss if p[0] + MSS_LEN <= i and p[0] < i]
            if not prior: continue
            m = prior[-1]
            if side == "SHORT" and m[1] >= c: continue   # sweep candle already closed below it
            if side == "LONG" and m[1] <= c: continue
            ext = h if side == "SHORT" else l
            self.cands.append(dict(side=side, si=i, ext=ext, level=key[1], level_i=key[0], took=len(took),
                                   mss=m[1], mss_i=m[0], ki=None))

    # check 2 (shift) and FVG
    def _cands(self, i):
        R = self.R
        t, o, h, l, c = R[i]
        keep = []
        for cd in self.cands:
            sh = cd["side"] == "SHORT"
            if i == cd["si"]:
                keep.append(cd); continue
            if cd["ki"] is None:
                if (sh and h > cd["ext"]) or (not sh and l < cd["ext"]):
                    continue                                 # sweep extreme taken out again: dropped
                if (sh and c < cd["mss"]) or (not sh and c > cd["mss"]):
                    cd["ki"] = i
                elif i - cd["si"] >= SHIFT_BARS:
                    continue
                else:
                    keep.append(cd); continue
            # shift confirmed at ki; look for the FVG of the move (middle candle between sweep+1 and ki)
            last_m = i - 1
            fv = self._fvg(cd, last_m)
            if fv:
                self._make_setup(cd, fv, i)
            elif i - cd["ki"] >= 1:
                self.nofvg += 1
            else:
                keep.append(cd)
        self.cands = keep

    def _fvg(self, cd, last_m):
        R, sh, best = self.R, cd["side"] == "SHORT", None
        for m in range(cd["si"] + 1, min(last_m, cd["ki"]) + 1):
            if m + 1 >= len(R): break
            a, b, z = R[m - 1], R[m], R[m + 1]
            if sh:
                top, bot = a[3], z[2]
                if top - bot <= b[4] * FVG_MIN_PCT / 100: continue
                if b[4] >= b[1]: continue                      # middle candle must be a down candle
            else:
                bot, top = a[2], z[3]
                if top - bot <= b[4] * FVG_MIN_PCT / 100: continue
                if b[4] <= b[1]: continue
            # not already traded back into before the alert
            later = R[m + 2:len(R)]
            if sh and any(r[2] >= bot for r in later): continue
            if not sh and any(r[3] <= top for r in later): continue
            score = b[2] - b[3]
            if best is None or score > best[3]:
                best = (m, bot, top, score)
        return best

    def _target(self, side, entry, risk, i):
        """Next untouched swing low (short) / high (long) beyond price that gives at least MIN_RR."""
        R = self.R
        if side == "SHORT":
            lowest = min(r[3] for r in R[max(0, i - 3):i + 1])
            pool = sorted((lv for lv in self.lo_liq if i - lv[0] <= LIQ_LOOK * 2 and lv[1] < lowest),
                          key=lambda lv: -lv[1])
            for lv in pool:
                if (entry - lv[1]) / risk >= self.cfg["MIN_RR"]: return lv[1], lv[0]
            return entry - RR_FALLBACK * risk, None
        highest = max(r[2] for r in R[max(0, i - 3):i + 1])
        pool = sorted((lv for lv in self.hi_liq if i - lv[0] <= LIQ_LOOK * 2 and lv[1] > highest),
                      key=lambda lv: lv[1])
        for lv in pool:
            if (lv[1] - entry) / risk >= self.cfg["MIN_RR"]: return lv[1], lv[0]
        return entry + RR_FALLBACK * risk, None

    def _make_setup(self, cd, fv, i):
        R, sym = self.R, self.sym
        m, bot, top, _ = fv
        sh = cd["side"] == "SHORT"
        mid = (bot + top) / 2
        px = R[i][4]
        buf = px * SL_BUF_PCT / 100
        if sh:
            entry = bot if self.cfg["ENTRY_AT"] == "edge" else mid
            sl = (cd["ext"] if self.cfg["SL_AT"] == "sweep" else max(R[m - 1][2], top)) + buf
        else:
            entry = top if self.cfg["ENTRY_AT"] == "edge" else mid
            sl = (cd["ext"] if self.cfg["SL_AT"] == "sweep" else min(R[m - 1][3], bot)) - buf
        risk = abs(entry - sl)
        if risk <= 0: return
        tp, tp_i = self._target(cd["side"], entry, risk, i)
        rr = abs(tp - entry) / risk
        s = dict(sym=sym, side=cd["side"], t=R[i][0], i=i, si=cd["si"], ki=cd["ki"], m=m,
                 level=cd["level"], level_i=cd["level_i"], took=cd["took"], ext=cd["ext"],
                 mss=cd["mss"], mss_i=cd["mss_i"], fvg=(bot, top), entry=entry, sl=sl, risk=risk,
                 tp=tp, tp_i=tp_i, rr=rr, r2=entry - 2 * risk if sh else entry + 2 * risk,
                 r3=entry - 3 * risk if sh else entry + 3 * risk,
                 state="pending", fill_i=None, end_i=None, hit2=False, result=None, _rows=R)
        s["key"] = f"{sym}:{s['side']}:{s['t']}"
        s["name"] = tname(s)
        self.setups.append(s)
        self.events.append((R[i][0], s["key"] + ":setup", "SETUP", setup_text(s), s))

    # after the alert: retest, then SL / target
    def _track(self, i):
        t, o, h, l, c = self.R[i]
        for s in self.setups:
            if s["state"] in ("cancelled", "void", "sl", "tp") or i <= s["i"]: continue
            sh = s["side"] == "SHORT"
            if s["state"] == "pending":
                if (sh and h >= s["entry"]) or (not sh and l <= s["entry"]):
                    s["state"], s["fill_i"] = "active", i
                    self.events.append((t, s["key"] + ":entry", "ENTRY", entry_text(s, i), s))
                    if (sh and h >= s["sl"]) or (not sh and l <= s["sl"]):
                        self._close(s, i, "sl")
                    continue
                if (sh and l <= s["tp"]) or (not sh and h >= s["tp"]):
                    self._close(s, i, "cancelled", "price reached the target without coming back to the FVG")
                elif i - s["i"] >= RETEST_BARS:
                    self._close(s, i, "cancelled", f"price did not come back to the FVG within {RETEST_BARS} candles")
                continue
            # active
            if (sh and h >= s["sl"]) or (not sh and l <= s["sl"]):
                self._close(s, i, "sl"); continue
            if not s["hit2"] and ((sh and l <= s["r2"]) or (not sh and h >= s["r2"])):
                s["hit2"] = True
                self.events.append((t, s["key"] + ":r2", "R2", hit_text(s, i, "1:2 reached", s["r2"]), s))
            if (sh and l <= s["tp"]) or (not sh and h >= s["tp"]):
                self._close(s, i, "tp")

    def _close(self, s, i, state, why=""):
        s["state"], s["end_i"] = state, i
        s["result"] = {"sl": -1.0, "tp": s["rr"]}.get(state)
        t = self.R[i][0]
        if state == "sl":
            self.events.append((t, s["key"] + ":sl", "SL", hit_text(s, i, "SL hit (-1R)", s["sl"]), s))
        elif state == "tp":
            self.events.append((t, s["key"] + ":tp", "TP", hit_text(s, i, f"TARGET hit (+{s['rr']:.1f}R)", s["tp"]), s))
        else:
            s["why"] = why
            self.events.append((t, s["key"] + ":cancel", "CANCEL", cancel_text(s, i, why), s))


def run_engine(sym, rows, forming=True, cfg=None):
    now = time.time() * 1000
    e = Engine(sym, cfg)
    for r in rows:
        if forming and r[0] + BAR > now: break       # only closed candles
        e.step(r)
    return e


# ---------------------------------------------------------------- alert texts
HEAD = "⚡ <b>LIQUIDITY SWEEP WITH FAIR VALUE GAP setup formed – trade as per this setup</b>"


def head(s):
    dot = "🔴" if s["side"] == "SHORT" else "🟢"
    return f"{dot} <b>{s['name']}</b>\n🪙 {LONGNAMES.get(s['sym'], s['sym'])}, Binance"


def setup_text(s):
    sym, sh, F = s["sym"], s["side"] == "SHORT", lambda x: fmt(x, s["sym"])
    d, tm = day_time(s["t"])
    bot, top = s["fvg"]
    liq = "buy-side liquidity (swing high)" if sh else "sell-side liquidity (swing low)"
    took = f" ({s['took']} swing {'highs' if sh else 'lows'} taken)" if s["took"] > 1 else ""
    tgt = (f"{'sell' if sh else 'buy'}-side liquidity (untouched swing {'low' if sh else 'high'})"
           if s["tp_i"] is not None else f"no untouched liquidity at 1:{MIN_RR:g}+, so 1:{RR_FALLBACK:g}")
    edge = "lower edge" if sh else "upper edge"
    ent = f"FVG {edge}" if ENTRY_AT == "edge" else "middle of the FVG"
    return (f"{HEAD}\n\n{head(s)}\n📅 Date: <b>{d}</b>\n🕐 Candle: <b>{tm}</b>\n\n"
            f"✅ <b>1. Sweep:</b> wick to {F(s['ext'])} took the {liq} at {F(s['level'])}{took}, candle closed back {'below' if sh else 'above'} it\n"
            f"✅ <b>2. Shift:</b> a candle closed {'below' if sh else 'above'} the last swing {'low' if sh else 'high'} {F(s['mss'])}\n"
            f"✅ <b>3. FVG:</b> <b>{F(bot)} - {F(top)}</b>. Now wait for price to come back into it\n\n"
            f"🎯 <b>Plan: {'SELL' if sh else 'BUY'} when price returns to the FVG</b>\n"
            f"      ▶️ Entry: <b>{F(s['entry'])}</b> ({ent})\n"
            f"      🛑 SL: <b>{F(s['sl'])}</b> (just {'above' if sh else 'below'} the {'FVG' if SL_AT == 'fvg' else 'sweep wick'})\n"
            f"      🏁 Target: <b>{F(s['tp'])}</b> = 1:{s['rr']:.1f}, {tgt}\n"
            f"      ➖ 1:2 {F(s['r2'])}   ·   1:3 {F(s['r3'])}\n"
            f"      ⏳ Cancelled if price doesn't come back within {RETEST_BARS} candles ({RETEST_BARS // 2} hours)\n\n"
            f"❓ <b>Is this a valid setup?</b>\nReply <code>valid {s['name']}</code> or <code>not valid {s['name']}</code> + why\n\n"
            f"<i>Alert only. No trade is placed.</i>")


def entry_text(s, i):
    sh, F = s["side"] == "SHORT", lambda x: fmt(x, s["sym"])
    return (f"🔔 <b>LSFVG ENTRY: price is back in the FVG</b>\n\n{head(s)}\n"
            f"🕐 {short_when(s['_rows'][i][0]) if '_rows' in s else ''}\n\n"
            f"{'SELL' if sh else 'BUY'} at <b>{F(s['entry'])}</b>\n🛑 SL {F(s['sl'])}\n🏁 Target {F(s['tp'])} (1:{s['rr']:.1f})\n\n"
            f"Reply <code>took {s['name']}</code> or <code>skipped {s['name']}</code>\n\n<i>Alert only. No trade is placed.</i>")


def hit_text(s, i, what, price):
    return (f"{'✅' if 'SL' not in what else '❌'} <b>LSFVG {what}</b>\n\n{head(s)}\n"
            f"🕐 {short_when(s['_rows'][i][0]) if '_rows' in s else ''}\n💰 Level {fmt(price, s['sym'])}\n\n"
            f"<i>Alert only. No trade is placed.</i>")


def cancel_text(s, i, why):
    return (f"⚪ <b>LSFVG setup cancelled, not a trade</b>\n\n{head(s)}\n"
            f"🕐 {short_when(s['_rows'][i][0]) if '_rows' in s else ''}\nWhy: {why}\n\n<i>Alert only.</i>")


# ---------------------------------------------------------------- chart
def chart_png(s, rows, at_i=None, after=6, source=""):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
        from matplotlib.ticker import FuncFormatter
    except Exception as ex:
        print("chart: matplotlib missing:", ex); return None
    try:
        sym, sh, F = s["sym"], s["side"] == "SHORT", lambda x: fmt(x, s["sym"])
        ev = s["i"] if at_i is None else at_i
        start = max(0, min(s["level_i"], s["mss_i"]) - 8)
        start = max(start, ev - 110)
        end = min(len(rows) - 1, ev + after)
        R = rows[start:end + 1]
        X = lambda k: k - start
        up, dn, bg, grid, txt = "#0ecb81", "#f6465d", "#161a1e", "#2b3139", "#b7bdc6"
        cyan, gold = "#22d3ee", "#f0b90b"
        fig, ax = plt.subplots(figsize=(11, 6.4), dpi=110)
        fig.patch.set_facecolor(bg); ax.set_facecolor(bg)
        w = 0.62
        for k, (t, o, h, l, c) in enumerate(R):
            col = up if c >= o else dn
            ax.vlines(k, l, h, color=col, lw=0.9, zorder=3)
            ax.add_patch(Rectangle((k - w / 2, min(o, c)), w, max(abs(c - o), (h - l) * 0.02 + 1e-9),
                                   color=col, zorder=4))
        xr = len(R) + 8
        ys = [r[3] for r in R] + [r[2] for r in R]
        lab = lambda x, y, text, col, dy: ax.annotate(text, (x, y), xytext=(0, dy), textcoords="offset points",
                                                      ha="center", color=col, fontsize=8.5, fontweight="bold", zorder=8)
        # liquidity that got swept
        xl, xs = X(max(start, s["level_i"])), X(s["si"])
        ax.hlines(s["level"], xl, xs + 2, color=gold, lw=1.4, ls="--", zorder=5)
        lab((xl + xs) / 2, s["level"], f"{'Buy' if sh else 'Sell'}-side liquidity {F(s['level'])}", gold, 6 if sh else -14)
        lab(xs, s["ext"], "1. Sweep", "#ffffff", 10 if sh else -18)
        # structure shift
        xm, xk = X(max(start, s["mss_i"])), X(s["ki"])
        ax.hlines(s["mss"], xm, xk + 1, color="#ffffff", lw=1.2, zorder=5)
        lab(xk, s["mss"], "2. Shift", "#ffffff", -16 if sh else 8)
        # FVG box
        bot, top = s["fvg"]
        ax.add_patch(Rectangle((X(s["m"]) - 1, bot), xr - 7 - (X(s["m"]) - 1), top - bot, color=cyan, alpha=0.30, zorder=2))
        ax.text(xr - 9.5, (bot + top) / 2, "3. FVG", color=cyan, fontsize=9, fontweight="bold", va="center", zorder=8)
        # plan lines
        xa = X(s["i"])
        for name, p, col in (("Entry", s["entry"], "#1e90ff"), ("SL", s["sl"], dn),
                             (f"Target 1:{s['rr']:.1f}", s["tp"], up), ("1:2", s["r2"], "#3d7a5f")):
            ax.hlines(p, xa, xr - 7, color=col, lw=1.3 if name != "1:2" else 0.9, ls="-" if name != "1:2" else ":", zorder=6)
            ax.text(xr - 6.6, p, f"{name}  {F(p)}", color=col, fontsize=8.5, va="center", fontweight="bold")
            ys.append(p)
        if s.get("tp_i") is not None and s["tp_i"] >= start:
            ax.hlines(s["tp"], X(s["tp_i"]), xa, color=up, lw=0.9, ls="--", zorder=5)
        if at_i is not None and at_i != s["i"]:
            ax.axvline(X(at_i), color="#848e9c", lw=0.8, ls="--", zorder=1)
        lo, hi = min(ys), max(ys); pad = (hi - lo) * 0.07
        ax.set_ylim(lo - pad, hi + pad); ax.set_xlim(-1, xr)
        ax.yaxis.tick_right()
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}" if sym == "BTCUSDT" else f"{v:,.1f}"))
        step = max(1, len(R) // 8)
        ticks = list(range(0, len(R), step))
        ax.set_xticks(ticks)
        ax.set_xticklabels([time.strftime("%d %b\n%I:%M %p", time.gmtime(R[k][0] / 1000 + 19800)) for k in ticks])
        ax.tick_params(colors=txt, labelsize=8)
        for sp in ax.spines.values(): sp.set_color(grid)
        ax.grid(color=grid, lw=0.5)
        ax.set_title(f"{sym}.P 30m  ·  {s['side']}  ·  Liquidity sweep + FVG  ·  {s['name']}",
                     color="#eaecef", fontsize=11, loc="left")
        fig.text(0.01, 0.01, f"{source} candles · times in IST · drawn by your LSFVG study", color="#5e6673", fontsize=8)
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


def send(text, png=None):
    chat = os.environ["TELEGRAM_CHAT_ID"]           # Sam's chat only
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


# ---------------------------------------------------------------- backtest
def stats(setups):
    trig = [s for s in setups if s["fill_i"] is not None]
    done = [s for s in trig if s["result"] is not None]
    wins = [s for s in done if s["result"] > 0]
    net = sum(s["result"] for s in done)
    two = sum(1 for s in trig if s["hit2"] or (s["result"] or 0) >= 2)
    return dict(setups=len(setups), triggered=len(trig), wins=len(wins), losses=len(done) - len(wins),
                open=len(trig) - len(done), net=net, reach2=two)


def bt_lines(sym, rows, cfg=None):
    e = run_engine(sym, rows, forming=True, cfg=cfg)
    for s in e.setups: s["_rows"] = e.R
    return e


def summary_text(per, days):
    lines = []
    for sym, (src, e) in per.items():
        st = stats(e.setups)
        lines.append(f"<b>{NAMES.get(sym, sym)}</b>: {st['setups']} setups, {st['triggered']} came back to the FVG, "
                     f"{st['wins']} hit target, {st['losses']} hit SL, {st['open']} still open, "
                     f"net <b>{st['net']:+.1f}R</b>")
    return (f"📊 <b>LSFVG backtest, last {days} days (30m)</b>\n\n" + "\n".join(lines) +
            f"\n\nRules used: entry at FVG {ENTRY_AT}, SL above the {SL_AT.upper() if SL_AT == 'fvg' else 'sweep'}, "
            f"target = liquidity at 1:{MIN_RR:g} or more (else 1:{RR_FALLBACK:g}), wait {RETEST_BARS} candles for the retest.")


def print_setups(e, src):
    for s in e.setups:
        R = e.R
        out = {"cancelled": "cancelled: " + s.get("why", ""), "void": "void", "sl": "SL -1R",
               "tp": f"TARGET +{s['rr']:.2f}R", "pending": "waiting", "active": "open"}[s["state"]]
        print(f"{s['name']:<34} sweep {fmt(s['ext'], s['sym'])} liq {fmt(s['level'], s['sym'])} "
              f"shift<{fmt(s['mss'], s['sym'])} FVG {fmt(s['fvg'][0], s['sym'])}-{fmt(s['fvg'][1], s['sym'])} "
              f"entry {fmt(s['entry'], s['sym'])} SL {fmt(s['sl'], s['sym'])} TP {fmt(s['tp'], s['sym'])} "
              f"(1:{s['rr']:.1f}) -> {out}{' [1:2 reached]' if s['hit2'] else ''}"
              + (f" filled {short_when(R[s['fill_i']][0])}" if s['fill_i'] is not None else ""))


def write_csv(e, path):
    with open(path, "w") as fh:
        fh.write("name,side,setup_time_ist,sweep,liquidity,shift,fvg_low,fvg_high,entry,sl,target,rr,state,result_r,hit_1to2,filled_ist,closed_ist\n")
        for s in e.setups:
            R = e.R
            fh.write(",".join(str(x) for x in [s["name"].replace(",", ""), s["side"], short_when(s["t"]).replace(",", ""),
                     s["ext"], s["level"], s["mss"], s["fvg"][0], s["fvg"][1], round(s["entry"], 2), round(s["sl"], 2),
                     round(s["tp"], 2), round(s["rr"], 2), s["state"], s["result"] if s["result"] is not None else "",
                     s["hit2"], short_when(R[s["fill_i"]][0]).replace(",", "") if s["fill_i"] is not None else "",
                     short_when(R[s["end_i"]][0]).replace(",", "") if s["end_i"] is not None else ""]) + "\n")


def backtest_live(days=30, send_tg=False):
    per = {}
    os.makedirs("out", exist_ok=True)
    for sym in SYMBOLS:
        try:
            src, rows = fetch(sym, limit=days * 48 + LIQ_LOOK * 2 + 20)
        except Exception as ex:
            print("data error:", ex); continue
        with open(f"out/{sym}_30m.csv", "w") as fh:
            for r in rows: fh.write(",".join(str(x) for x in r) + "\n")
        cutoff = time.time() * 1000 - days * 86400000
        e = bt_lines(sym, rows)
        e.setups = [s for s in e.setups if s["t"] >= cutoff]
        print(f"\n===== {sym} ({src}), {len(rows)} candles, {short_when(rows[0][0])} to {short_when(rows[-1][0])}")
        print_setups(e, src)
        print("stats:", stats(e.setups), "| sweeps with shift but no FVG:", e.nofvg)
        write_csv(e, f"out/{sym}_setups.csv")
        for name, cfg in (("entry mid", {"ENTRY_AT": "mid"}), ("SL above sweep", {"SL_AT": "sweep"}),
                          ("min RR 1.5", {"MIN_RR": 1.5}), ("min RR 3", {"MIN_RR": 3.0})):
            e2 = bt_lines(sym, rows, cfg)
            e2.setups = [s for s in e2.setups if s["t"] >= cutoff]
            print(f"variant {name}:", stats(e2.setups))
        per[sym] = (src, e)
    return per


def backtest_file(path, sym):
    rows = []
    with open(path) as fh:
        for line in fh:
            p = line.strip().split(",")
            try: rows.append((int(float(p[0])), float(p[1]), float(p[2]), float(p[3]), float(p[4])))
            except Exception: pass
    rows.sort()
    e = bt_lines(sym, rows)
    print_setups(e, path)
    print("stats:", stats(e.setups), "| no FVG:", e.nofvg)
    for name, cfg in (("entry mid", {"ENTRY_AT": "mid"}), ("SL above sweep", {"SL_AT": "sweep"}),
                      ("min RR 1.5", {"MIN_RR": 1.5}), ("min RR 3", {"MIN_RR": 3.0})):
        print(f"variant {name}:", stats(bt_lines(sym, rows, cfg).setups))
    return e


# ---------------------------------------------------------------- live
def test_run():
    per = backtest_live(30)
    d, tm = day_time(time.time() * 1000)
    lines = []
    for sym, (src, e) in per.items():
        lines.append(f"🪙 {LONGNAMES.get(sym, sym)}: price <b>{fmt(e.R[-1][4], sym)}</b> ({src})")
    send(f"✅ <b>LIQUIDITY SWEEP WITH FAIR VALUE GAP study is now watching</b>\n\n📅 {d}\n🕐 {tm}\n\n"
         + "\n".join(lines) +
         "\n\nThis is a separate study from your 38% bot. Every alert from it starts with "
         "\"LIQUIDITY SWEEP WITH FAIR VALUE GAP setup formed\".\n\n"
         "<b>The 3 checks</b>\n1. Sweep: wick takes a swing high/low and the candle closes back\n"
         "2. Shift: a candle closes past the last swing low/high\n3. FVG: wait for price to come back into the gap, then enter\n\n"
         f"<b>Starting settings (tell Claude to change any)</b>\n"
         f"• Swing = highest/lowest of {SWING_LEN} candles each side, liquidity counted for {LIQ_LOOK // 2} hours\n"
         f"• Shift must come within {SHIFT_BARS} candles of the sweep\n"
         f"• FVG at least {FVG_MIN_PCT:g}% of price\n"
         f"• Entry at the FVG {'edge (first touch)' if ENTRY_AT == 'edge' else 'middle'}, SL just {'above/below the FVG' if SL_AT == 'fvg' else 'past the sweep wick'}\n"
         f"• Target = next untouched liquidity at 1:{MIN_RR:g} or more, else 1:{RR_FALLBACK:g}\n"
         f"• Wait {RETEST_BARS} candles for the retest, then cancel")
    send(summary_text(per, 30))
    for sym, (src, e) in per.items():                 # latest example per symbol
        if e.setups:
            s = e.setups[-1]
            send(f"📌 <b>Latest {NAMES.get(sym, sym)} example from the backtest</b>\n\n" + setup_text(s),
                 chart_png(s, e.R, s["end_i"] if s["end_i"] is not None else None, after=14, source=src))


def live():
    st = load_state()
    end = time.time() + 60 * float(E("RUN_MINUTES", 0))
    first = True
    while True:
        now = time.time() * 1000
        since = max(st["since"] or 0, now - 90 * 60000)     # never send stale alerts
        sent = set(st["sent"])
        for sym in SYMBOLS:
            try:
                src, rows = fetch(sym)
                e = run_engine(sym, rows)
                for s in e.setups: s["_rows"] = e.R
                for ts, key, kind, text, s in e.events:
                    if key in sent or ts + BAR < since: continue
                    at = None if kind == "SETUP" else max(k for k, r in enumerate(e.R) if r[0] <= ts)
                    send(text, chart_png(s, e.R, at, source=src))
                    print(short_when(ts), sym, kind, key); sent.add(key); st["sent"].append(key)
                if first:
                    print(f"{sym}: {src}, price {fmt(rows[-1][4], sym)}, {len(rows)} candles, "
                          f"open setups: {[s['name'] for s in e.setups if s['state'] in ('pending', 'active')]}")
            except Exception as ex:
                print("error:", sym, ex)
        first = False
        st["since"] = now - 35 * 60000
        save_state(st)
        if time.time() + POLL_SEC > end: break
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["backtest"] and len(a) >= 3:
        backtest_file(a[1], a[2])
    elif a[:1] == ["backtest"]:
        backtest_live(int(E("BT_DAYS", 30)))
    elif a[:1] == ["test"] or E("TEST_RUN") == "true":
        test_run()
    else:
        live()
