# Multi-timeframe (MTF) top-down filter

The filter replaces the old EMA-band and ATR-ZigZag higher-timeframe conditions. You choose only the entry timeframe (Micro); Meso and Macro are derived automatically.

## Timeframe mapping

| Entry (Micro) | Meso (zone) | Macro (trend) |
|---|---|---|
| M5 | M15 | H1 |
| M15 | H1 | H4 |
| M30 | H2 | D1 |
| H1 | H4 | D1 |
| H2 | H4 | D1 |
| H4 | D1 | W1 |

M1, D1, W1 and ladder-external timeframes (H6, H8, H12, MN1) are rejected while the filter is on. Code: `freqtrade/forex/mtf/timeframes.py` (`get_timeframes`).

## Layers

- **Macro** — state machine scored in [-4, +4] (price vs EMA50, EMA50 vs EMA200, EMA200 slope in ATR units, HH/HL vs LH/LL) with hysteresis (enter/exit thresholds), a cooldown after each state change, and no direct +1 to -1 flip (always through TRANSITION). States: STRONG_TREND, WEAKENING_TREND, TRANSITION, CONFIRMED_REVERSAL. Entries are blocked in TRANSITION and against the trend direction.
- **Meso** — price must be within `zoneAtr` ATR(14) of EMA(50), a confirmed swing, or the previous day/week high/low.
- **Micro** — pluggable trigger (structure break, engulfing, pin bar) in the Macro direction.

## No lookahead

Higher timeframes are resampled from the entry candles (`label='left'`, `closed='left'`), shifted by one closed candle and forward-filled. Swings use a fixed confirmation delay; no ZigZag. `tests/forex/test_mtf_filter.py` truncates the data and asserts earlier signals are unchanged.

## Options

Macro/Meso ablation switches, zone distance, session (London/NY overlap, London, New York; UTC), ADX regime filter, enter/exit thresholds and cooldown. Backtests report results per Macro state.

## Known gaps

Per-state risk multipliers, the max-spread filter, correlated-pair risk cap and the swing-based stop are implemented in the module but not yet applied to live position sizing/stops. Older approvals without `mtfFilter` run with the filter off.
