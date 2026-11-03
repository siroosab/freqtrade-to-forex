import type { MtfFilterSettings, MtfFilterShift, MtfFilterTimeframe } from '../api/mockApi'

export const MTF_FILTER_TIMEFRAMES: ReadonlyArray<{ value: MtfFilterTimeframe; minutes: number }> = [
  { value: 'M30', minutes: 30 },
  { value: 'H1', minutes: 60 },
  { value: 'H4', minutes: 240 },
]

export const MTF_FILTER_SHIFTS: readonly MtfFilterShift[] = [1, 2, 3]

export const DEFAULT_MTF_FILTER: MtfFilterSettings = { enabled: false, conditions: {} }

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
export function sanitizeMtfConditions(
  entry: string,
  conditions: MtfFilterSettings['conditions'],
): MtfFilterSettings['conditions'] {
  const result: MtfFilterSettings['conditions'] = {}
  for (const { value } of MTF_FILTER_TIMEFRAMES) {
    const shifts = conditions[value]
    if (shifts?.length && isMtfTimeframeAllowed(entry, value)) result[value] = [...shifts].sort()
  }
  return result
}

export function describeMtfFilter(filter: MtfFilterSettings | undefined): string {
  if (!filter?.enabled) return 'Off'
  const parts = MTF_FILTER_TIMEFRAMES.flatMap(({ value }) => {
    const shifts = filter.conditions?.[value]
    return shifts?.length ? [`${value} (${shifts.map((shift) => `s${shift}`).join(' ')})`] : []
  })
  return parts.length ? `EMA9 ${parts.join(' · ')}` : 'Off'
}
