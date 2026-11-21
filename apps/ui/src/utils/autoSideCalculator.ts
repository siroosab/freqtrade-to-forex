import type { ForexChartData } from '../components/ForexChart'
import type { AutoSideFilterSettings, AutoSidePositionRanges } from '../api/mockApi'

export type AutoSideOptimizationProgress = {
  stage: string
  percent: number
}

export type AutoSideOptimizationResult = AutoSidePositionRanges & {
  settings: AutoSideFilterSettings
} & (
  | {
    method: 'price-ranges'
    neutralSamples: number
    sampleCount: number
    directionalAlignmentPercent: number
    evaluatedMoves: number
    longCapturedRangePercent: number
    shortCapturedRangePercent: number
  }
  | {
    method: 'current-settings'
    reason: string
  }
)

type HistoricalCandle = {
  closeTime: number
  high: number
  low: number
  close: number
}

type PositionBand = {
  closeTime: number
  high: number
  low: number
}

type DirectionalObservation = {
  closeTime: number
  startPrice: number
  endPrice: number
  lowerPosition: number
  higherPosition: number
  direction: 'LONG' | 'SHORT'
}

type EvaluatedSettings = {
  settings: AutoSideFilterSettings
  neutralSamples: number
  directionalAlignmentPercent: number
  longCapturedRangePercent: number
  shortCapturedRangePercent: number
}

const EMA_LOOKBACK = 7
const VALID_RANGE_KEYS = [
  'lowerMinPercent',
  'lowerMaxPercent',
  'higherMinPercent',
  'higherMaxPercent',
] as const

function timeframeDurationMs(timeframe: string): number {
  const durations: Record<string, number> = {
    M15: 15 * 60 * 1000,
    M30: 30 * 60 * 1000,
    H1: 60 * 60 * 1000,
    H4: 4 * 60 * 60 * 1000,
    H8: 8 * 60 * 60 * 1000,
    H12: 12 * 60 * 60 * 1000,
  }
  if (Object.prototype.hasOwnProperty.call(durations, timeframe)) return durations[timeframe]
  throw new Error(`Unsupported Auto side timeframe: ${timeframe}`)
}

function completedCandles(
  candles: ForexChartData['candles'],
  timeframe: string,
): HistoricalCandle[] {
  const duration = timeframeDurationMs(timeframe)
  return candles
    .filter((candle) => candle.complete !== false)
    .map((candle) => ({
      closeTime: Date.parse(candle.time) + duration,
      high: candle.high,
      low: candle.low,
      close: candle.close,
    }))
    .filter((candle) => Number.isFinite(candle.closeTime)
      && [candle.high, candle.low, candle.close].every(Number.isFinite)
      && candle.low > 0
      && candle.high >= candle.low
      && candle.close > 0)
    .sort((left, right) => left.closeTime - right.closeTime)
}

function emaLast(values: number[]): number | null {
  if (values.length < EMA_LOOKBACK || values.some((value) => !Number.isFinite(value))) return null
  const multiplier = 2 / (EMA_LOOKBACK + 1)
  let ema = values.slice(0, EMA_LOOKBACK).reduce((total, value) => total + value, 0) / EMA_LOOKBACK
  for (let index = EMA_LOOKBACK; index < values.length; index += 1) {
    ema += (values[index] - ema) * multiplier
  }
  return ema
}

function positionPercent(price: number, low: number, high: number): number | null {
  if (![price, low, high].every(Number.isFinite) || low <= 0 || high <= low) return null
  return Math.max(0, Math.min(100, (price - low) / (high - low) * 100))
}

function historicalBands(candles: HistoricalCandle[]): PositionBand[] {
  const bands: PositionBand[] = []
  for (let index = EMA_LOOKBACK - 1; index < candles.length; index += 1) {
    const window = candles.slice(index - EMA_LOOKBACK + 1, index + 1)
    const emaHigh = emaLast(window.map((candle) => candle.high))
    const emaLow = emaLast(window.map((candle) => candle.low))
    if (emaHigh !== null && emaLow !== null) {
      bands.push({ closeTime: candles[index].closeTime, high: emaHigh, low: emaLow })
    }
  }
  return bands
}

function bandAt(bands: PositionBand[], timestamp: number): PositionBand | null {
  let low = 0
  let high = bands.length
  while (low < high) {
    const middle = Math.floor((low + high) / 2)
    if (bands[middle].closeTime <= timestamp) low = middle + 1
    else high = middle
  }
  return low ? bands[low - 1] : null
}

function directionalObservations(
  lowerCandles: HistoricalCandle[],
  lowerBands: PositionBand[],
  higherBands: PositionBand[],
): DirectionalObservation[] {
  const observations: DirectionalObservation[] = []
  for (let index = 1; index < lowerCandles.length; index += 1) {
    const candle = lowerCandles[index]
    const previousClose = lowerCandles[index - 1].close
    if (candle.close === previousClose) continue
    const lowerBand = bandAt(lowerBands, candle.closeTime)
    const higherBand = bandAt(higherBands, candle.closeTime)
    const lowerPosition = lowerBand
      ? positionPercent(candle.close, lowerBand.low, lowerBand.high)
      : null
    const higherPosition = higherBand
      ? positionPercent(candle.close, higherBand.low, higherBand.high)
      : null
    if (lowerPosition === null || higherPosition === null) continue
    observations.push({
      closeTime: candle.closeTime,
      startPrice: previousClose,
      endPrice: candle.close,
      lowerPosition,
      higherPosition,
      direction: candle.close > previousClose ? 'LONG' : 'SHORT',
    })
  }
  return observations
}

export function classifyAutoSidePosition(
  position: number,
  minimum: number,
  maximum: number,
): Array<'LONG' | 'SHORT'> {
  if (!Number.isFinite(position)) return []
  const long = 100 - maximum < position && position < 100 - minimum
  const short = minimum < position && position < maximum
  return [
    ...(long ? ['LONG' as const] : []),
    ...(short ? ['SHORT' as const] : []),
  ]
}

function validRanges(ranges: AutoSidePositionRanges): boolean {
  const values = VALID_RANGE_KEYS.map((key) => ranges[key])
  return values.every((value) => Number.isFinite(value) && value >= 0 && value <= 100)
    && ranges.lowerMinPercent < ranges.lowerMaxPercent
    && ranges.higherMinPercent < ranges.higherMaxPercent
}

function evaluateSettings(
  observations: DirectionalObservation[],
  settings: AutoSideFilterSettings,
  lowerDuration: number,
): EvaluatedSettings {
  let neutralSamples = 0
  let alignedSamples = 0
  let longCapturedRangePercent = 0
  let shortCapturedRangePercent = 0
  let activeRun: {
    direction: 'LONG' | 'SHORT'
    startPrice: number
    endPrice: number
    closeTime: number
  } | null = null

  for (const observation of observations) {
    const lowerSide = classifyAutoSidePosition(
      observation.lowerPosition,
      settings.lowerMinPercent,
      settings.lowerMaxPercent,
    )
    const higherSide = classifyAutoSidePosition(
      observation.higherPosition,
      settings.higherMinPercent,
      settings.higherMaxPercent,
    )
    const approvedSides = lowerSide.filter((side) => higherSide.includes(side))
    if (!approvedSides.length) neutralSamples += 1
    const isAligned = approvedSides.includes(observation.direction)
    if (isAligned) alignedSamples += 1
    if (!isAligned) {
      activeRun = null
      continue
    }
    if (!activeRun
      || activeRun.direction !== observation.direction
      || observation.closeTime - activeRun.closeTime > lowerDuration * 1.5) {
      activeRun = {
        direction: observation.direction,
        startPrice: observation.startPrice,
        endPrice: observation.endPrice,
        closeTime: observation.closeTime,
      }
    } else {
      activeRun.endPrice = observation.endPrice
      activeRun.closeTime = observation.closeTime
    }
    const runRangePercent = activeRun.direction === 'LONG'
      ? (activeRun.endPrice / activeRun.startPrice - 1) * 100
      : (activeRun.startPrice - activeRun.endPrice) / activeRun.startPrice * 100
    if (activeRun.direction === 'LONG') {
      longCapturedRangePercent = Math.max(longCapturedRangePercent, runRangePercent)
    } else {
      shortCapturedRangePercent = Math.max(shortCapturedRangePercent, runRangePercent)
    }
  }
  return {
    settings,
    neutralSamples,
    directionalAlignmentPercent: observations.length
      ? alignedSamples / observations.length * 100
      : 0,
    longCapturedRangePercent,
    shortCapturedRangePercent,
  }
}

function compareEvaluations(left: EvaluatedSettings, right: EvaluatedSettings): number {
  const leftBalanced = Math.min(left.longCapturedRangePercent, left.shortCapturedRangePercent)
  const rightBalanced = Math.min(right.longCapturedRangePercent, right.shortCapturedRangePercent)
  if (Math.abs(rightBalanced - leftBalanced) > 1e-12) return rightBalanced - leftBalanced
  const leftTotal = left.longCapturedRangePercent + left.shortCapturedRangePercent
  const rightTotal = right.longCapturedRangePercent + right.shortCapturedRangePercent
  if (Math.abs(rightTotal - leftTotal) > 1e-12) return rightTotal - leftTotal
  if (right.directionalAlignmentPercent !== left.directionalAlignmentPercent) {
    return right.directionalAlignmentPercent - left.directionalAlignmentPercent
  }
  return left.neutralSamples - right.neutralSamples
}

async function yieldToBrowser(): Promise<void> {
  await new Promise<void>((resolve) => globalThis.setTimeout(resolve, 0))
}

export async function optimizeAutoSideThresholds(
  lowerChart: ForexChartData,
  higherChart: ForexChartData,
  currentSettings: AutoSideFilterSettings,
  lowerTimeframe: string,
  higherTimeframe: string,
  onProgress: (progress: AutoSideOptimizationProgress) => void = () => {},
): Promise<AutoSideOptimizationResult> {
  if (!validRanges(currentSettings)) throw new Error('Auto side position ranges are invalid.')
  onProgress({ stage: 'Preparing EMA(7) position histories', percent: 2 })
  const lowerCandles = completedCandles(lowerChart.candles, lowerTimeframe)
  const higherCandles = completedCandles(higherChart.candles, higherTimeframe)
  const observations = directionalObservations(
    lowerCandles,
    historicalBands(lowerCandles),
    historicalBands(higherCandles),
  )
  const hasBothDirections = observations.some(({ direction }) => direction === 'LONG')
    && observations.some(({ direction }) => direction === 'SHORT')
  if (!hasBothDirections) {
    onProgress({ stage: 'Insufficient complete candles in both directions', percent: 100 })
    return {
      ...currentSettings,
      settings: currentSettings,
      method: 'current-settings',
      reason: `More complete ${lowerTimeframe}/${higherTimeframe} candles with both upward and downward moves are required.`,
    }
  }

  onProgress({ stage: 'Evaluating position-range settings', percent: 10 })
  const lowerDuration = timeframeDurationMs(lowerTimeframe)
  let best = evaluateSettings(observations, currentSettings, lowerDuration)
  let evaluations = 0
  for (let pass = 0; pass < 2; pass += 1) {
    for (const key of VALID_RANGE_KEYS) {
      for (let value = 0; value <= 100; value += 5) {
        const candidateSettings = {
          ...best.settings,
          [key]: value,
        }
        if (!validRanges(candidateSettings)) continue
        const candidate = evaluateSettings(observations, candidateSettings, lowerDuration)
        if (compareEvaluations(candidate, best) < 0) best = candidate
        evaluations += 1
      }
      onProgress({
        stage: `Evaluating ${key} candidates (${pass + 1}/2)`,
        percent: Math.min(95, 10 + evaluations / (2 * VALID_RANGE_KEYS.length * 21) * 80),
      })
      await yieldToBrowser()
    }
  }
  onProgress({ stage: 'EMA(7) range calculation complete', percent: 100 })
  return {
    ...best.settings,
    settings: best.settings,
    method: 'price-ranges',
    neutralSamples: best.neutralSamples,
    sampleCount: observations.length,
    directionalAlignmentPercent: best.directionalAlignmentPercent,
    evaluatedMoves: observations.length,
    longCapturedRangePercent: best.longCapturedRangePercent,
    shortCapturedRangePercent: best.shortCapturedRangePercent,
  }
}
