# Global Signal Regime Filter — Research Proposal

**Status:** Superseded by the D1 EMA(7) high/low position filter in [Global Supertrend Signal](./global-supertrend-signal.md); the historical regime-gate proposal below is no longer the active implementation.
**Prepared:** 2026-12-04

## Edge hypothesis

Global Signal currently uses the direction of a completed Supertrend on its
configured auxiliary timeframe and aligns that direction to the primary
timeframe. For an M15 primary timeframe and H1 auxiliary timeframe, the H1
Supertrend direction is sampled on M15 closes. A temporary H1 direction flip
during a pullback can therefore create a SHORT transition even when a slower
market regime remains upward.

The testable hypothesis is that requiring agreement with a separately
calculated, slower regime will reduce counter-trend entries during ordinary
pullbacks. A higher-timeframe filter is not expected to predict turns; it
trades earlier reversal entries for fewer entries against the established
regime. The mechanism is timescale separation: smaller counter-swings often
fail to change the slower regime, while a sustained move has more opportunity
to do so.

This is a filtering hypothesis, not a proven market edge. In a strong trend,
continuation after pullbacks may be preferable to fading the pullback. In
sideways markets, a directional regime may be unclear and the filter should
prefer no trade over treating every oscillation as a new trend.

### Why it might not work

The slower indicator is also a lagging transform of price. It can filter out
valid early reversals and allow entries only after much of a new move has
already occurred. A higher-timeframe regime may itself whipsaw in ranges.
Supertrend, ADX/DMI, ATR buffers, moving averages, and price structure are
derived from the same OHLC data; stacking them does not create independent
evidence automatically. More conditions and parameter searches can overfit.
Spread, slippage, financing, and execution delay may outweigh any reduction in
bad signals.

## What the current rules actually do

- The auxiliary timeframe remains the source of Global Signal transitions.
  A separate, slower Supertrend regime is now an entry permission check. The
  default for the usual M15/H1 setup is H4; the setting can be switched Off
  or to a slower supported timeframe.
- The primary timeframe is the clock at which aligned directions are sampled
  for Global Signal transitions. Thus “Global Signal · M15” does not, by
  itself, mean the Supertrend direction was calculated from M15 candles.
- `Minimum prior-zone candles` counts candles in the direction that existed
  **before** a transition. It can reject a reversal shortly after a previous
  flip, but it does not require the newly flipped direction to persist before
  a signal is emitted. A long-established LONG zone can satisfy this test and
  still be followed by a SHORT signal on the first newly observed SHORT
  candle.
- Inverse trailing is an entry-timing confirmation after a direction signal:
  it tracks one-minute extremes and requires a volatility-sized retracement
  plus a one-minute structure break. It can improve the entry location; it
  does not establish that the broader trend has reversed.
- A new entry requires the completed regime direction to agree with the
  Global Signal direction both at the transition and when the entry is
  evaluated. A conflicting transition is discarded, not queued. If the regime
  turns against an active inverse-trailing setup, tracking is cancelled. This
  combines H4-scale direction permission with M1-scale entry timing; Inverse
  trailing alone does not provide the regime check.
- Existing broker stops, take-profits, and signal-exit behavior are not
  blocked by the regime gate. The gate controls new entries only.
- Historical chart entry markers are simulated Global Signal markers, not
  evidence of an OANDA fill. Their historical entry timing is not a replay of
  the live inverse-trailing execution. A marker near a local low should be
  checked against the actual trade record before concluding an order filled
  there.
- The H1 LONG shown in the screenshot's current-candle tooltip describes that
  candle, not necessarily the H1 direction at the earlier SELL marker. The
  screenshot alone cannot establish what the auxiliary direction was at the
  marker time.

## Candidate rules to compare

### Implemented first candidate: independent higher-timeframe regime gate

For the reported M15/H1 setup, calculate the existing Supertrend (ATR 10,
multiplier 3) independently on completed H4 candles and use it as a regime
permission, while retaining the existing H1 Supertrend as the Global Signal
direction source. This is now configurable in Risk > Global Signal.

- If the latest completed selected regime is LONG, accept only LONG Global
  Signal transitions; reject SHORT transitions as counter-regime.
- If the latest completed selected regime is SHORT, accept only SHORT
  transitions.
- If the selected regime is NEUTRAL, unavailable, or not yet warmed up, do not
  open a new Global Signal position.
- Do not queue a rejected signal. A later entry requires a fresh qualified
  Global Signal transition after the regime agrees; this avoids entering on a
  stale reversal signal.
- Apply this permission to new entries and to keep an inverse-trailing setup
  from executing after its regime approval is lost. Preserve Global Signal
  profit exits, broker protection, and account risk controls independently.
- Evaluate only completed regime candles, without lookahead. Keep position
  sizing and inverse-trailing entry rules unchanged.

H4 is the default for an M15/H1 setup, not a universal optimum. The strongest
expected benefit is blocking a SHORT during a still-bullish H4 regime; the
principal cost is that a genuine reversal can be recognized late. Test H4
against one slower alternative such as D1, without selecting per-pair settings
from the same test period.

### Simpler alternative: persistence of the new direction

Keep the existing H1 signal source, but require the opposite Supertrend
direction to appear on two consecutive completed H1 candles before declaring
a new transition. This directly filters one-bar flips, but it does not
distinguish a longer pullback from a true reversal if the pullback persists
for two hours.

### Optional confirmation experiment: break of recent structure

For a counter-regime reversal only, require a completed candle on the regime
timeframe to close beyond a previously confirmed swing low (for a SHORT) or
swing high (for a LONG), with a volatility-normalized buffer. ATR(14) can
express that buffer consistently across pairs; a small candidate grid such
as 0, 0.25, and 0.5 ATR is for out-of-sample comparison, not a recommendation
that any one value is profitable. Confirmed swings must use a fixed,
non-repainting right-side confirmation delay.

This is more interpretable than adding several oscillators, but it will delay
signals and its swing and buffer lengths can be overfit. Do not combine this
with multiple other new filters in the first experiment.

### ADX/DMI: optional regime diagnostic, not the first implementation

ADX measures trend strength, not direction; +DI versus -DI supplies the
directional comparison. A possible test is to allow a counter-regime
reversal only when the opposing DI leads and ADX is above a threshold and
rising. The commonly cited 20/25 levels are heuristics, not validated values
for this pair or intraday FX. ADX is smoothed and lagging, so this may confirm
late. Test it as a separate ablation rather than stacking it into the first
candidate.

## Proposed test rules

- **Market and timeframe:** Use the exact configured OANDA pair set; first
  reproduce the reported USD/CHF M15-primary, H1-signal example with an H4
  regime candidate. Include other liquid pairs and multiple market regimes
  before generalizing.
- **Signal:** Keep the existing ATR(10) × 3 Supertrend calculations and
  prior-zone duration rule unchanged in the baseline and initial candidate.
  Add only the independent completed-H4 directional permission described
  above.
- **Entry:** Evaluate on the close of a completed primary candle. If the
  signal direction conflicts with the latest completed regime, reject it
  without queuing. For an allowed signal, leave the current Immediate or
  Inverse trailing execution mode unchanged.
- **Exit:** Keep existing normal strategy/ROI and Global Signal signal-exit
  modes unchanged. The regime gate applies to new entries only; broker
  protection and account risk controls remain active.
- **Sizing and exposure:** Keep current approved risk sizing, stop-loss,
  take-profit, exposure, correlated-position, and account-wide limits
  unchanged so the experiment isolates signal quality.
- **Costs:** Include historical spread where available, realistic slippage,
  financing, and actual OANDA execution behavior. Do not use close-to-close
  chart returns as a substitute for filled-trade net P/L.
- **No lookahead:** Construct regime candles only from data available at the
  decision timestamp. Confirm that appending future candles cannot change
  earlier signal or regime decisions.

## Validation and decision criteria

Compare at least these versions with identical sizing, exits, and costs:

1. Existing Global Signal baseline.
2. Two-closed-H1-candle persistence.
3. Independent H4 regime gate (recommended first candidate).
4. Only if the H4 gate is promising, a separate structure-break confirmation
   ablation.

Use chronological out-of-sample or walk-forward periods across more than one
regime and pair. Target at least 100 completed trades for a useful evaluation;
if a strict filter produces too few trades, report the low sample and do not
claim validation. Track net expectancy per trade after costs, total net P/L,
maximum drawdown, worst losing streak, trade count, average win/loss, missed
profitable reversals, counter-regime entries avoided, and execution delay.
Check whether nearby H4/D1 or confirmation choices produce similar outcomes;
strong dependence on one exact parameter is a warning.

Adopt a filter only if out-of-sample net expectancy improves or drawdown
meaningfully improves without unacceptable missed trend reversals, costs, or
trade starvation. Reject it if net expectancy after costs is non-positive,
drawdown breaches the predefined account limit, or results collapse in a
different regime.

The strongest argument against the proposal is that it may simply delay
trades until a lagging indicator agrees, reducing false entries while also
missing much of the profitable move. No backtest of the attached USD/CHF
example or of the implemented regime gate has been run, so no performance
improvement is claimed. Focused automated tests cover regime disagreement,
fail-closed behavior, and cancellation of an active inverse-trailing setup
when the regime changes; those tests establish code behavior, not profitability.

## Assumptions

1. The screenshot's M15 label is the primary transition clock and its H1
   setting supplies the Supertrend direction; the image's current H1 LONG
   tooltip is not assumed to be the H1 direction at the earlier SELL marker.
2. The default is the first slower timeframe in the configured H4, H12, D, W,
   M fallback order (H4 for the default H1 auxiliary; H12 for an H4
   auxiliary); if none is slower, the filter defaults to Off. This order is a
   usability choice, not a claim that H4 or any other setting is optimal or
   profitable.
3. A conflicting, neutral, or unavailable regime rejects the new entry without
   queuing it; an active inverse-trailing setup is cancelled if approval is
   lost.
4. Inverse trailing remains a separate local M1 entry-timing confirmation.
5. One chart example is not enough to classify a historical flip as noise or
   establish a trading edge.

## References

- TradingView, [Supertrend: definition, calculation, and limitations](https://www.tradingview.com/support/solutions/43000634738-supertrend/). Describes Supertrend as ATR-based and notes false signals can occur.
- StockCharts ChartSchool, [Average Directional Index (ADX)](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/average-directional-index-adx.md). Distinguishes ADX trend strength from +DI/-DI direction and notes lag and instrument-specific sensitivity.
- StockCharts ChartSchool, [Average True Range (ATR)](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/average-true-range-atr.md). Defines ATR as volatility, not direction.
- StockCharts ChartSchool, [Kaufman's Adaptive Moving Average (KAMA)](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/kaufmans-adaptive-moving-average-kama.md). Describes noise adaptation and price/time filters for reducing moving-average whipsaws; this is a possible alternative, not a validated recommendation for this FX setup.
- Repository implementation notes: `freqtrade/forex/global_signal.py`, `freqtrade/forex/supertrend_filter.py`, `freqtrade/forex/auto_execution.py`, and `docx/strategies/global-supertrend-signal.md`.
