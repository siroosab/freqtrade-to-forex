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


def _config(timeframes, entry="M15"):
    return config_from_settings(
        normalize_mtf_filter({"enabled": True, "timeframes": timeframes}, entry)
    )


def test_normalize_disabled_and_none():
    assert normalize_mtf_filter(None, "M15") == {"enabled": False, "timeframes": []}
    assert normalize_mtf_filter({"enabled": False}, "M15")["enabled"] is False


@pytest.mark.parametrize(
    "settings",
    [
        {"enabled": True},
        {"enabled": True, "timeframes": ["D1"]},
        {"enabled": True, "timeframes": ["M30"]},
    ],
)
def test_normalize_rejects_invalid(settings):
    with pytest.raises(ValueError):
        normalize_mtf_filter(settings, "M30")


def test_normalize_orders_and_dedupes():
    result = normalize_mtf_filter({"enabled": True, "timeframes": ["H4", "H1", "H1"]}, "M15")
    assert result == {"enabled": True, "timeframes": ["H1", "H4"]}


def test_uptrend_allows_long_and_downtrend_short():
    config = _config(["H1", "H4"])
    up = compute_mtf_frame(_candles(1.1 + np.arange(400) * 0.0001), config, "M15")
    assert up["mtf_allow_long"].iloc[-1] and not up["mtf_allow_short"].iloc[-1]
    assert not up["mtf_allow_long"].iloc[:4].any()
    down = compute_mtf_frame(_candles(1.5 - np.arange(400) * 0.0001), config, "M15")
    assert down["mtf_allow_short"].iloc[-1] and not down["mtf_allow_long"].iloc[-1]


def test_all_selected_timeframes_must_agree():
    # Slow rise then a drop below the last closed H1 close but above the last closed H4 close.
    rise = 1.0 + np.arange(400) * 0.001
    close = np.concatenate([rise, rise[-1] - np.array([0.01, 0.02, 0.03, 0.04])])
    candles = _candles(close)
    h1 = compute_mtf_frame(candles, _config(["H1"]), "M15")
    both = compute_mtf_frame(candles, _config(["H1", "H4"]), "M15")
    assert not h1["mtf_allow_long"].iloc[-1]
    assert not both["mtf_allow_long"].iloc[-1]
    assert (both["mtf_allow_long"] <= compute_mtf_frame(candles, _config(["H4"]), "M15")["mtf_allow_long"]).all()


def test_no_lookahead_and_gates_entries():
    candles = _candles(1.1 + np.arange(600) * 0.0001)
    config = _config(["H1"])
    full = compute_mtf_frame(candles, config, "M15")
    prefix = compute_mtf_frame(candles.iloc[:300], config, "M15")
    assert prefix["mtf_allow_long"].equals(full["mtf_allow_long"].iloc[:300])

    candles["enter_long"] = True
    candles["enter_short"] = True
    gated = apply_mtf_filter(candles, config, "M15")
    assert gated["enter_long"].iloc[-1] and not gated["enter_short"].any()
    assert not gated["enter_long"].iloc[0]
