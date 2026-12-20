# LSFVG study (Liquidity Sweep with Fair Value Gap): change log

Separate from the BTC 38% bot (bot.py / alerts.yml are not touched by this study).
Files: lsfvg.py, .github/workflows/lsfvg.yml. Alerts go to Sam's Telegram chat only.
Newest first. Each entry says what changed and how to undo it.

## How to roll back
- Tell Claude "roll back LSFVG to <commit>" or use a rollback name below.
- Any starting setting can be changed without code: edit the env block in lsfvg.yml
  (e.g. ENTRY_AT: "mid") and restart the "LSFVG alerts" run.
- To stop the study: on the Actions page open "LSFVG alerts", cancel the running run and
  disable the workflow (the 38% bot keeps running).

## 20 Dec 2026: first version ("LSFVG v1")
Rules from the reel Sam sent (@forextradingbywaleed), 30m, BTCUSDT + XAUUSDT perpetual (Binance):
1. Sweep: wick takes an untouched swing high (short) / low (long) of the last LIQ_LOOK candles,
   candle closes back inside. Not an entry.
2. Shift: within SHIFT_BARS candles a candle closes past the last small swing low (short) /
   high (long) from before the sweep, without first breaking the sweep wick.
3. FVG: the move leaves a fair value gap (3-candle imbalance) of at least FVG_MIN_PCT.
   Setup alert goes out; entry when price comes back into the FVG (within RETEST_BARS).
   SL just past the candle that opened the FVG; target = next untouched opposite liquidity
   giving at least MIN_RR, else RR_FALLBACK. 1:2 and 1:3 shown too.
Starting settings (named switches, env in lsfvg.yml):
SWING_LEN=3, MSS_LEN=2, LIQ_LOOK=96 (2 days), SHIFT_BARS=12, FVG_MIN_PCT=0.05,
RETEST_BARS=12, ENTRY_AT=edge, SL_AT=fvg, SL_BUF_PCT=0.02, MIN_RR=2, RR_FALLBACK=3.
Alerts: setup (opens with "LIQUIDITY SWEEP WITH FAIR VALUE GAP setup formed – trade as per this setup"),
entry (price back in the FVG), cancelled, 1:2 reached, target hit, SL hit. Each with a chart.
