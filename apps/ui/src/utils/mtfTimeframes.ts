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
