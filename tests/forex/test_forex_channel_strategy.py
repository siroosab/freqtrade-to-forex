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
    assert (df["enter_long"] | df["enter_short"]).any()
def test_channel_entries_are_ema3_breakouts_of_the_clouds() -> None:
    strategy = load_strategy("ForexChannelStrategy", "15m", "EUR/USD")
    df = strategy.populate_indicators(_frame(), {"pair": "EUR/USD"})
    df = strategy.populate_entry_trend(df, {"pair": "EUR/USD"})

    shorts = df[df["enter_short"]]
    longs = df[df["enter_long"]]
    assert (shorts["ema_3"] < shorts["cloud_lower"]).all()
    assert (longs["ema_3"] > longs["cloud_upper"]).all()
    prev = df.shift(1)
    assert (prev.loc[shorts.index, "ema_3"] >= prev.loc[shorts.index, "cloud_lower"]).all()
    assert (prev.loc[longs.index, "ema_3"] <= prev.loc[longs.index, "cloud_upper"]).all()
    valid = df.dropna(subset=["cloud_upper"])
    assert (valid["cloud_upper"] >= valid["channel_mid"]).all()


def test_spike_candles_block_entries_on_signal_and_previous_candle() -> None:
    strategy = load_strategy("ForexChannelStrategy", "15m", "EUR/USD")
    frame = _frame()
    df = strategy.populate_indicators(frame.copy(), {"pair": "EUR/USD"})
    df = strategy.populate_entry_trend(df, {"pair": "EUR/USD"})
    shorts = df.index[df["enter_short"]]
    longs = df.index[df["enter_long"]]
    assert len(shorts) + len(longs) > 0

    def entries(spiked: pd.DataFrame) -> pd.DataFrame:
        out = strategy.populate_indicators(spiked, {"pair": "EUR/USD"})
        return strategy.populate_entry_trend(out, {"pair": "EUR/USD"})

    # Only `open` is changed, so ATR, EMA and the cloud stay identical.
    for offset in (0, 1):
        for idx in shorts:
            spiked = frame.copy()
            spiked.loc[idx - offset, "open"] = spiked.loc[idx - offset, "close"] + 10.0
            assert not entries(spiked).loc[idx, "enter_short"]
        for idx in longs:
            spiked = frame.copy()
            spiked.loc[idx - offset, "open"] = spiked.loc[idx - offset, "close"] - 10.0
            assert not entries(spiked).loc[idx, "enter_long"]


def test_channel_strategy_exposes_hyperopt_parameters() -> None:
    strategy = load_strategy(
        "ForexChannelStrategy", "15m", "EUR/USD", parameter_values={"channel_length": 40}
    )
    assert strategy.channel_length.value == 40
    assert set(strategy.hyperopt_search_bounds) >= {"channel_length", "trend_drift"}
