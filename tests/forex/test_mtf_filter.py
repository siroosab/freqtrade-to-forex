import numpy as np
import pandas as pd
import pytest

from freqtrade.forex.mtf import (
    apply_mtf_filter,
    compute_mtf_frame,
    config_from_settings,
    normalize_mtf_filter,
)


def _candles(close: np.ndarray, freq: str = "15min") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-05", periods=len(close), freq=freq, tz="UTC"),
            "open": close,
            "high": close,
            "low": close,
            "close": close,
        }
    )


def test_normalize_disabled_and_none():
    assert normalize_mtf_filter(None, "M15") == {"enabled": False, "conditions": {}}
    assert normalize_mtf_filter({"enabled": False}, "M15")["enabled"] is False


@pytest.mark.parametrize(
    "settings",
    [
        {"enabled": True},
        {"enabled": True, "conditions": {"H1": [4]}},
        {"enabled": True, "conditions": {"D1": [1]}},
        {"enabled": True, "conditions": {"M30": [1]}},
    ],
)
def test_normalize_rejects_invalid(settings):
    with pytest.raises(ValueError):
        normalize_mtf_filter(settings, "M30")


def test_normalize_requires_larger_timeframe():
    ok = normalize_mtf_filter({"enabled": True, "conditions": {"H1": [3, 1], "M30": []}}, "M15")
    assert ok == {"enabled": True, "conditions": {"H1": [1, 3]}}


def test_uptrend_allows_short_only_and_downtrend_long_only():
    up = _candles(1.1 + np.arange(400) * 0.0001)
    settings = normalize_mtf_filter({"enabled": True, "conditions": {"H1": [1, 2, 3]}}, "M15")
    config = config_from_settings(settings)
    frame = compute_mtf_frame(up, config, "M15")
    assert frame["mtf_allow_short"].iloc[-1] and not frame["mtf_allow_long"].iloc[-1]
    assert not frame["mtf_allow_short"].iloc[:40].any()
    down = _candles(1.5 - np.arange(400) * 0.0001)
    frame = compute_mtf_frame(down, config, "M15")
    assert frame["mtf_allow_long"].iloc[-1] and not frame["mtf_allow_short"].iloc[-1]


def test_all_selected_timeframes_must_agree():
    rise = 1.1 + np.arange(400) * 0.0001
    close = np.concatenate([rise, rise[-1] - np.arange(1, 17) * 0.0003])
    candles = _candles(close)
    config = config_from_settings(
        normalize_mtf_filter({"enabled": True, "conditions": {"M30": [1], "H4": [1]}}, "M15")
    )
    frame = compute_mtf_frame(candles, config, "M15")
    # M30 turns down quickly while H4 still rises, so neither side is permitted.
    assert not frame["mtf_allow_long"].iloc[-1]
    assert not frame["mtf_allow_short"].iloc[-1]


def test_filter_has_no_lookahead_and_gates_entries():
    close = 1.1 + np.arange(600) * 0.0001
    candles = _candles(close)
    config = config_from_settings(
        normalize_mtf_filter({"enabled": True, "conditions": {"H1": [1, 2, 3]}}, "M15")
    )
    full = compute_mtf_frame(candles, config, "M15")
    prefix = compute_mtf_frame(candles.iloc[:300], config, "M15")
    assert prefix["mtf_allow_short"].equals(full["mtf_allow_short"].iloc[:300])

    candles["enter_long"] = True
    candles["enter_short"] = True
    gated = apply_mtf_filter(candles, config, "M15")
    assert gated["enter_short"].iloc[-1] and not gated["enter_long"].any()
    assert not gated["enter_short"].iloc[0]
