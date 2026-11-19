import type { ForexChartData } from '../components/ForexChart'

export type AutoSideOptimizationProgress = {
  stage: string
  percent: number
}

export type AutoSideThresholds = {
  dailyThreshold: number
  hourlyThreshold: number
}

export type AutoSideOptimizationResult = AutoSideThresholds & (
  | {
    method: 'price-ranges'
    dailyOverlapSamples: number
    dailySamples: number
    dailyDirectionalAccuracyPercent: number
    evaluatedHourlyMoves: number
    longCapturedRangePercent: number
    shortCapturedRangePercent: number
  }
  | {
    method: 'current-settings'
    reason: string
  }
)

type DailyObservation = {
  dailyPosition: number
  direction: 'LONG' | 'SHORT'
}

type HourlyObservation = {
  closeTime: number
  startPrice: number
  endPrice: number
  dailyPosition: number
  hourlyPosition: number
  direction: 'LONG' | 'SHORT'
}

type DailyCandidate = {
  dailyThreshold: number
  overlapSamples: number
  directionalAccuracyPercent: number
}

type HourlyCandidate = {
  hourlyThreshold: number
  longCapturedRangePercent: number
  shortCapturedRangePercent: number
}

type HistoricalCandle = {
  closeTime: number
  open: number
  high: number
  low: number
  close: number
}

type CompletedCandleSeries = {
  closeTimes: number[]
  highs: number[]
  lows: number[]
}

export type DailyVolatilitySide = 'LONG' | 'SHORT' | 'NEUTRAL' | null

const DAY_MS = 24 * 60 * 60 * 1000
const FIVE_MINUTE_MS = 5 * 60 * 1000
const PROGRESS_UPDATE_INTERVAL = 8

function positionPercent(price: number, low: number, high: number): number | null {
  if (![price, low, high].every(Number.isFinite) || low <= 0 || high <= low) return null
  return Math.max(0, Math.min(100, (price - low) / (high - low) * 100))
}

function emaLast(values: number[], period: number): number | null {
  if (values.length < period || values.some((value) => !Number.isFinite(value))) return null
  const multiplier = 2 / (period + 1)
  let ema = values.slice(0, period).reduce((total, value) => total + value, 0) / period
  for (let index = period; index < values.length; index += 1) {
    ema += (values[index] - ema) * multiplier
  }
  return ema
}

function completedCandles(
  candles: ForexChartData['candles'],
  period: 'daily' | 'hourly',
): HistoricalCandle[] {
  const duration = period === 'daily' ? DAY_MS : FIVE_MINUTE_MS
  return candles
    .filter((candle) => candle.complete !== false)
    .map((candle) => ({
      closeTime: Date.parse(candle.time) + duration,
      open: candle.open,
      high: candle.high,
      low: candle.low,
      close: candle.close,
    }))
    .filter((candle) => Number.isFinite(candle.closeTime)
      && [candle.open, candle.high, candle.low, candle.close].every(Number.isFinite)
      && candle.low > 0
      && candle.high >= candle.low
      && candle.open > 0
      && candle.close > 0)
    .sort((left, right) => left.closeTime - right.closeTime)
}

function candleSeries(candles: HistoricalCandle[]): CompletedCandleSeries {
  return {
    closeTimes: candles.map((candle) => candle.closeTime),
    highs: candles.map((candle) => candle.high),
    lows: candles.map((candle) => candle.low),
  }
}

function completedCandleCount(series: CompletedCandleSeries, timestamp: number): number {
  let low = 0
  let high = series.closeTimes.length
  while (low < high) {
    const middle = Math.floor((low + high) / 2)
    if (series.closeTimes[middle] <= timestamp) low = middle + 1
    else high = middle
  }
  return low
}

function historicalPosition(
  price: number,
  timestamp: number,
  series: CompletedCandleSeries,
  period: 'daily' | 'hourly',
): number | null {
  const end = completedCandleCount(series, timestamp)
  const lookback = period === 'daily' ? 7 : 30
  if (end < lookback) return null
  const start = end - lookback

  if (period === 'daily') {
    return positionPercent(
      price,
      Math.min(...series.lows.slice(start, end)),
      Math.max(...series.highs.slice(start, end)),
    )
  }

  const emaHigh = emaLast(series.highs.slice(start, end), 4)
  const emaLow = emaLast(series.lows.slice(start, end), 4)
  return emaHigh === null || emaLow === null
    ? null
    : positionPercent(price, emaLow, emaHigh)
}

function yieldToBrowser(): Promise<void> {
  return new Promise((resolve) => globalThis.setTimeout(resolve, 0))
}

export function classifyDailyVolatilityPosition(
  position: number,
  threshold: number,
): DailyVolatilitySide {
  if (!Number.isFinite(position) || !Number.isFinite(threshold)) return null
  const longCondition = position > threshold
  const shortCondition = position < 100 - threshold
  if (longCondition && shortCondition) return 'NEUTRAL'
  if (longCondition) return 'LONG'
  if (shortCondition) return 'SHORT'
  return null
}

export function isVolatilityTradeApproved(
  side: 'LONG' | 'SHORT',
  dailyPosition: number,
  hourlyPosition: number,
  dailyThreshold: number,
  hourlyThreshold: number,
): boolean {
  const dailySide = classifyDailyVolatilityPosition(dailyPosition, dailyThreshold)
  if (dailySide === 'NEUTRAL' || dailySide === null) return false
  const longApproved = dailySide === 'LONG'
    && hourlyPosition > hourlyThreshold
  const shortApproved = dailySide === 'SHORT'
    && hourlyPosition < 100 - hourlyThreshold
  if (longApproved === shortApproved) return false
  return side === 'LONG' ? longApproved : shortApproved
}

async function dailyObservations(
  dailyCandles: ForexChartData['candles'],
  onProgress: (progress: AutoSideOptimizationProgress) => void,
): Promise<{ observations: DailyObservation[]; sampleCount: number }> {
  const candles = completedCandles(dailyCandles, 'daily')
  const series = candleSeries(candles)
  const observations: DailyObservation[] = []
  for (let index = 1; index < candles.length; index += 1) {
    const candle = candles[index]
    const previousClose = candles[index - 1].close
    const dailyPosition = historicalPosition(candle.close, candle.closeTime, series, 'daily')
    if (dailyPosition !== null && candle.close !== previousClose) {
      observations.push({
        dailyPosition,
        direction: candle.close > previousClose ? 'LONG' : 'SHORT',
      })
    }
    if (index % PROGRESS_UPDATE_INTERVAL === 0 || index === candles.length - 1) {
      onProgress({
        stage: `Preparing Daily candle ranges (${index + 1}/${candles.length})`,
        percent: candles.length > 1 ? 5 + index / (candles.length - 1) * 15 : 20,
      })
      await yieldToBrowser()
    }
  }
  return { observations, sampleCount: observations.length }
}

function evaluateDailyThreshold(
  observations: DailyObservation[],
  dailyThreshold: number,
): DailyCandidate {
  let overlapSamples = 0
  let longSamples = 0
  let shortSamples = 0
  let correctLong = 0
  let correctShort = 0
  for (const observation of observations) {
    const side = classifyDailyVolatilityPosition(observation.dailyPosition, dailyThreshold)
    if (side === 'NEUTRAL') overlapSamples += 1
    if (observation.direction === 'LONG') {
      longSamples += 1
      if (side === 'LONG') correctLong += 1
    } else {
      shortSamples += 1
      if (side === 'SHORT') correctShort += 1
    }
  }
  const accuracyScores = [
    longSamples ? correctLong / longSamples : null,
    shortSamples ? correctShort / shortSamples : null,
  ].filter((score): score is number => score !== null)
  return {
    dailyThreshold,
    overlapSamples,
    directionalAccuracyPercent: accuracyScores.length
      ? accuracyScores.reduce((total, score) => total + score, 0) / accuracyScores.length * 100
      : 0,
  }
}

function compareDailyCandidates(
  left: DailyCandidate,
  right: DailyCandidate,
  currentThreshold: number,
): number {
  if (left.overlapSamples !== right.overlapSamples) {
    return left.overlapSamples - right.overlapSamples
  }
  const accuracyDifference = right.directionalAccuracyPercent - left.directionalAccuracyPercent
  if (Math.abs(accuracyDifference) > 1e-12) return accuracyDifference
  return Math.abs(left.dailyThreshold - currentThreshold)
    - Math.abs(right.dailyThreshold - currentThreshold)
    || right.dailyThreshold - left.dailyThreshold
}

function hourlyObservations(
  hourlyCandles: ForexChartData['candles'],
  dailySeries: CompletedCandleSeries,
): HourlyObservation[] {
  const candles = completedCandles(hourlyCandles, 'hourly')
  const series = candleSeries(candles)
  const observations: HourlyObservation[] = []
  for (let index = 1; index < candles.length; index += 1) {
    const candle = candles[index]
    const previousClose = candles[index - 1].close
    if (candle.close === previousClose) continue
    const dailyPosition = historicalPosition(candle.close, candle.closeTime, dailySeries, 'daily')
    const hourlyPosition = historicalPosition(candle.close, candle.closeTime, series, 'hourly')
    if (dailyPosition === null || hourlyPosition === null) continue
    observations.push({
      closeTime: candle.closeTime,
      startPrice: previousClose,
      endPrice: candle.close,
      dailyPosition,
      hourlyPosition,
      direction: candle.close > previousClose ? 'LONG' : 'SHORT',
    })
  }
  return observations
}

function evaluateHourlyThreshold(
  observations: HourlyObservation[],
  dailyThreshold: number,
  hourlyThreshold: number,
): HourlyCandidate & { balancedCapturePercent: number; totalCapturedRangePercent: number } {
  let longCapturedRangePercent = 0
  let shortCapturedRangePercent = 0
  let activeRun: {
    direction: 'LONG' | 'SHORT'
    startPrice: number
    endPrice: number
    closeTime: number
  } | null = null
  for (const observation of observations) {
    const dailySide = classifyDailyVolatilityPosition(
      observation.dailyPosition,
      dailyThreshold,
    )
    const approved = observation.direction === 'LONG'
      ? dailySide === 'LONG' && observation.hourlyPosition > hourlyThreshold
      : dailySide === 'SHORT' && observation.hourlyPosition < 100 - hourlyThreshold
    if (!approved) {
      activeRun = null
      continue
    }
    if (
      !activeRun
      || activeRun.direction !== observation.direction
      || observation.closeTime - activeRun.closeTime > FIVE_MINUTE_MS * 1.5
    ) {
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
    hourlyThreshold,
    longCapturedRangePercent,
    shortCapturedRangePercent,
    balancedCapturePercent: Math.min(longCapturedRangePercent, shortCapturedRangePercent),
    totalCapturedRangePercent: longCapturedRangePercent + shortCapturedRangePercent,
  }
}

function compareHourlyCandidates(
  left: ReturnType<typeof evaluateHourlyThreshold>,
  right: ReturnType<typeof evaluateHourlyThreshold>,
  currentThreshold: number,
): number {
  const balancedDifference = right.balancedCapturePercent - left.balancedCapturePercent
  if (Math.abs(balancedDifference) > 1e-12) return balancedDifference
  const totalDifference = right.totalCapturedRangePercent - left.totalCapturedRangePercent
  if (Math.abs(totalDifference) > 1e-12) return totalDifference
  return Math.abs(left.hourlyThreshold - currentThreshold)
    - Math.abs(right.hourlyThreshold - currentThreshold)
}

export async function optimizeAutoSideThresholds(
  dailyChart: ForexChartData,
  hourlyChart: ForexChartData,
  currentThresholds: AutoSideThresholds,
  onProgress: (progress: AutoSideOptimizationProgress) => void = () => {},
): Promise<AutoSideOptimizationResult> {
  onProgress({ stage: 'Preparing candle-based volatility ranges', percent: 2 })
  const daily = await dailyObservations(dailyChart.candles, onProgress)
  const dailySeries = candleSeries(completedCandles(dailyChart.candles, 'daily'))
  const hourly = hourlyObservations(hourlyChart.candles, dailySeries)
  const hasBothDailyDirections = daily.observations.some(({ direction }) => direction === 'LONG')
    && daily.observations.some(({ direction }) => direction === 'SHORT')
  const hasBothHourlyDirections = hourly.some(({ direction }) => direction === 'LONG')
    && hourly.some(({ direction }) => direction === 'SHORT')
  if (!hasBothDailyDirections || !hasBothHourlyDirections) {
    onProgress({ stage: 'Insufficient complete candles in both directions', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: 'More complete Daily and 5-minute candles with both upward and downward moves are required.',
    }
  }

  onProgress({ stage: 'Phase 1/2 · minimizing Daily neutral overlap', percent: 22 })
  const dailyCandidates: DailyCandidate[] = []
  for (let threshold = 0; threshold <= 50; threshold += 1) {
    dailyCandidates.push(evaluateDailyThreshold(daily.observations, threshold))
    if ((threshold + 1) % PROGRESS_UPDATE_INTERVAL === 0 || threshold === 50) {
      onProgress({
        stage: `Phase 1/2 · Daily overlap candidates (${threshold + 1}/51)`,
        percent: 22 + (threshold + 1) / 51 * 28,
      })
      await yieldToBrowser()
    }
  }
  const bestDaily = [...dailyCandidates].sort((left, right) => (
    compareDailyCandidates(left, right, currentThresholds.dailyThreshold)
  ))[0]
  if (!bestDaily) throw new Error('No valid Daily volatility threshold could be calculated.')

  onProgress({ stage: 'Phase 2/2 · maximizing directional 5-minute candle ranges', percent: 52 })
  const hourlyCandidates: Array<ReturnType<typeof evaluateHourlyThreshold>> = []
  for (let threshold = 0; threshold <= 100; threshold += 1) {
    hourlyCandidates.push(evaluateHourlyThreshold(
      hourly,
      bestDaily.dailyThreshold,
      threshold,
    ))
    if ((threshold + 1) % PROGRESS_UPDATE_INTERVAL === 0 || threshold === 100) {
      onProgress({
        stage: `Phase 2/2 · 5-minute range candidates (${threshold + 1}/101)`,
        percent: 52 + (threshold + 1) / 101 * 43,
      })
      await yieldToBrowser()
    }
  }
  const bestHourly = [...hourlyCandidates].sort((left, right) => (
    compareHourlyCandidates(left, right, currentThresholds.hourlyThreshold)
  ))[0]
  if (!bestHourly) throw new Error('No valid 5-minute volatility threshold could be calculated.')
  const dailyDirectionalAccuracyPercent = bestDaily.directionalAccuracyPercent
  onProgress({ stage: 'Candle-based optimization complete', percent: 100 })
  return {
    dailyThreshold: bestDaily.dailyThreshold,
    hourlyThreshold: bestHourly.hourlyThreshold,
    method: 'price-ranges',
    dailyOverlapSamples: bestDaily.overlapSamples,
    dailySamples: daily.sampleCount,
    dailyDirectionalAccuracyPercent,
    evaluatedHourlyMoves: hourly.length,
    longCapturedRangePercent: bestHourly.longCapturedRangePercent,
    shortCapturedRangePercent: bestHourly.shortCapturedRangePercent,
  }
}
