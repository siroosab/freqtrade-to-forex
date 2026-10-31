import numpy as np
import pandas as pd

from freqtrade.forex.strategy_execution import load_strategy


def _frame() -> pd.DataFrame:
    rng = np.random.default_rng(1)
    n = 900
    trend = np.concatenate(
        [np.linspace(0, 6, 300), np.linspace(6, -2, 300), np.full(300, -2.0)]
    )
    close = 100 + trend + np.sin(np.arange(n) / 4) * 0.4 + rng.normal(0, 0.05, n)
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=n, freq="15min", tz="UTC"),
            "open": close,
            "high": close + 0.2,
            "low": close - 0.2,
            "close": close,
            "volume": 1.0,
        }
    )


def test_channel_strategy_builds_parallel_channels_and_signals() -> None:
    strategy = load_strategy("ForexChannelStrategy", "15m", "EUR/USD")
    df = strategy.populate_indicators(_frame(), {"pair": "EUR/USD"})
    df = strategy.populate_entry_trend(df, {"pair": "EUR/USD"})
    df = strategy.populate_exit_trend(df, {"pair": "EUR/USD"})

    assert {1, -1}.issubset(set(df["channel_type"]))
    assert set(df["channel_type"]) <= {1, -1, 2}
    assert {1, -1}.issubset(set(df["channel_type"]))
    inside = df.dropna(subset=["channel_upper"])
    # No gaps: the channel exists on every candle after warm-up.
    assert len(inside) == len(df) - strategy.channel_length.value + 1
    assert inside.index.max() - inside.index.min() + 1 == len(inside)
    # Mid line is continuous: each move equals the previous bar's segment slope.
    step = inside["channel_mid"].diff().iloc[1:]
    assert np.allclose(step, inside["channel_slope"].shift(1).iloc[1:], atol=1e-9)
    # Upper and lower are parallel and enclose every candle.
    assert (inside["channel_upper"] > inside["channel_mid"]).all()
    assert (inside["channel_lower"] < inside["channel_mid"]).all()
    assert (inside["high"] <= inside["channel_upper"] + 1e-9).all()
    assert (inside["low"] >= inside["channel_lower"] - 1e-9).all()
    # Straight and parallel: width and slope rarely change.
    width = inside["channel_upper"] - inside["channel_lower"]
    assert (width.diff().abs() > 1e-9).mean() < 0.1
    assert (inside["channel_slope"].diff().abs() > 1e-12).mean() < 0.1
    assert df["enter_long"].any()
    assert df["enter_short"].any()
    assert df.loc[df["channel_type"].eq(1) & df["channel_change"], "enter_long"].all()


def test_channel_change_entries_can_be_switched_off() -> None:
    def entries(**values):
        strategy = load_strategy("ForexChannelStrategy", "15m", "EUR/USD", parameter_values=values)
        df = strategy.populate_indicators(_frame(), {"pair": "EUR/USD"})
        return strategy.populate_entry_trend(df, {"pair": "EUR/USD"}), df

    both, _ = entries()
    neither, _ = entries(use_change_entries=0, use_pullback_entries=0)
    pullback_only, df = entries(use_change_entries=0)

    assert both["enter_long"].any()
    assert not neither["enter_long"].any() and not neither["enter_short"].any()
    on_change = df["channel_change"].astype(bool)
    assert not (pullback_only["enter_long"] & on_change & ~both["enter_long"]).any()
    assert pullback_only["enter_long"].sum() <= both["enter_long"].sum()


def test_channel_strategy_exposes_hyperopt_parameters() -> None:
    strategy = load_strategy(
        "ForexChannelStrategy", "15m", "EUR/USD", parameter_values={"channel_length": 40}
    )
    assert strategy.channel_length.value == 40
    assert set(strategy.hyperopt_search_bounds) >= {"channel_length", "trend_drift"}
