# Forex Setup

The Ubuntu installation path is non-interactive. It installs the mandatory
Python dependencies, creates the virtual environment, creates the `user_data`
directories, builds the Forex web UI, and writes a credential-free config
skeleton. Install Node.js 20.19+ or 22.12+ and npm before running the installer.

## Ubuntu

Clone the project into `~/forex_bot` and run the commands from that directory:

```bash
git clone https://github.com/siroosab/freqtrade-to-forex.git ~/forex_bot
cd ~/forex_bot
chmod +x setup.sh
./setup.sh --install-forex
```

For this private repository, HTTPS requires your GitHub username and a
Personal Access Token. Do not use your GitHub account password. Alternatively,
create an SSH key on the VPS, add its public key to GitHub, verify it with
`ssh -T git@github.com`, and clone with:

```bash
git clone git@github.com:siroosab/freqtrade-to-forex.git ~/forex_bot
```

The command does not ask for broker credentials. It leaves the config at
`user_data/config.json` and starts no network service.

## Initial installation or failed installation

Use these commands after the first clone, or when an earlier installation
stopped before `.venv` was created completely:

```bash
cd ~/forex_bot
git pull --ff-only origin stable
chmod +x setup.sh
./setup.sh --install-forex
```

This creates `.venv`, installs the dependencies, builds the web UI, and creates
the initial configuration. Do not use this path for routine updates because it
recreates the virtual environment. Use `./setup.sh --update-forex` for updates;
it also rebuilds the UI.

Start the local API after installation:

```bash
source .venv/bin/activate
python -m uvicorn freqtrade.forex.api:app --host 0.0.0.0 --port 8090
```

The API serves the production React build from the same port, so a separate
Vite process is not required on the VPS.

### Gmail SMTP email event notifications

An administrator can configure Gmail SMTP from **Settings → Email delivery
settings**. Enable 2-Step Verification for the Google account, create a
16-character App Password at
<https://myaccount.google.com/apppasswords>, then enter the recipient address,
the Gmail account used to authenticate, and the App Password. Use
**Test Gmail SMTP** to send a real test email before enabling event
notifications. The Gmail account address is also used as the sender.

Event subscriptions include automatic trade fills, automatic trade closes,
blocked or unfilled automatic trades (with the reason), automatic execution
errors, and the start and finish of scheduled automatic Hyperopt queues.
Dashboard market/limit order submissions, broker-rejected orders (with the
reason), and manually closed positions are also available. Email delivery runs
in the background so a slow email provider does not block trading operations.
The App Password is stored server-side and is never included in the settings
response. SMTP uses `smtp.gmail.com:587` with STARTTLS. Settings are saved to
`user_data/oanda/email-notifications.json` by default; set
`EMAIL_NOTIFICATION_SETTINGS_PATH` to use a different path. File permissions
are restricted to the current user on platforms that support Unix file modes.
Saving and testing settings require an authenticated administrator session.
Settings from the previous email provider are discarded and notifications are
disabled until a Gmail App Password is configured.

Open `http://SERVER_IP:8090/setup` in a browser. Choose Practice or Live and
enter the token for that environment. Account discovery uses GET requests only;
for Live it lists supported CFD (`003`) and Spread Betting (`002`) accounts.
Practice accounts whose API response omits type tags are listed as
`Practice / V20` only when both the account summary and tradable instruments
are readable. Select an account and confirm it before saving. Other accounts
cannot be selected. The token is not saved until the confirmed setup is
submitted and is never placed in the browser URL.

Live setup is restricted to an admin session. The account confirmation in the
page is stored as a server-side approval; no environment-variable gate is
required. The approval is preserved when the approved config is exported and
re-uploaded, but an uploaded config cannot grant Live approval. Saving any
account setup stops the current strategy executor so changing credentials or
environments cannot leave a previous run active.

To start the approved strategy loop directly from Setup, select **Start
automatic strategy execution immediately after saving**. The server checks
every configured pair for a current approved strategy revision, stop loss,
allowed side, maximum exposure, and a running runtime gate before it starts.
Risk controls are configured per pair. A positive pips- or percent-based stop
loss in that pair's approved Hyperopt revision is used as the default unless a
stop loss is explicitly changed in Risk controls; that per-pair setting takes
precedence. Values are never copied between instruments. Hyperopt stop losses
in unsupported modes, including money, must be replaced with a pips or percent
value in Risk controls before execution can start. The start check reports all
pair-level blockers together, and keeps the last failed-start reason visible
in Setup until the next start attempt or a later execution error replaces it.
The per-pair Supertrend timeframe selects the chart overlay only. It supports
15 minutes, 30 minutes, 1 hour, 4 hours, 12 hours, 1 day, 1 week, and 1 month;
the plotted indicator uses ATR(10) and a multiplier of 3. Its line and shaded
direction regions do not gate automatic entries or activate trailing. In
`AUTO`, either direction from the approved strategy is eligible, subject to
the other risk checks.

When **Global Signal** is enabled, it replaces the strategy entry direction
with strict local extrema of completed primary-timeframe close prices. One
configurable **Extrema order** applies to both directions and defaults to 15
(valid range 1–100): a strict local minimum creates LONG and a strict local
maximum creates SHORT. The configured order counts completed candles before
the pivot; confirmation uses one quarter as many candles after it, rounded up
(order 20 means 20 before and 5 after). A pivot is actionable only when those
later candles complete; the signal is timestamped at confirmation, not
backdated for execution. Chart markers are displayed on the historical pivot
for visual clarity; a separate confirmation marker identifies the candle that
made the pivot actionable. These are historical signal markers, not broker
fills; both expose their time and price in the chart details.
The inverse trailing entry history can recover a recent confirmed signal only
within its configured wait window. Once tracking starts, its independent
entry confirmation still uses ten valid completed M1 Supertrend candles.
The Dashboard shows the signal's age when it is under 24 hours old. Its average
time to estimated breakeven is calculated once the full 24-hour M1 observation
window is available, using the recorded entry spread plus a one-pip cost buffer
against midpoint candles. It includes completed trackers regardless of whether
the resulting order filled or was rejected, and excludes histories that did
not reach the estimate within the observation window. The estimate is persisted
by the execution worker rather than recalculated when the Dashboard loads.
The **EMA7 BLOCK** entry filter is enabled by default and can be switched off
in the Global Signal settings. When enabled, an entry is allowed only when
the confirmation candle closes above the completed daily EMA(7) Close for
LONG, or below it for SHORT; equality blocks the entry. Disabling the filter
does not change reversal exits or loss-side trailing protection.
The optional primary-timeframe momentum filter is off by default pending replay;
when enabled, new Global Signal entries require three consecutive completed
closes advancing in the proposed direction. It does not filter protective exits.
The separate per-pair loss-side trailing option is also off by default. When
enabled, a confirmed adverse Global Signal reversal after a trade opens may
request a safely tighter trailing stop while the trade is losing; it never
immediately closes the position, and the existing stop is retained when a
tighter update is unavailable or rejected. A confirmed reversal is persisted as
a pending trigger and rechecked even if later direction updates move on. Broker
requests are retried no more than three times, with a 30-second delay after an
accepted request or rejection. The monitor reports the trigger as pending until
an open-trade snapshot confirms the requested trailing distance and stop price;
if confirmation never arrives, it reports an error and leaves existing
protection in place.
Automatic order sizing uses OANDA's account pricing endpoint with
`includeHomeConversions=true` for account-home currency conversion factors;
it does not infer conversions from inverse instrument names. If OANDA does not
provide a valid factor for a required currency, the order remains blocked
rather than being sized with an estimated rate.
The Risk page's **Units** exposure mode is a per-order ceiling. Live OANDA
instrument metadata further caps each automatic order at `maximumOrderUnits`
and limits the order by the remaining `maximumPositionSize` for its direction,
using the current open position. A reported `maximumPositionSize` of `0` is
treated as no additional position-size cap, not as a zero-unit allowance.
Live additionally requires an admin session and a second browser confirmation
before the request is sent. If these checks fail, the account config remains
saved but automatic execution remains stopped; Setup displays the reason.
After a successful save, Setup stays open and confirms that the configuration
was saved and whether the executor was enabled. Its automatic-execution status
refreshes while the page is open and shows the environment, last cycle time, and
whether the background worker is still running. Dashboard results report the
approved runtime strategy's actual per-pair signal and execution outcome; the
separate strategy overview cards do not drive orders.
Unchecking the start option only saves the account configuration.

On `/risk`, the **Daily volatility stop & size preview** is read-only by itself:
it does not submit orders or change existing stops. When selected as the
account-wide policy below, its stop calculation is attached to new entries.
It uses 30 completed D1
candles (at least 15 required), Wilder ATR(14), and EMA high/low(7), with the
EMA initialized from the available daily history. For a long, the proposed
stop is below both the entry-minus-1×ATR level and EMA low; for a short it is
above both the entry-plus-1×ATR level and EMA high. It then adds a buffer equal
to the greater of the current spread and one broker-defined pip. Suggested
units are based on current account NAV, the configured `riskFraction`, and
OANDA's account-loss conversion; the preview also applies OANDA's per-order
unit maximum. Exposure, margin, liquidity, and existing-position limits may
further constrain an eventual order. The preview uses the current market price
as its entry estimate, so a different limit/fill price changes the stop risk.
In fixed-pip mode, the page displays OANDA's `pipLocation` and `pipSize` and
converts the account-wide Global Stop Loss distance into price distance for
the selected pair.
If the daily data or conversion is unavailable, no suggestion is shown.

The account-wide **Global stop loss** selector supports `Off`, `Fixed global
pip distance`, and `Daily volatility stop & size preview`. Selecting daily
volatility applies the same D1 ATR(14)/EMA high-low(7) calculation to every
new manual and automatic entry, ahead of pair-level and Hyperopt stop settings.
The stop uses the larger of current spread and one broker-defined pip as its
buffer. Existing positions are not modified; automatic sizing still uses the
configured `riskFraction`, while manual unit counts remain operator-selected.
The one-time 15-pip extension is only used for the fixed-pip mode. Existing
saved `globalStopLossEnabled` settings migrate to the corresponding fixed or
off mode.

The **High-risk entry filter** is account-wide and enabled by default. It adds
the estimated loss from current executable quotes to protective stops for open
trades, pending entry orders, and the proposed order, then compares the total
with the configured NAV cap (5% by default). Yellow indicates up to 70% of the
cap, orange is above 70% through 100%, and red is over 100%; red projected
entries are rejected for both manual and automatic orders. Missing stops,
invalid stop levels, or unavailable conversion data fail closed rather than
being treated as zero risk. The cockpit refreshes the current account status;
the actual entry check is repeated against live broker data before placement.
The **Aggregate risk filter rejected an order** email event is enabled by
default for both order types, but delivery requires Gmail SMTP notifications
to be configured and enabled. This is a pre-trade check, not a broker-side
atomic reservation: simultaneous submissions or trades opened outside this
application can still change exposure between checks.

This automated lifecycle evaluates the approved `IStrategy` on completed
OANDA candles, submits protected broker market orders, and manages its own
tagged trades using strategy exits, reversals, and the approved ROI schedule
(subject to configured Take Profit protections). It is the Forex Auto
Execution worker, not the standard `freqtrade trade` CLI exchange lifecycle.
In this project, the only account environments are Practice and Live.
OANDA requests that receive HTTP 401 with `Insufficient authorization to perform
request.` are retried up to three times after the initial attempt, with increasing
delays, before the failure is reported. Other authorization errors are not retried;
verify the selected environment, account, and token permissions if the error persists.

### Account-wide trailing stop

The worker manages every open OANDA trade in the configured account,
regardless of whether it was opened manually, by automatic execution, or
outside the dashboard. This protection is independent of Hyperopt's
`trailingStopLoss` setting; Hyperopt still applies to strategy and backtest
behavior, not to whether the account-wide manager runs.

Configure **Trailing activation offset**, **Trailing gap**, and **Trailing
distance time cycle** on `/risk`. The gap is the base trailing distance. Both must be positive;
the cycle is 15 to 4320 minutes in 15-minute increments. Defaults are 2 pips
for offset and gap, and 1440 minutes (24 hours) for the cycle. A saved legacy
`trailingTimeCycleHours` value is migrated to minutes.

Choose **Manual** or **Automatic volatility + SMA channel profile · all pairs**
in the account-wide Portfolio risk controls. Manual remains the default and
continues to use the three account-wide values above. Automatic applies to
every pair, calculating a volatility baseline from completed OANDA candles and
that instrument's pip size:

- activation offset = 1 × H1 ATR(14);
- base initial gap = 2 × M5 ATR(14), but never below OANDA's minimum trailing
  distance or above its reported maximum. The active stop distance still passes
  through the existing adaptive ATR, profit-lock, and broker-distance rules;
- time cycle = D1 ATR(14) ÷ H1 ATR(14) × 60 minutes, rounded to the nearest
  15-minute step and bounded to 15–4320 minutes.

The activation offset and base gap are then scaled using the current price's
position within the SMA channel formed by the arithmetic mean of the last six
completed H4 highs and lows. The channel position is clamped to 0–100%:

- near SMA High, a BUY/long uses a smaller scale (down to 0.5×) while a
  SELL/short uses a larger scale (up to 1.5×);
- near SMA Low, a BUY/long uses a larger scale (up to 1.5×) while a
  SELL/short uses a smaller scale (down to 0.5×);
- the scale changes linearly between those extremes and is 1× at the channel
  midpoint. The minimum and maximum broker gap limits still apply.

This directional adjustment is a heuristic, not an expected-profit forecast,
validated trading edge, or profitability guarantee. The Risk page previews the
selected pair and trade direction using a live reference quote; changing either
changes only the preview, not the account-wide mode. Automatic mode must be
saved with **Save portfolio settings**. The first successful monitor pass after
a new trade is observed, once its required completed candles are available,
snapshots the three trailing values and channel context in persistent trade
state. That snapshot is reused after restarts and does not change if the mode
is later switched back to Manual. Trades already open when Automatic is
enabled keep their current behavior. If completed candles, instrument metadata,
or a valid quote are unavailable, the manager reports the automatic-profile
error and does not silently substitute the manual values.

The Dashboard's trade monitor and **Trailing distance cycle** details use each
trade's saved profile, rather than the account's manual values. Until a new
Automatic profile is captured, the Dashboard reports that it is pending or
unavailable instead of drawing a manual cycle for that trade.

The cycle starts at the trade's broker open time. Its multiplier decreases
linearly from 1 to 0 over the configured cycle, shrinking the activation offset
and gap together. For example, halfway through a 45-minute cycle, configured
2-pip values are 1 pip; at and after cycle end they are zero. This cycle shapes
the profile; it does not close a position merely because the timer ended.

Near-peak protection may tighten a stop when OANDA's minimum trailing distance
can lock profit. If it cannot, the position remains open until the configured
cycle ends; only then may it be market-closed, and only while it is still
profitable and near its best favorable price. Before cycle end, the existing
stop remains in place.

The per-pair Supertrend selection controls the chart overlay only. Optional
per-pair loss-side trailing uses Global Signal's confirmed close extrema only
when explicitly enabled and Global Signal is active. A confirmed adverse
extremum after the trade opens can start OANDA's native trailing stop only
while executable loss is less than 50 pips. The
configured gap is adjusted by the completed M5 candles' 14-period ATR,
instrument precision, and OANDA's minimum distance. The existing fixed stop
is retained unless the new trailing level would improve its protection. The
worker checks about every 15 seconds and emits the **Global Signal trailing
direction changed** email event when its confirmed direction changes or
trailing activates, pauses, or resumes.

An existing fixed stop remains in place until an adverse reversal qualifies.
A trade with no fixed stop receives an emergency fixed stop while waiting.
If the quote is not tradeable, no protection change is submitted. The
account-wide **Global Stop Loss** fixed distance defaults to 50 pips. For trades protected by this fixed
global stop, when executable price comes within 10 pips of the original stop
and enabled Global Signal agrees with the trade or has not confirmed an
extremum yet, the stop is moved 15 pips farther from entry once per trade. The
**Global stop loss
extended** email event can be enabled in Email
delivery settings, and the dashboard marks the updated stop as **Fixed SL ·
Updated (+15 pips)**.

Dashboard **Trade monitor** labels fixed and trailing protection separately,
shows the active stop and trailing gap, and displays the latest broker-data
sync time.

### Dashboard trailing recovery

For a losing position, **Trade monitor → Close → Try trailing recovery**
records the executable-side broker price and P/L at selection, including the
broker quote timestamp. It does not start a separate timer or control the
trailing stop: all open positions use the direction-gated manager above. Its
price/P&L comparison is informational and cannot guarantee a better execution
price.

In **Dashboard → Broker positions → Trade monitor**, expand **Details** on a
position to see its trailing time multiplier beside the OANDA mid-price range
from open to now (or close). The price view marks entry, current/exit, stop, and
target when those levels are within the displayed range, and summarizes the
observed high, low, favorable/adverse move, and distance to protection levels.
The history uses a coarser candle interval for older trades; its high and low
are candle-based rather than tick-by-tick extremes. Open-trade history refreshes
once per minute while its details are expanded.

## Pair strategies and research runs

In Setup, assign each configured pair its own candle timeframe and strategy
class. Python strategy uploads accept multiple `.py` files; each is syntax
checked and must define a unique class inheriting from `IStrategy`. Files are
saved separately under `user_data/strategies`. Upload validation does not
execute arbitrary strategy code; imports and constructors are checked when the
strategy is first selected for a run.

Backtests and strategy Hyperopt can select a strategy class independently for each
pair and timeframe. Freqtrade `@informative` callbacks for the same pair are
loaded from OANDA at their declared higher timeframe and merged using
Freqtrade's causal timeframe merge. Strategy Hyperopt samples declared
Freqtrade parameters; custom strategies without optimizable parameters are
rejected. Approval, reports, and scheduled Hyperopt retain their pair, class,
and timeframe scope.

The Manual Hyperopt panel also includes a global EMA higher-timeframe condition,
enabled by default and independent of strategy source code. Choose M15, M30,
H1, or H4 and a fixed EMA `timeperiod` of 3, 5, 7, 9, 11, 13, 17, or 19, or
choose **Automatic** in Manual Hyperopt. Automatic mode tests those eight
periods in randomized order; runs with at least eight attempts evaluate every
period and select the best-performing value.

The condition calculates EMA of the higher-timeframe `high` and `low`. It
permits a long entry only when the strategy-timeframe candle's `low` is above
the higher-timeframe EMA of `high`, and a short entry only when the strategy
candle's `high` is below the higher-timeframe EMA of `low`. Higher-timeframe
candles are merged with Freqtrade's informative-pair alignment, so a candle is
used only after it has closed. The selected timeframe must be strictly higher
than the strategy timeframe. The condition is evaluated during Manual and
Scheduled Hyperopt; scheduled runs reuse the approved period. The chosen
setting is saved with the manual result and applied to Backtest and runtime
signals after approval. The expanded Hyperopt result shows the winning
timeframe and period with both entry formulas, plus the EMA settings for the
top-ranked candidates. Previously approved revisions without this setting
retain their existing behavior until they are re-approved.

Scheduled Hyperopt approval is configured in **Auto Hyperopt → Schedule**.
Successful scheduled results are automatically approved by default. Select
**Manual approval** to keep completed runs in the Hyperopt Results list until
an operator approves a specific result; failed or stopped runs are never
approved automatically.

Only the exact approved pair/strategy/timeframe revision may produce runtime
signals. The Review approval stores an active revision snapshot in
`pair_approved_revisions`, including its Hyperopt parameters. The standalone
`dry-run` command refuses to start a pair with no snapshot or if its configured
strategy/timeframe no longer matches that snapshot. Changing a pair's strategy
or timeframe in Setup invalidates its approval; approve that configuration
again before running it. `--strategy` and `--timeframe` on `dry-run` can check
the approved values but cannot override them. Hyperopt and Backtest remain
available for unapproved research.

The Hyperopt Scope panel accepts history in candles, calendar days, or an
inclusive date range. Downloading a date range selects it as the input for
Hyperopt and Backtest; their reports show the actual number of candles loaded
from that range rather than the separate candle-count default. Cached ranges
can be inspected by their covered UTC dates and cleared per pair/timeframe.
Downloaded ranges are reused when the requested interval matches the cached
coverage. Requests ending today are capped at one minute before the current UTC
time so OANDA does not reject an end timestamp that is still in the future; the
effective end is shown after the download.

Manual and scheduled Hyperopt expose a CPU worker-process setting. The worker
limit respects CPUs available to the server (including container CPU limits)
and reserves one CPU for live trading and the UI whenever more than one is
available. A single-CPU server can still use one worker. Each process evaluates
separate candidates, and the live trading loop remains event-driven and is not
made multi-process by this setting.

Inspect the currently selected pair settings and approval state without broker
credentials:

```bash
python -m freqtrade.forex show-timeframes
python -m freqtrade.forex show-timeframes --pair EUR/USD
```

`ForexEmaStrategy` demonstrates a four-hour helper EMA. Its `@informative("4h")`
callback computes and merges the closed-candle EMA for Hyperopt and Backtest.
During live-price `dry-run` only, it also requests the forming four-hour candle
and recalculates the EMA for the latest base-timeframe row as
`alpha * current_close + (1 - alpha) * previous_ema`, with
`alpha = 2 / (period + 1)`. Historical candles and prior rows are unchanged;
the 4h EMA is used as a trend filter for entries. This strategy's declared
four-hour informative timeframe must be equal to or higher than its selected
base timeframe, so selecting a base timeframe above 4h is rejected by the
strategy loader.

## Forex CLI backtest and Hyperopt

The standalone Forex CLI uses OANDA's read-only market-data endpoints for
downloads, strategy backtests, and strategy-parameter Hyperopt. It reads
credentials from the saved Forex config or the `OANDA_TOKEN` and
`OANDA_ACCOUNT_ID` environment variables. Data is cached by pair, timeframe,
and requested range/count in `user_data/data/oanda/candles.json` by default.
A cache miss downloads data as part of the backtest or Hyperopt command;
`--refresh-data` replaces a cache entry with newly fetched candles.
The API and Hyperopt page use the same default cache path; set
`OANDA_CANDLE_CACHE_PATH` to override it.

```bash
python -m freqtrade.forex download-data --pair EUR/USD --timeframe 5m --count 5000
python -m freqtrade.forex hyperopt --pair EUR/USD --timeframe 5m --count 5000 --epochs 90 --strategy ForexEmaStrategy
python -m freqtrade.forex backtest --pair EUR/USD --timeframe 5m --count 5000 --strategy ForexEmaStrategy
python -m freqtrade.forex cache-clear --pair EUR/USD --timeframe 5m
```

Hyperopt prints progress for each candidate and a ranked final table. It
optimizes the declared Freqtrade strategy parameters and its `minimal_roi`
schedule using a held-out validation segment. Reports are saved under
`user_data/hyperopt_results/` by default; use `--results-dir` to choose another
directory. Backtest runs the selected strategy against the requested candle
window and reports trade, drawdown, and cost summaries.

Use `--strategy <ClassName>` to load a custom class from
`user_data/strategies`; classes in another directory can be discovered by
setting `FOREX_STRATEGIES_DIR` to that folder. The built-in EMA strategy can
also be selected with `--strategy ema`. To bypass and replace cached candles,
add `--refresh-data`. `cache-clear` accepts optional `--pair` and `--timeframe`
filters; without them, it clears the entire candle cache.

The built-in `ForexHybridStrategy` combines Forex Master band-reversal entries
with chained-EMA direction filters and exits on either the opposite band or an
EMA bias reversal. It is an experimental 15-minute strategy: its default ROI
schedule is disabled and its stoploss is 2%, so validate and tune risk settings
for the selected pair, spread, and leverage before live use.

The non-interactive config-only step can also be rerun safely:

```bash
./setup.sh --config
```

If `user_data/config.json` already exists, it is preserved. To inspect the
available commands:

```bash
./setup.sh --help
```

## Updating an existing installation

When the installation is already complete and you only need the latest project
changes, run this from `~/forex_bot` while the virtual environment is not
active:

```bash
cd ~/forex_bot
./setup.sh --update-forex
```

The command fast-forwards the `stable` branch, updates Python dependencies, and
refreshes the editable installation. It does not recreate `.venv` and it
preserves `user_data/config.json`. Commit or stash local changes before running
the update. Restart the user systemd service after the update if it is running:

```bash
systemctl --user restart freqtrade-forex
```
