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
