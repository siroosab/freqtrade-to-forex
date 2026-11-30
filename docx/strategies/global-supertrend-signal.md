# Global Supertrend Signal

## Edge hypothesis

The hypothesis is that a completed higher-timeframe Supertrend direction can
identify persistent directional regimes. Waiting for a qualified zone change
may avoid some short-lived reversals, while the selected strategy is no longer
the source of entry direction.

This is a trend-following hypothesis, not a demonstrated trading edge. It has
no independently established order-flow or market-structure mechanism, and
there is no evidence that the effect cannot be arbitraged away. The code only
defines how to test the hypothesis consistently.

### Why it might not work

Supertrend is a lagging transform of price and can reverse repeatedly in
sideways markets. A higher timeframe delays both entries and exits; waiting for
a prior zone to last a minimum number of candles can further delay entries.
Spreads, financing, gaps, and execution slippage can erase a small price move.
The strongest argument against the approach is that it may simply buy late
after an up-move and sell late after a down-move, without adding information
beyond the underlying price trend.

## Rules

- **Markets:** Any pair already configured for OANDA automatic execution. The
  feature is configured independently for each pair and is off by default.
- **Indicator:** Standard Supertrend, ATR period 10 and multiplier 3. The
  auxiliary timeframe must be equal to or higher than the primary timeframe.
  Supported choices are M15, M30, H1, H4, H12, D, W, and M.
- **Candle handling:** Only completed candles are used. The auxiliary
  Supertrend direction is aligned to each completed primary candle. Missing or
  neutral direction produces no entry. No incomplete candle is used to
  anticipate a zone change.
- **Entry:** A LONG entry is eligible when the aligned direction changes from
  SHORT to LONG; a SHORT entry is eligible on the opposite change. The previous
  non-neutral zone must have lasted for at least the configured minimum number
  of completed primary candles. In signal-exit mode, the first candle of the
  opposite zone is evaluated as the exit signal; after a profitable close, the
  new direction can either enter using the existing immediate mode or start
  inverse trailing entry. No initial entry is inferred merely because the
  available history starts inside a LONG or SHORT zone.
- **Inverse trailing entry (optional):** After a qualified signal, the executor
  tracks executable OANDA quote snapshots until the configured timeout (default
  180 seconds). LONG tracks the lowest ask and triggers when ask rebounds by the
  configured distance (default 10 pips); SHORT tracks the highest bid and
  triggers when bid falls by that distance. Quotes are sampled once per
  automatic execution cycle (normally every 15 seconds), not from a streaming
  tick feed. If the threshold is not reached before timeout, the setup expires
  without an order. A changed qualified direction or settings, disabling Global
  Signal, or stopping automatic execution cancels the setup. A signal-mode
  profitable close starts tracking from the first quote after close; unlike
  immediate mode, it does not wait a full primary candle.
- **Exit — normal:** The selected strategy's existing exit-signal and ROI
  behavior remains in effect. Existing broker stop-loss and take-profit
  protection also remains in effect.
- **Exit — Global Signal:** A qualified opposite-zone transition may close an
  automated position only while OANDA reports positive unrealized P/L. A
  position that is not profitable remains subject to existing broker stops and
  trailing risk controls; the Global Signal does not force-close that loss.
  Because a reversal can first occur while a trade is losing, the profitable
  exit condition remains active while that qualified opposite zone continues.
- **Re-entry:** In immediate mode, after a close that is followed by an
  opposite Global Signal direction, entry is deferred until the following
  completed primary candle. In inverse trailing mode, a qualified direction
  starts quote tracking instead. When triggered, the entry still passes through
  the existing side, position, sizing, order-pricing, and risk gates.
- **Chart history:** In signal-exit mode, qualified reversals that occur while
  an earlier position is still open are shown as WAIT markers. They describe a
  direction signal, not an executed trade; the position remains open until its
  profitable signal exit or existing broker risk controls close it. Historical
  price returns are matched from the latest chart event backward and remain
  close-to-close estimates, not broker-reported trade P/L.
- **Sizing and protection:** Existing account risk fraction, stop-loss,
  take-profit, exposure, instrument-size, portfolio, and execution gates
  continue to apply. Global Signal changes the source of direction; it does not
  increase allowed risk or bypass those checks.
- **Exposure:** Existing per-account and per-pair exposure, trade-count,
  correlated-order, and portfolio-stop controls remain authoritative.
- **Filters:** The existing allowed-side policy still constrains entries. When
  it is `AUTO`, the Global Signal's own Supertrend direction is used rather
  than applying a second Supertrend filter. Other configured risk restrictions
  remain active.

## Costs and validation

No backtest or forward-test result is claimed here. Before using this mode with
real funds, evaluate at least 100 completed trades across multiple market
regimes, with a chronological out-of-sample or walk-forward split. Include
spread, financing, slippage, and actual execution behavior. Report net
expectancy, win/loss size, maximum drawdown, worst losing streak, and sensitivity
to nearby timeframe and zone-duration choices.

Do not treat a positive in-sample result, a high win rate, or the successful
execution of the rules as evidence of a durable edge.

## Assumptions

1. The default is disabled, with M15 primary, H1 auxiliary, a 10-candle
   minimum prior zone, normal strategy/ROI exits, and immediate entry mode.
2. The minimum-zone rule applies to Global Signal entries and signal exits.
   Existing loss-side trailing reacts to the selected Global auxiliary
   Supertrend direction using its established risk policy.
3. Global Signal exit P/L on the chart is an estimated close-to-close price
   return. It excludes spread, financing, slippage, and account-currency
   conversion.
4. Inverse entry tracking samples the executable quote returned during each
   automatic execution cycle; the usual cycle interval is 15 seconds and may
   be affected by service delays.

## Verdict

This is an objectively testable signal-generation mode, not a validated
profitable strategy or financial recommendation. Reject or disable it if
out-of-sample net expectancy after costs is not positive, nearby parameter
choices produce materially different outcomes, or drawdown exceeds the
predefined account risk limit.
