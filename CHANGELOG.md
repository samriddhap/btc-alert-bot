# BTC 38% bot: change log

Newest first. Each entry says what changed and how to undo it.

## How to roll back
- Easiest: tell Claude "roll back to <commit>" (for example "roll back to 202ad5d").
- By hand on GitHub: open the repo's Commits page, open the commit you want to go back to,
  click "Browse files", open bot.py, copy it, paste it over bot.py on main and commit.
  Then on the Actions page cancel the running "BTC 38% alerts" run and press Run workflow
  with the test box unticked, so the live watch picks up the old code.
- Only the fresh high/low rule: set FRESH_REQ to 0 in alerts.yml (env) and restart the run.
- Only the close-for-void rule: set VOID_ON_CLOSE to 0 in alerts.yml (env) and restart the run.
- Only the close-swing rule ("roll back the close-swing rule"): set CLOSE_SWINGS to 0 in alerts.yml (env)
  and restart the run, or roll back to 594647f.
- Only the clean-retracement rule ("roll back the clean-retracement rule"): set CLEAN_RETRACE to 0 in
  alerts.yml (env) and restart the run, or roll back to 4f91fe1.
- Only the readable-name rule ("roll back the readable-name rule"): set READABLE_NAMES to 0 in
  alerts.yml (env) and restart the run, or roll back to c75a9c7.
- Only the trend rule ("roll back the trend rule"): set TREND_RULE to 0 in alerts.yml (env) and restart
  the run, or roll back to 7f09d47.
- Only the false-cross odds ("roll back the false-cross odds"): set FC_PROB to 0 in alerts.yml (env) and
  restart the run, or roll back to 9e12ab0.
- Only the sideways-pullback exception ("roll back the sideways exception"): set SIDEWAYS_OK to 0 in
  alerts.yml (env) and restart the run.
- Only the shadow log ("roll back the shadow log"): set SHADOW_LOG to 0 in alerts.yml (env) and restart the run.
  Both together: roll back bot.py to 46ecd4e and alerts.yml to the version before this change.
- Only the order line ("roll back the order line"): set ORDER_LINE to 0 in alerts.yml (env) and restart the run,
  or roll back bot.py to 129b202.
- Only the exit rule ("roll back the exit rule"): set EXIT_BE to 0 in alerts.yml (env) and restart the run,
  or roll back bot.py to f1f4780.
- Only the resting-order alerts ("roll back the resting-order alerts"): set TOUCH_TRACK to 0 in alerts.yml (env)
  and restart the run, or roll back bot.py to f814e24.

## 26 Dec 2026, 10:50 AM IST: alerts for a resting stop order ("roll back the resting-order alerts")
Sam took the 26 Dec, 9:30 AM, 1H Long with a conditional (stop) order resting at the hammer high, which fills on
a touch, and asked for the 1:3 "trail your stop" alert for it. Until now the 1:3 alert only ran after a clean
candle close past the entry, so a filled resting order could get no alert.
- From the first touch of the entry, the bot now also follows that position: "MOVE YOUR STOP TO +1R NOW" at 1:3,
  then "CLOSED AT +1R", "TARGET 1:5 HIT" or "STOP LOSS HIT". These alerts say they are for a stop order filled
  on the touch, and they keep going if the setup is later cancelled or voided.
- When a clean close comes, the normal alerts take over; a 1:3 alert already sent is not repeated.
- The touch candle: if it also reaches the stop, the stop counts (conservative). A moved stop counts from the next candle.
- The false-cross alert now adds that a resting stop order has likely filled.
- ENTRY CONFIRMED, the 3-candle rule and all replay statistics are unchanged (replay 11 Oct - 26 Dec: same 45 closed
  trades, +69R). For a resting order the replay is much weaker: 27 setups were touched without a clean close,
  25 of them then hit the stop and 2 closed at +1R (-23R).
- Switch: TOUCH_TRACK (on). Undo: TOUCH_TRACK=0 or roll back bot.py to f814e24.

## 22 Dec 2026, 2:10 AM IST: exit rule, stop to +1R at 1:3 ("roll back the exit rule")
Sam chose (22 Dec, twice) the exit rule from the exit study: aim for 1:5, and once price reaches 1:3 move
the stop to +1R. Before this the bot counted a trade that reached 1:4 and came back to the stop as "booked at 1:4".
- New alert "MOVE YOUR STOP TO +1R NOW" when price reaches 1:3 (text only, no order is changed). From the next
  candle the bot tracks the stop at +1R; if price comes back to it the trade closes at +1R ("CLOSED AT +1R").
- The 1:4 message now says "1:4 REACHED, still running for 1:5 with the stop at +1R". 1:5 = +5R, stop = -1R.
- Setup and entry alerts show the 1:3 level and the +1R stop; the Binance order line now uses TP = 1:5 and says
  to move the SL at 1:3.
- Same-candle rule: the stop is checked before the target, and a moved stop counts from the next candle.
- Exit study, 45 triggered trades 11 Oct - 21 Dec (from the candle after the entry close): book all at 1:4 +55R,
  hold for 1:5 +57R, half and half +59R, stop to +1R at 1:4 +63R, stop to cost at 1:3 +63R, stop to +1R at 1:3 +69R
  (23 wins, worst losing run 4, no 1:5 winner cut short). The bot's own replay with this rule: 44 closed trades,
  22 wins (16 at 1:5, 6 at +1R), +64R, 1 still open.
- Switches: EXIT_BE (on), BE_AT (3), BE_TO (1). Undo: EXIT_BE=0 or roll back bot.py to f1f4780.

## 22 Dec 2026, 1:55 AM IST: order line in setup alerts ("roll back the order line")
Sam asked (22 Dec) for an order-ready line in each setup alert, so he can leave a Binance order waiting when
he can't watch. Setup alerts (his chat and the friends' group) now show: side, Stop Market, trigger = the alert's
entry (Last price), take profit = the 1:4 target, stop loss = the alert's stop, size left to him, and a reminder
that it fills on a touch, not a candle close, and should be cancelled if 3 candles pass with no entry.
Text only: the bot places no order and has no Binance account access. Rules and levels are unchanged.
- Undo: ORDER_LINE=0 or roll back bot.py to 129b202.

## 22 Dec 2026, 1:45 AM IST: sideways-pullback exception + shadow log ("roll back the sideways exception", "roll back the shadow log")
Sam rated the 19 Dec, 11:00 PM, 30m Long valid, though the clean-retracement rule skipped it (about 9 hours
sideways, then one sharp drop into the zone; pullback bodies 46%, straight 13%). He chose (22 Dec) option 1
plus a shadow log.
- Exception: a setup whose pullback is not clean still alerts when the pullback is long (8+ candles from the
  swing end to the hammer), mostly sideways (under 25% straight) and the last 3 candles make at least half of
  the move into the zone. Its alert says "Pullback: long and sideways, then one sharp move into the zone".
  Switches: SIDEWAYS_OK, SW_MIN_BARS (8), SW_LAST_SHARE (50).
- Shadow log: every other setup the clean-retracement rule skips is still followed silently (entry, stop,
  targets) and written to shadow_log.csv. No Telegram message to Sam or the friends' group. The workflow
  commits the file at the end of each run; the journal's "Shadow trades" tab reads it. It is kept apart from
  the Summary counts, to review after a few weeks.
- Replay 11 Oct - 21 Dec (Binance spot to 8 Dec, perpetual after): real alerts 79 -> 87 setups; closed trades
  42 (19 wins, +68R) -> 45 (20 wins, +71R). The 3 added trades: 19 Dec, 11:00 PM, 30m Long -1R; 2 Nov, 3:30 AM,
  1H Long -1R; 21 Dec, 1:00 PM, 30m Short +5R. No existing alert changed. Shadow log: 22 setups, 10 closed
  trades (4 wins, +14R), 1 open; it includes the 16 Dec, 3:30 PM short Sam rated not valid.
- Undo: SIDEWAYS_OK=0 and/or SHADOW_LOG=0, or roll back bot.py to 46ecd4e.

## 22 Dec 2026, 12:45 AM IST: 46ecd4e false-cross odds ("roll back the false-cross odds")
Sam asked (22 Dec) how many false crosses the 38% setup has had, what kinds there are, and to see the
probability in every alert. Measured on the bot's own rules replayed on Binance BTCUSDT 11 Oct - 21 Dec
(30m + 1H, 79 setups). A false cross = a candle goes past the entry but does not close 0.05% past it.
- 45 false crosses in all: 38 wick-only (price poked past the entry and closed back) and 7 by a hair (closed
  past the entry by less than 0.05%). 28 of 79 setups (35%) had one in the first 3 candles.
- After a false cross: 14 of 28 setups went void, 9 still triggered, and 6 of those 9 hit the stop loss before 1:4.
- Confirmed entries: 23 of 42 hit the stop loss before 1:4 (55%). With no false cross first, by how far the entry
  candle closed past the entry: under 0.3R 3 of 7 failed, 0.3-1R 11 of 16 failed, over 1R 3 of 10 failed.
  Entries after the 3-candle window (which the bot cancels) failed 6 of 8.
- Alerts now show: the false-cross chance in setup alerts, what happened after past false crosses in
  false-cross alerts, and the measured failure chance in entry alerts. Rules and levels are unchanged.
- The numbers are fixed in the code (FC table) and should be refreshed as more trades come in.
- Undo: FC_PROB=0 or roll back to 9e12ab0.

## 21 Dec 2026, 9:30 PM IST: 3c8e070 trend rule ("roll back the trend rule")
Sam asked (21 Dec) to study the profitable trades and improve the 38% setup. Replaying the bot on
11 Oct - 21 Dec (Binance spot to 8 Dec, Binance perp from 9 Dec, 30m + 1H) showed that trades against the
trend lost: 8 of them, 1 winner, -2R in total. Sam's winners (14 Dec 8:00 AM, 16 Dec 6:00 PM and
21 Dec 12:00 PM 30m shorts) all went with the trend; he noted "the trend was right" on 14 Dec.
- New: a setup is sent only if it goes with the trend. That means the hammer closes on the trade's side of
  the 50-candle moving average of closes (short below, long above, same timeframe), OR the swing starts from a
  lower high (short) / higher low (long) compared with the 48 candles before it. Setups that fail both are
  skipped (logged in the run as "against the trend").
- Setup alerts show a line "With the trend: yes, ..." saying which test passed.
- Backtest 11 Oct - 21 Dec: 48 trades, 19 wins (40%), +62R before; 42 trades, 19 wins (45%), +68R after.
  Removed 6 losing trades and no winners. Binance perp 9-21 Dec: 13 trades +32R before, 12 trades +33R after
  (the only one removed is the 15 Dec 8:30 PM 1H long, which Sam rated partly valid and which hit its stop).
  All of Sam's reference trades are kept, including the 14 Dec 12:00 AM model short.
- Unchanged: the clean-retracement minimum (35% / 25%) and every other rule.
- Undo: TREND_RULE=0 or roll back to 7f09d47, or change TREND_EMA (candles) / TREND_LOOK (candles).

## 16 Dec 2026, 10:15 PM IST: 709f257 readable trade names ("roll back the readable-name rule")
Sam found codes like S161730h hard to read. Every setup is now named by its date, IST hammer-candle time,
timeframe and direction, e.g. "16 Dec, 5:30 PM, 1H Short". The name is the headline of every setup,
entry, cancel, void and target/stop-loss alert, in his chat and the friends' group; the old code stays
under it as "ref S161730h". The "valid / took" lines use the new name. Setups saved before this change
keep the old code headline. Engine and levels unchanged. Undo: READABLE_NAMES=0 or roll back to c75a9c7.

## 16 Dec 2026, 4:30 PM IST: 0a9abfe clean-retracement rule ("roll back the clean-retracement rule")
Sam's lesson (16 Dec, S161530, 30m short at 3:30 PM, swing 45,227 -> 43,368): not a valid setup. The pullback
up from the low was not a clean retracement: wicks on both sides, bodies not closing well, candles not
stretching up. A retracement must look clean after a trend, with no wicky, volatile candles.
- New: the candles between the swing end and the hammer must have an average body of at least 35% of the
  candle (RQ_BODY) and move at least 25% straight (net move / total candle size, RQ_EFF). A hammer right after
  the swing candle (no pullback candles) passes.
- Setup alerts now show a line "Pullback candles: bodies X%, straight Y%".
- Backtest on Binance perp 9-16 Dec, 30m + 1H: 26 setups before, 20 after. Dropped: S161530, S160630,
  S160730, L132200, the 10 Dec 11:30 PM 30m short and S131830h. Kept: S140000 (model trade), S140800 (1:5
  winner) and L152030h. S161530 measured bodies 25%, straight 25%.
- Undo: CLEAN_RETRACE=0, or loosen with RQ_BODY / RQ_EFF (percent).

## 14 Dec 2026, 7:30 PM IST: 93fd089 close-based swings ("roll back the close-swing rule")
Sam's lesson (14 Dec): swings must be drawn on candle CLOSES as well as on wicks.
- The bot now finds a second set of swings on closing prices (zigzag on closes, smallest leg 1.8%,
  env MIN_LEG_CLOSE) next to the wick swings (smallest leg 3%). Close-swing alerts say "(on closes)".
- On a close swing the 38% level is the close-based level only, and two checks are a little looser:
  hammer wick at least 1.25x its body (CLOSE_BODY_X; wick swings still need 1.5x) and the hammer may sit
  up to 0.1% under the pullback's high / over its low and still count as fresh (CLOSE_FRESH_TOL).
- Wick-swing setups are unchanged.
- Backtest, ~6 days of perp candles: 30m setups 5 -> 10, 1H setups 4 -> 10, heads-ups 23 -> 31.
  3000 candles: 30m setups 40 -> 59, 1H setups 26 -> 42.
- Undo: CLOSE_SWINGS=0, or roll back to 594647f.

### Reference example: 14 Dec 2026, 12:00 AM IST, 30m SHORT (S140000)
Sam: "a very clean, very good trade". This is the model setup to catch, long or short.
- Swing drawn on closes: high 48,628 (13 Dec 1:00 PM close) to low 47,645 (13 Dec 10:00 PM close),
  38% = 48,021. Sam's spot chart: 48,682.89 -> 47,649.01, 0.382 = 48,043.95.
- Clean pullback up to the 38% level, neat inverted hammer there (perp 00:00 candle 48,036 / 48,126 /
  47,932 / 47,967), small stop. Sell below 47,932, SL 48,126, 1:4 = 47,154, 1:5 = 46,959.
  Price later fell past both targets (low 47,101 at 7:30 AM, 46,834 by 2 PM).
- Why the old bot missed it: the wick swing was only 2.7% (rule 3%), the hammer wick was 1.3x its body
  (rule 1.5x) and the 11:30 PM candle's high was 0.08% higher. All three are now handled on close swings.
- Note: the clean close below 47,932 came on the 6th candle (3:00 AM). Under the 3-candle entry rule
  the bot sends the setup, then CANCELLED at 1:30 AM. The entry window was not changed.

## 13 Dec 2026, 4:40 PM IST: 72e04e0 + e3668e4 friends' group copy
Every alert is also posted to the Telegram group "BTC 38% Alerts" (secret TELEGRAM_GROUP_ID),
without the "Is this a valid setup? / took CODE" lines. Sam's private chat is unchanged.
No trading rule changed.
Undo: delete the TELEGRAM_GROUP_ID secret (group copy stops at the next run), or roll back to bf19486.

## 13 Dec 2026, 4:45 PM IST: 0ebbc40 void only on a candle close
Sam's rule after the 13 Dec 3:30 PM long: a waiting setup is VOID when a candle CLOSES
below the hammer low (long) or above the hammer high (short) before any clean close past
the entry. A wick through the hammer low/high that closes back no longer voids it.
- Void alert now says at what price the candle closed past the hammer low/high.
- Heads-up alerts now say "Not a trade yet": a setup with entry and SL comes only if a hammer forms.
- On past data (Nov 8 to Dec 12) void alerts went from 26 to 18; those setups kept waiting
  (most were then cancelled after 3 candles).
- Name to undo it: "roll back the close-for-void rule" = roll back to d233777, or set VOID_ON_CLOSE=0.

## 13 Dec 2026, 2:25 AM IST: d233777 fresh high / low rule
Sam's rule after S130000: a hammer counts only when it makes a FRESH extreme on the pullback.
- Short: the hammer's high must be higher than every candle since the swing low.
- Long: the hammer's low must be lower than every candle since the swing high.
- Chop: at most 3 earlier pullback candles may have traded in the 38% zone (NOISE_MAX).
- Setups failing either check are not sent (logged as "skipped" in test runs).
- Alerts now show "Fresh high/low on the pullback" and "Chop at the zone before it".
- On past data (Nov 8 to Dec 12) this dropped 113 setup lines to 67.
- Undo: roll back to 202ad5d, or set FRESH_REQ=0.

## 13 Dec 2026, 2:00 AM IST: 202ad5d clean candle close for entry
Entry alert only when a candle CLOSES at least 0.05% (CROSS_PCT) past the entry.
A wick past the entry that closes back sends "FALSE CROSS, NOT AN ENTRY".
Undo: roll back to c20ecdf.

## 13 Dec 2026, 1:58 AM IST: c20ecdf ask "valid setup?"
Every setup alert asks Sam whether it's a valid setup. Undo: roll back to eb425f0.

## 13 Dec 2026, 1:55 AM IST: eb425f0 + 0820384 date, layout, chart
Date and IST time, spaced layout, green/red markers and a Binance chart with swing,
Fib levels and 38% zone on every alert. 0820384 installs matplotlib in alerts.yml.
Undo: roll back bot.py to 9c5ecd9 (charts) and alerts.yml to 9c5ecd9.

## 13 Dec 2026, 1:24 AM IST: 6a74141, 9c5ecd9 Binance perpetual prices
Prices from Binance BTCUSDT perpetual (www address), spot then OKX as backup.
Recap of the last 24h setups on test runs. Undo: roll back to 4f6ddeb.

## 12 Dec 2026, 11:20 PM IST: 7b85c1b, 73d448f, 25dac40, 4f6ddeb always-on watch
Retuned to Sam's swings, staged alerts (heads-up, setup, trigger, targets), one job
that checks every minute and restarts itself, 3-hour backup cron.
Undo: roll back to 7e97e7c / 2d0f4e5 (original 30-minute bot).

## 7 Dec 2026: 7e97e7c, 2d0f4e5 first version
