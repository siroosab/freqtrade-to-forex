"""Typed configuration for the multi-timeframe (top-down) entry filter."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from numbers import Integral, Real


class MacroState(IntEnum):
    """Macro (trend) layer states. The direction is reported separately (+1 / -1 / 0)."""

    TRANSITION = 0
    STRONG_TREND = 1
    WEAKENING_TREND = 2
    CONFIRMED_REVERSAL = 3


SESSION_WINDOWS_UTC: dict[str, tuple[int, int]] = {
    "london_ny_overlap": (13, 17),
    "london": (7, 16),
    "new_york": (12, 21),
}
SESSION_CHOICES = ("off", *SESSION_WINDOWS_UTC)
ZONE_SOURCES = ("ema", "swing", "prev_day", "prev_week")
MICRO_TRIGGERS = ("strategy", "structure_break", "candle_pattern")

DEFAULT_RISK_MULTIPLIERS: dict[MacroState, float] = {
    MacroState.STRONG_TREND: 1.0,
    MacroState.WEAKENING_TREND: 0.5,
    MacroState.TRANSITION: 0.0,
    MacroState.CONFIRMED_REVERSAL: 0.5,
}


@dataclass(frozen=True)
class MtfConfig:
    """All tunable parameters of the MTF filter.

    Only the entry timeframe is chosen by the user; the MESO and MACRO timeframes are derived
    from it (see :func:`freqtrade.forex.mtf.timeframes.get_timeframes`).
    """

    enabled: bool = True
    #: Ablation switches: disabling a layer makes it permissive instead of removing the code.
    use_macro: bool = True
    use_meso: bool = True

    #: Optional overrides of the default ``entry -> (meso, macro)`` mapping.
    timeframe_map: Mapping[str, tuple[str, str]] = field(default_factory=dict)

    # Macro layer
    ema_fast: int = 50
    ema_slow: int = 200
    slope_lookback: int = 10
    slope_threshold_atr: float = 0.1
    slope_shrink_ratio: float = 0.5
    atr_period: int = 14
    swing_delay: int = 3
    adx_period: int = 14
    adx_filter: bool = False
    adx_threshold: float = 20.0
    adx_peak_lookback: int = 20
    adx_peak_drop: float = 0.2
    enter_threshold: int = 3
    exit_threshold: int = 1
    cooldown_bars: int = 2
    reversal_confirm_bars: int = 3
    risk_multipliers: Mapping[MacroState, float] = field(
        default_factory=lambda: dict(DEFAULT_RISK_MULTIPLIERS)
    )

    # Meso layer
    zone_atr: float = 0.5
    zone_sources: tuple[str, ...] = ("ema", "swing", "prev_day")

    # Micro layer
    micro_trigger: str = "strategy"
    pin_bar_wick_ratio: float = 2.0

    # Forex filters
    session: str = "off"
    news_blackouts: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not 1 <= self.exit_threshold < self.enter_threshold <= 4:
            raise ValueError("exit_threshold must be at least 1 and below enter_threshold (max 4)")
        if self.cooldown_bars < 0 or self.reversal_confirm_bars < 1:
            raise ValueError("cooldown_bars must be >= 0 and reversal_confirm_bars >= 1")
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be smaller than ema_slow")
        if self.swing_delay < 1 or self.slope_lookback < 1:
            raise ValueError("swing_delay and slope_lookback must be >= 1")
        if not 0.1 <= self.zone_atr <= 3.0:
            raise ValueError("zone_atr must be between 0.1 and 3.0")
        if self.session not in SESSION_CHOICES:
            raise ValueError(f"session must be one of: {', '.join(SESSION_CHOICES)}")
        unknown = set(self.zone_sources) - set(ZONE_SOURCES)
        if unknown or not self.zone_sources:
            raise ValueError(f"zone_sources must be a non-empty subset of {ZONE_SOURCES}")
        if self.micro_trigger not in MICRO_TRIGGERS:
            raise ValueError(f"micro_trigger must be one of: {', '.join(MICRO_TRIGGERS)}")

    def risk_multiplier(self, state: MacroState) -> float:
        return float(self.risk_multipliers.get(state, DEFAULT_RISK_MULTIPLIERS[state]))


def _bool(settings: Mapping[str, object], key: str, default: bool) -> bool:
    value = settings.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"mtfFilter.{key} must be a boolean")
    return value


def _int(settings: Mapping[str, object], key: str, default: int, low: int, high: int) -> int:
    value = settings.get(key, default)
    if not isinstance(value, Integral) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"mtfFilter.{key} must be an integer from {low} to {high}")
    return int(value)


def _float(
    settings: Mapping[str, object], key: str, default: float, low: float, high: float
) -> float:
    value = settings.get(key, default)
    if not isinstance(value, Real) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"mtfFilter.{key} must be a number from {low} to {high}")
    return float(value)


def config_from_settings(settings: object | None) -> MtfConfig:
    """Build a validated :class:`MtfConfig` from the camelCase API settings object."""
    if settings is None:
        return MtfConfig()
    if not isinstance(settings, Mapping):
        raise ValueError("mtfFilter must be an object")
    defaults = MtfConfig()
    session = settings.get("session", defaults.session)
    if not isinstance(session, str):
        raise ValueError("mtfFilter.session must be a string")
    blackouts_raw = settings.get("newsBlackouts", [])
    if not isinstance(blackouts_raw, (list, tuple)):
        raise ValueError("mtfFilter.newsBlackouts must be a list of [start, end] pairs")
    blackouts: list[tuple[str, str]] = []
    for item in blackouts_raw:
        if (
            not isinstance(item, (list, tuple))
            or len(item) != 2
            or not all(isinstance(part, str) for part in item)
        ):
            raise ValueError("mtfFilter.newsBlackouts must be a list of [start, end] pairs")
        blackouts.append((item[0], item[1]))
    return MtfConfig(
        enabled=_bool(settings, "enabled", defaults.enabled),
        use_macro=_bool(settings, "useMacro", defaults.use_macro),
        use_meso=_bool(settings, "useMeso", defaults.use_meso),
        zone_atr=_float(settings, "zoneAtr", defaults.zone_atr, 0.1, 3.0),
        enter_threshold=_int(settings, "enterThreshold", defaults.enter_threshold, 2, 4),
        exit_threshold=_int(settings, "exitThreshold", defaults.exit_threshold, 1, 3),
        cooldown_bars=_int(settings, "cooldownBars", defaults.cooldown_bars, 0, 20),
        adx_filter=_bool(settings, "adxFilter", defaults.adx_filter),
        adx_threshold=_float(settings, "adxThreshold", defaults.adx_threshold, 5.0, 50.0),
        session=session,
        news_blackouts=tuple(blackouts),
    )


def settings_from_config(config: MtfConfig) -> dict[str, object]:
    """Serialize the user-facing parameters back to the camelCase API object."""
    return {
        "enabled": config.enabled,
        "useMacro": config.use_macro,
        "useMeso": config.use_meso,
        "zoneAtr": config.zone_atr,
        "enterThreshold": config.enter_threshold,
        "exitThreshold": config.exit_threshold,
        "cooldownBars": config.cooldown_bars,
        "adxFilter": config.adx_filter,
        "adxThreshold": config.adx_threshold,
        "session": config.session,
        "newsBlackouts": [list(item) for item in config.news_blackouts],
    }
