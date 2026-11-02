import numpy as np
import pandas as pd
import pytest

from freqtrade.forex.mtf import MacroState, MtfConfig, get_timeframes, normalize_mtf_filter
from freqtrade.forex.mtf.backtest import macro_state_breakdown
from freqtrade.forex.mtf.layers import (
    candle_pattern_trigger,
    macro_layer,
    resample_ohlcv,
    structure_break_trigger,
)
from freqtrade.forex.mtf.strategy import apply_mtf_filter, compute_mtf_frame


def _candles(count: int = 9000, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    drift = np.sin(np.arange(count) / 900.0) * 0.00004
    close = 1.1 + np.cumsum(rng.normal(drift, 0.0003))
    open_ = np.concatenate([[1.1], close[:-1]])
    spread = np.abs(rng.normal(0, 0.0002, count))
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-05", periods=count, freq="5min", tz="UTC"),
            "open": open_,
            "high": np.maximum(open_, close) + spread,
            "low": np.minimum(open_, close) - spread,
            "close": close,
            "volume": 1.0,
        }
    )


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("M5", ("M15", "H1")),
        ("15m", ("H1", "H4")),
        ("M30", ("H2", "D1")),
        ("1h", ("H4", "D1")),
        ("H4", ("D1", "W1")),
        ("H2", ("H4", "D1")),
    ],
)
def test_get_timeframes_defaults_and_derived_fallback(entry: str, expected: tuple[str, str]) -> None:
    assert get_timeframes(entry) == expected


def test_get_timeframes_rejects_unsupported_entries() -> None:
    with pytest.raises(ValueError, match="below the M5 minimum"):
        get_timeframes("M1")
    with pytest.raises(ValueError, match="No supported timeframe above"):
        get_timeframes("D1")
    with pytest.raises(ValueError, match="strictly increasing"):
        get_timeframes("M5", {"M5": ("H1", "M15")})


def test_get_timeframes_accepts_override_map() -> None:
    assert get_timeframes("M5", {"M5": ("M30", "H4")}) == ("M30", "H4")


def test_normalize_mtf_filter_derives_layers_and_disables_when_missing() -> None:
    assert normalize_mtf_filter(None, "M1")["enabled"] is False
    normalized = normalize_mtf_filter({"enabled": True, "zoneAtr": 0.8}, "15m")
    assert (normalized["entryTimeframe"], normalized["mesoTimeframe"], normalized["macroTimeframe"]) == (
        "M15",
        "H1",
        "H4",
    )
    assert normalized["zoneAtr"] == 0.8
    with pytest.raises(ValueError, match="M5 minimum"):
        normalize_mtf_filter({"enabled": True}, "M1")
    with pytest.raises(ValueError, match="exit_threshold"):
        normalize_mtf_filter({"enabled": True, "enterThreshold": 2, "exitThreshold": 2}, "M5")


def test_resampling_uses_left_labelled_buckets() -> None:
    candles = _candles(48)
    hourly = resample_ohlcv(candles, "H1")
    assert hourly.index[0] == pd.Timestamp("2026-01-05 00:00", tz="UTC")
    assert hourly["high"].iloc[0] == candles["high"].iloc[:12].max()
    assert hourly["close"].iloc[0] == candles["close"].iloc[11]


def test_signals_before_truncation_point_match_full_run() -> None:
    candles = _candles()
    rng = np.random.default_rng(3)
    candles["enter_long"] = rng.random(len(candles)) < 0.05
    candles["enter_short"] = rng.random(len(candles)) < 0.05
    config = MtfConfig(zone_atr=3.0)
    full = apply_mtf_filter(candles, config, "M5")
    assert full["mtf_allow_long"].any()
    for cut in rng.integers(2500, len(candles) - 10, size=4):
        truncated = apply_mtf_filter(candles.iloc[:cut].copy(), config, "M5")
        pd.testing.assert_frame_equal(
            truncated.reset_index(drop=True),
            full.iloc[:cut].reset_index(drop=True),
            check_exact=True,
        )


def test_prebuilt_frame_matches_prefix_recompute() -> None:
    candles = _candles(4000)
    candles["enter_long"] = True
    candles["enter_short"] = True
    config = MtfConfig(zone_atr=3.0)
    frame = compute_mtf_frame(candles, config, "M5")
    prefix = candles.iloc[:2500].copy()
    pd.testing.assert_frame_equal(
        apply_mtf_filter(prefix, config, "M5", mtf_frame=frame),
        apply_mtf_filter(prefix, config, "M5"),
    )


def test_macro_state_never_flips_direction_without_transition() -> None:
    candles = _candles(20000, seed=11)
    macro = macro_layer(resample_ohlcv(candles, "H1"), MtfConfig(cooldown_bars=0))
    direction = macro["macro_direction"].to_numpy()
    assert set(macro["macro_state"]) <= {int(state) for state in MacroState}
    assert not ((direction[:-1] * direction[1:]) < 0).any()
    assert (macro["macro_state"] == MacroState.TRANSITION)[direction == 0].all()
    assert macro["macro_score"].between(-4, 4).all()


def test_cooldown_blocks_consecutive_state_changes() -> None:
    candles = _candles(20000, seed=11)
    hourly = resample_ohlcv(candles, "H1")
    macro = macro_layer(hourly, MtfConfig(cooldown_bars=5))
    changes = np.flatnonzero(np.diff(macro["macro_state"].to_numpy()) != 0)
    assert (np.diff(changes) > 5).all()


def test_ablation_switches_only_relax_the_filter() -> None:
    candles = _candles()
    strict = compute_mtf_frame(candles, MtfConfig(), "M5")
    no_meso = compute_mtf_frame(candles, MtfConfig(use_meso=False), "M5")
    no_macro = compute_mtf_frame(candles, MtfConfig(use_macro=False), "M5")
    assert (no_meso["mtf_allow_long"] | ~strict["mtf_allow_long"]).all()
    assert (no_macro["mtf_allow_short"] | ~strict["mtf_allow_short"]).all()
    assert no_macro["mtf_allow_long"].sum() > strict["mtf_allow_long"].sum()


def test_session_filter_restricts_entries_to_window() -> None:
    candles = _candles(3000)
    frame = compute_mtf_frame(candles, MtfConfig(use_macro=False, use_meso=False, session="london_ny_overlap"), "M5")
    hours = frame.index.hour
    assert frame["mtf_allow_long"].to_numpy().tolist() == ((hours >= 13) & (hours < 17)).tolist()


def test_news_blackout_blocks_window() -> None:
    candles = _candles(600)
    config = MtfConfig(
        use_macro=False, use_meso=False, news_blackouts=(("2026-01-05T10:00:00", "2026-01-05T11:00:00"),)
    )
    frame = compute_mtf_frame(candles, config, "M5")
    blocked = (frame.index >= pd.Timestamp("2026-01-05 10:00", tz="UTC")) & (
        frame.index < pd.Timestamp("2026-01-05 11:00", tz="UTC")
    )
    assert not frame["mtf_allow_long"][blocked].any()
    assert frame["mtf_allow_long"][~blocked].all()


def test_custom_trigger_replaces_strategy_signals() -> None:
    candles = _candles(3000)
    candles["enter_long"] = False
    candles["enter_short"] = False
    config = MtfConfig(use_macro=False, use_meso=False)
    result = apply_mtf_filter(
        candles, config, "M5", trigger=lambda frame, _cfg: pd.Series(1, index=frame.index)
    )
    assert result["enter_long"].all()
    assert not result["enter_short"].any()


def test_builtin_triggers_detect_expected_patterns() -> None:
    candles = pd.DataFrame(
        {
            "open": [1.10, 1.09, 1.00],
            "high": [1.105, 1.100, 1.10],
            "low": [1.085, 1.080, 0.99],
            "close": [1.09, 1.10, 1.095],
        }
    )
    config = MtfConfig()
    assert candle_pattern_trigger(candles, config).iloc[1] == 1
    flat = pd.DataFrame({"open": [1.0] * 30, "high": [1.0] * 30, "low": [1.0] * 30, "close": [1.0] * 30})
    assert (structure_break_trigger(flat, config) == 0).all()


def test_macro_state_breakdown_groups_trades_by_entry_state() -> None:
    from decimal import Decimal
    from types import SimpleNamespace

    frame = pd.DataFrame(
        {"mtf_macro_state": [1, 1, 3]},
        index=pd.date_range("2026-01-05", periods=3, freq="h", tz="UTC"),
    )
    trades = [
        SimpleNamespace(entry_time=pd.Timestamp("2026-01-05 00:30", tz="UTC"), net_pl=Decimal("2")),
        SimpleNamespace(entry_time=pd.Timestamp("2026-01-05 02:00", tz="UTC"), net_pl=Decimal("-1")),
    ]
    rows = {row["state"]: row for row in macro_state_breakdown(trades, frame)}
    assert rows["STRONG_TREND"]["trades"] == 1
    assert rows["CONFIRMED_REVERSAL"]["netPl"] == "-1.00"
    assert rows["TRANSITION"]["trades"] == 0
