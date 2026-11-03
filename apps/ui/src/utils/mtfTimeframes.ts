import type { MtfFilterSettings, MtfFilterTimeframe } from '../api/mockApi'

export const MTF_FILTER_TIMEFRAMES: ReadonlyArray<{ value: MtfFilterTimeframe; minutes: number }> = [
  { value: 'M30', minutes: 30 },
  { value: 'H1', minutes: 60 },
  { value: 'H4', minutes: 240 },
]

export const DEFAULT_MTF_FILTER: MtfFilterSettings = { enabled: false, timeframes: [] }

const UNIT_MINUTES: Record<string, number> = { M: 1, H: 60, D: 1440, W: 10080 }

export function timeframeMinutes(timeframe: string): number | null {
  const match = /^([MHDW])(\d+)$/.exec(timeframe.trim().toUpperCase())
  return match ? Number(match[2]) * UNIT_MINUTES[match[1]] : null
}

export function isMtfTimeframeAllowed(entry: string, candidate: MtfFilterTimeframe): boolean {
  const entryMinutes = timeframeMinutes(entry)
  const item = MTF_FILTER_TIMEFRAMES.find((option) => option.value === candidate)
  return entryMinutes !== null && item !== undefined && item.minutes > entryMinutes
}

// Keeps only selections that are still larger than the entry timeframe.
export function sanitizeMtfTimeframes(entry: string, selected: readonly string[]): MtfFilterTimeframe[] {
  return MTF_FILTER_TIMEFRAMES
    .map(({ value }) => value)
    .filter((value) => selected.includes(value) && isMtfTimeframeAllowed(entry, value))
}

export function describeMtfFilter(filter: MtfFilterSettings | undefined): string {
  if (!filter?.enabled || !filter.timeframes?.length) return 'Off'
  return `Close vs high/low ${filter.timeframes.join(' + ')}`
}
