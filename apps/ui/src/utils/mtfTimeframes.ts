import type { MtfFilterSettings, MtfSession } from '../api/mockApi'

// Mirrors freqtrade/forex/mtf/timeframes.py. The backend stays authoritative.
const MTF_MAP: Record<string, readonly [string, string]> = {
  M5: ['M15', 'H1'],
  M15: ['H1', 'H4'],
  M30: ['H2', 'D1'],
  H1: ['H4', 'D1'],
  H2: ['H4', 'D1'],
  H4: ['D1', 'W1'],
}

const MINUTES: Record<string, number> = {
  M5: 5, M15: 15, M30: 30, H1: 60, H2: 120, H4: 240, D1: 1440, W1: 10080,
}

export const MTF_SESSIONS: Array<{ value: MtfSession; label: string }> = [
  { value: 'off', label: 'Any time' },
  { value: 'london_ny_overlap', label: 'London / New York overlap (13-17 UTC)' },
  { value: 'london', label: 'London (07-16 UTC)' },
  { value: 'new_york', label: 'New York (12-21 UTC)' },
]

export type MtfDerivation =
  | { ok: true; entry: string; meso: string; macro: string; warmupCandles: number }
  | { ok: false; error: string }

export function deriveMtfTimeframes(entry: string): MtfDerivation {
  const key = entry.toUpperCase()
  const pair = MTF_MAP[key]
  if (!pair) {
    return {
      ok: false,
      error: `${entry} is not supported by the multi-timeframe filter. Use M5, M15, M30, H1, H2 or H4.`,
    }
  }
  // MACRO needs about 110 macro bars of history to warm up its EMA(200) and swings.
  const warmupCandles = Math.ceil((MINUTES[pair[1]] / MINUTES[key]) * 110)
  return { ok: true, entry: key, meso: pair[0], macro: pair[1], warmupCandles }
}

export const DEFAULT_MTF_FILTER: MtfFilterSettings = {
  enabled: false,
  useMacro: true,
  useMeso: true,
  zoneAtr: 0.5,
  enterThreshold: 3,
  exitThreshold: 1,
  cooldownBars: 3,
  adxFilter: false,
  adxThreshold: 20,
  session: 'off',
  newsBlackouts: [],
}

export type MtfLevelValues = {
  useMacro: boolean
  useMeso: boolean
  zoneAtr: number
  enterThreshold: number
  exitThreshold: number
  cooldownBars: number
  adxFilter: boolean
  adxThreshold: number
}

export type MtfLevel = {
  level: number
  name: string
  summary: string
  values: MtfLevelValues
}

// Higher level = harder entry condition = fewer but more selective trades.
export const MTF_LEVELS: MtfLevel[] = [
  {
    level: 1,
    name: 'Very easy',
    summary: 'Macro trend only. No zone check, quick trend entry, no cooldown. Most trades, lowest quality.',
    values: { useMacro: true, useMeso: false, zoneAtr: 1.5, enterThreshold: 2, exitThreshold: 1, cooldownBars: 0, adxFilter: false, adxThreshold: 20 },
  },
  {
    level: 2,
    name: 'Easy',
    summary: 'Wide zone (1.5 ATR), quick trend entry and a short cooldown.',
    values: { useMacro: true, useMeso: true, zoneAtr: 1.5, enterThreshold: 2, exitThreshold: 1, cooldownBars: 1, adxFilter: false, adxThreshold: 20 },
  },
  {
    level: 3,
    name: 'Balanced',
    summary: 'Recommended start. Zone within 0.5 ATR, trend score 3 to enter, 3-bar cooldown.',
    values: { useMacro: true, useMeso: true, zoneAtr: 0.5, enterThreshold: 3, exitThreshold: 1, cooldownBars: 3, adxFilter: false, adxThreshold: 20 },
  },
  {
    level: 4,
    name: 'Strict',
    summary: 'Tight zone (0.3 ATR), trend ends sooner, 5-bar cooldown, ADX 20 regime filter.',
    values: { useMacro: true, useMeso: true, zoneAtr: 0.3, enterThreshold: 3, exitThreshold: 2, cooldownBars: 5, adxFilter: true, adxThreshold: 20 },
  },
  {
    level: 5,
    name: 'Very strict',
    summary: 'Only the strongest trends (score 4), very tight zone (0.2 ATR), 8-bar cooldown, ADX 25. Fewest trades.',
    values: { useMacro: true, useMeso: true, zoneAtr: 0.2, enterThreshold: 4, exitThreshold: 2, cooldownBars: 8, adxFilter: true, adxThreshold: 25 },
  },
]

export const DEFAULT_MTF_LEVEL = 3

export type MtfTipKey =
  | 'level' | 'macro' | 'meso' | 'zone' | 'session'
  | 'enter' | 'exit' | 'cooldown' | 'adx' | 'adxThreshold'

export const MTF_TIPS: Record<MtfTipKey, { title: string; what: string; up?: string; down?: string }> = {
  level: {
    title: 'Entry strictness level',
    what: 'One control that sets every option below at once, from very easy to very strict. Changing any option by hand switches the label to Custom.',
    up: 'Harder entry conditions: fewer trades, usually higher quality, but more missed moves and fewer samples for Hyperopt.',
    down: 'Easier entry conditions: more trades and more noise, with a higher share of weak or counter-trend entries.',
  },
  macro: {
    title: 'Macro trend filter',
    what: 'Classifies the Macro timeframe as strong trend, weakening trend, transition or confirmed reversal, and only allows entries in the trend direction. Entries are blocked during TRANSITION.',
    up: 'On: entries against the higher-timeframe trend are removed, so fewer counter-trend losses.',
    down: 'Off: the strategy trades in both directions regardless of the big trend. Use it to measure how much the filter helps (ablation).',
  },
  meso: {
    title: 'Meso zone filter',
    what: 'Requires price to be near a meaningful level on the Meso timeframe: EMA(50), a confirmed swing high/low, or the previous day/week high/low.',
    up: 'On: entries happen only near support/resistance-like levels, giving better entry price and tighter stops.',
    down: 'Off: entries can occur anywhere in the range, so there are more trades but often far from a useful level.',
  },
  zone: {
    title: 'Zone distance (ATR)',
    what: 'How close price must be to a zone, measured in Meso ATR(14) units. 0.5 means within half an average candle range.',
    up: 'Wider zone: more entries qualify, so more trades with a weaker location edge.',
    down: 'Tighter zone: only entries very close to a level qualify, so fewer trades with a better location.',
  },
  session: {
    title: 'Trading session',
    what: 'Allows new entries only during the selected UTC hours: London/New York overlap 13-17, London 07-16, New York 12-21. Any time disables the limit.',
    up: 'A longer session (London or New York alone) keeps more trades.',
    down: 'A shorter session (overlap only) keeps the most liquid hours, tighter spreads and fewer trades.',
  },
  enter: {
    title: 'Enter trend at score ≥',
    what: 'The Macro score runs from -4 to +4 (price vs EMA50, EMA50 vs EMA200, EMA200 slope, HH/HL or LH/LL structure). A trend state starts only when the absolute score reaches this value.',
    up: 'Needs more agreement between the four signals: later but more reliable trend entries, fewer trades.',
    down: 'Fewer signals are enough: earlier trend detection, more trades and more false trends.',
  },
  exit: {
    title: 'Leave trend at score ≤',
    what: 'A trend state ends when the absolute score falls to this value. Because it is lower than the enter value, the state does not flicker (hysteresis).',
    up: 'The trend ends sooner, so the filter reacts faster to weakening and blocks more late entries.',
    down: 'The trend is held longer, so more trades are allowed during pullbacks but exits from a dying trend come later.',
  },
  cooldown: {
    title: 'Cooldown after state change (bars)',
    what: 'Number of entry-timeframe candles with no new entries after the Macro state changes, so the filter waits for the new state to settle.',
    up: 'Longer wait after each change: fewer whipsaw trades, but you miss the start of new trends.',
    down: 'Shorter wait: faster entries into a new trend, with more risk of false flips. 0 disables the wait.',
  },
  adx: {
    title: 'ADX regime filter',
    what: 'Blocks entries while the Macro ADX(14) is below the threshold, meaning the market is ranging and not trending.',
    up: 'On: avoids choppy sideways markets, so fewer trades and fewer whipsaws.',
    down: 'Off: trades in ranges too, which can help range-friendly strategies.',
  },
  adxThreshold: {
    title: 'ADX threshold',
    what: 'The minimum Macro ADX(14) value needed to trade. Around 20 is a weak trend, and 25 or more is a clear trend.',
    up: 'Only stronger trends pass: fewer trades with a stronger trend backdrop.',
    down: 'Weaker trends also pass: more trades, including more sideways noise.',
  },
}

export function mtfTipId(key: MtfTipKey): string {
  return `mtf-tip-${key}`
}

export function matchMtfLevel(values: MtfLevelValues): number | null {
  const hit = MTF_LEVELS.find((item) => (
    (Object.keys(item.values) as Array<keyof MtfLevelValues>).every((key) => {
      if ((key === 'adxThreshold') && !item.values.adxFilter) return true
      if (key === 'zoneAtr' && !item.values.useMeso) return true
      return item.values[key] === values[key]
    })
  ))
  return hit ? hit.level : null
}
