# Higher-Low / Lower-High Swing Strategy

## Edge hypothesis

The hypothesis is that, after a confirmed pullback, a higher swing low reflects buyers
accepting progressively higher prices, while a lower swing high reflects sellers accepting
progressively lower prices. The strategy enters in the direction of that structure. It uses
only OHLC price action; it does not calculate technical indicators.

This is a testable market-structure hypothesis, not evidence of a durable edge. There is no
guarantee that the counterparty is overpaying or underselling, and a short confirmation window
can be dominated by spread, slippage, and noise. The hypothesis may stop working in choppy
markets, after a volatility/regime change, or when transaction costs exceed the follow-through.
Compare results across regimes and monitor net expectancy and drawdown.

## Rules

### Market and timeframe

- Intended for liquid forex pairs on the existing strategy's 15-minute timeframe.
- This timeframe and market scope are inherited implementation assumptions, not validated
  recommendations.
- All comparisons use candle highs and lows only.

### Pivot confirmation and entry

- `swing_left_bars` is the count of candles immediately before a candidate pivot; Hyperopt
  range is 2–50, default 8.
- `swing_right_bars` is the count of candles immediately after a candidate pivot; Hyperopt
  range is 1–20, default 5. A value of 35 is available for the left-side parameter.
- A swing high is confirmed when its high is at least as high as every left-side high and
  strictly higher than every right-side high. A swing low uses the inverse comparisons.
- The pivot is recorded only on the close of the final right-side confirmation candle. It is
  never backdated. In live use, the order is placed after that candle and normally fills at
  the next available price.
- Enter long when a newly confirmed swing low is strictly higher than the preceding confirmed
  swing low. Enter short when a newly confirmed swing high is strictly lower than the preceding
  confirmed swing high.
- If both conditions confirm on the same candle, skip entry because the structure is
  directionally ambiguous. The signal also must leave the structural stop on the correct side
  of the closing price.
- No extra pip/percentage separation threshold is applied; the comparison is strictly
  greater-than or less-than, as requested.

### Exit and sizing

- The initial long stop is the newly confirmed higher-low price; the initial short stop is the
  newly confirmed lower-high price.
- Risk-based stake sizing targets 0.5% of account equity at that stop, subject to the exchange
  and configured maximum stake. Maximum leverage is capped at 3x.
- Exit a long on a subsequent lower-high signal, and exit a short on a subsequent higher-low
  signal. No fixed profit target is set; the structural stop remains active.
- If a valid structural stop or minimum stake cannot be calculated, the strategy does not
  place the trade.

### Exposure and filters

- There are no indicator, session, volatility, or news filters.
- The strategy does not itself enforce a maximum number of correlated positions or daily /
  weekly loss limits. Those controls must be configured at the bot/account level; conservative
  validation should begin with one open position and explicit loss limits.

## Assumptions

- The new strategy follows the existing strategy's 15-minute timeframe, 0.5% risk-per-trade
  sizing convention, and 3x leverage cap.
- The structural stop is placed exactly at the confirmed pivot, without a spread or volatility
  buffer. This can cause a high stop-out rate and needs testing against the intended broker's
  execution costs.
- The example left/right parameter ranges are search bounds, not optimized or recommended
  settings.
- The strategy is not a substitute for account-level exposure controls.

## Validation plan

No backtest or profitability claim is available yet. Before live use:

1. Include the intended broker's spread, commission, slippage, and financing costs.
2. Require at least 100 trades and test more than one market regime.
3. Use out-of-sample or walk-forward evaluation; do not select parameters using the full
   evaluation period.
4. Compare net expectancy, drawdown, losing streaks, and trade count with a no-trade baseline.
5. Verify next-candle execution and structural stop placement in both backtest and paper/live
   data.

The strongest argument against the strategy is that confirmed pivots arrive late and simple
lower-high / higher-low structure may not overcome transaction costs. Reject the idea if
out-of-sample net expectancy is non-positive or drawdown exceeds the account's predeclared
tolerance.
