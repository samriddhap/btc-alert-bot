# 5 EMA study (Bitcoin): change log

Separate from the BTC 38% bot (bot.py / alerts.yml) and the LSFVG study (lsfvg.py / lsfvg.yml);
neither is touched. Files: ema5.py, .github/workflows/ema5.yml. Alerts go to one private chat only.
Newest first. Each entry says what changed and how to undo it.

## How to roll back or change it
- Any setting can be changed without code: edit the env block in ema5.yml, then restart the live run.
- To stop the study: on the Actions page open "5 EMA alerts (BTC)", cancel the running run and disable
  the workflow. The other two keep running.

## 30 Dec 2026: sells at the top only ("5 EMA v2")
Asked for: a message only when there is a sell at the top; the alerts came far too often.
- SCOPE=top (was "shift"): only 5-minute sells, and only when the highest price of the last TOP_HOURS=24 hours
  was made by the alert candles themselves, or at most TOP_NEAR=3 candles before the first of them.
  No buys, and no sells in the middle of a range. The entry, stop loss, 1:3 target and 4-a-day limit are unchanged.
- One setup message per top. When the alert candle moves up, that same message is updated without a new
  notification. Then one message at entry and one at TP or SL.
- A trade already sent by v1 is still followed to its result.
Replay, 365 days to 30 Dec 2026 (before = v1, after = v2):
- Notifications a day: 13.4 before, 4.3 after. Trades a day: 4.0 before, 1.5 after; no trade on 172 of the 365 days.
- Trades 564, wins 133, losses 431 (23.6% wins; 1:3 needs 25% to break even). Total -32R before fees
  (v1: +150R), about -420R after fees. Worst losing run 45. In a steady rise the "top" keeps moving up,
  so up to 4 losing sells can come in one day (23 and 24 Dec).
- TOP_HOURS=48: 2.8 notifications a day, -31R before fees. TOP_HOURS=72: 2.0 a day, +1R before, -135R after.
- A smallest stop makes the top rule worse (MIN_SL_PCT=0.3: -79R before fees).
Name to undo it: "roll back the 5 EMA top rule" = SCOPE: "shift" in ema5.yml.

## 30 Dec 2026: first version ("5 EMA v1")
From the video "5 EMA The only Trading Strategy You Need" (POWER OF STOCKS):
1. 5 EMA on the close. Sells on the 5-minute chart, buys on the 15-minute chart.
2. Alert candle: closes completely above the EMA for a sell (no body or wick touching), completely below for a buy.
3. Entry: break of the alert candle's low (sell) / high (buy), from the next candle onwards. If it is not
   broken and the next candle is also completely clear of the EMA, that one becomes the alert candle.
4. Stop loss: the other end of the alert candle. Target 1:3.
5. At most 4 trades a day, one at a time, no opposite trade while one runs.
6. Range shift: after a swing low breaks, 5-minute sells on the pullback; after a swing high breaks,
   15-minute buys on the pullback (his "full size" trades).
Filled in, as named settings:
- SCOPE=shift: only the range-shift trades are sent. "all" sends every 5 EMA trade.
- SHIFT_TF=15, SHIFT_SWING=5: a swing is the extreme of 5 candles on each side, 15-minute chart,
  broken by a candle close.
- DAY_START=9: the 4-a-day count starts again at 9 AM IST.
- HOLD=0: an alert candle stays valid until it is broken or replaced.
- MIN_SL_PCT=0: no smallest stop size, as in the video.
- Daily-chart gaps (his other "full size" case) are not used: the perpetual trades nonstop.
Messages: setup (with chart), entry, TP hit, SL hit. No hello, cancel or backtest messages.
Replay, 365 days to 30 Dec 2026, Binance BTCUSDT perpetual, 1-minute candles:
- 1,442 trades, 398 wins, 1,044 losses (27.6% wins), +150R before fees, worst losing run 19.
- After Binance fees (0.05% a side) it loses heavily: the usual stop is only 0.11% from entry, so
  fees cost about 0.9R on a typical trade, while the average trade made 0.1R.
- With MIN_SL_PCT=0.3: 399 trades, +45R before fees, -55R after.
Name to undo: "stop the 5 EMA study".
