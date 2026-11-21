import type { ForexChartData } from '../components/ForexChart'

export type AutoSideOptimizationProgress = {
  stage: string
  percent: number
}

export type AutoSideThresholds = {
  dailyLongMin: number
  dailyShortMax: number
  hourlyLongMin: number
  hourlyShortMax: number
}

export type AutoSideThresholdKey = keyof AutoSideThresholds

export type AutoSideThresholdBounds = Record<AutoSideThresholdKey, {
  min: number
  max: number
}>

export type AutoSideOptimizationMetrics = {
  samples: number
  longSignals: number
  shortSignals: number
  falseSignalPercent: number | null
  balancedF1Percent: number
}

export type AutoSideOptimizationResult = AutoSideThresholds & (
  | {
    method: 'joint-next-hour'
    training: AutoSideOptimizationMetrics
    validation: AutoSideOptimizationMetrics
    evaluatedCandidates: number
    coarseStepPercent: number
    fineStepPercent: number
  }
  | {
    method: 'current-settings'
    reason: string
  }
)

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

type HourlyObservation = {
  dailyPosition: number
  hourlyPosition: number
  outcome: 'LONG' | 'SHORT' | 'FLAT'
}

type CandidateResult = {
  thresholds: AutoSideThresholds
  metrics: AutoSideOptimizationMetrics
  signalCount: number
  thresholdDistance: number
}

type PositionSideMasks = {
  long: Uint32Array
  short: Uint32Array
}

type ThresholdSearchContext = {
  observations: HourlyObservation[]
  wordCount: number
  longOutcomes: Uint32Array
  shortOutcomes: Uint32Array
  longOutcomeCount: number
  shortOutcomeCount: number
  dailyMasks: Map<string, PositionSideMasks>
  hourlyMasks: Map<string, PositionSideMasks>
}

const DAY_MS = 24 * 60 * 60 * 1000
const HOUR_MS = 60 * 60 * 1000
const PROGRESS_UPDATE_INTERVAL = 8
const COARSE_STEP_PERCENT = 5
const FINE_RADIUS_PERCENT = 4
const MIN_TRAINING_OUTCOMES_PER_SIDE = 5
const MIN_TRAINING_SIGNALS_PER_SIDE = 3
const MIN_VALIDATION_OUTCOMES_PER_SIDE = 2
const TOP_COARSE_CANDIDATES = 8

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
  const duration = period === 'daily' ? DAY_MS : HOUR_MS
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

export function classifyAutoSidePosition(
  dailyPosition: number,
  hourlyPosition: number,
  thresholds: AutoSideThresholds,
): 'LONG' | 'SHORT' | null {
  if (![dailyPosition, hourlyPosition].every(Number.isFinite)) return null
  const dailyLong = dailyPosition > thresholds.dailyLongMin
  const dailyShort = dailyPosition < thresholds.dailyShortMax
  if (dailyLong === dailyShort) return null
  const hourlyLong = hourlyPosition > thresholds.hourlyLongMin
  const hourlyShort = hourlyPosition < thresholds.hourlyShortMax
  if (dailyLong && hourlyLong) return 'LONG'
  if (dailyShort && hourlyShort) return 'SHORT'
  return null
}

async function hourlyObservations(
  hourlyCandles: ForexChartData['candles'],
  dailySeries: CompletedCandleSeries,
  onProgress: (progress: AutoSideOptimizationProgress) => void,
): Promise<HourlyObservation[]> {
  const candles = completedCandles(hourlyCandles, 'hourly')
  const series = candleSeries(candles)
  const observations: HourlyObservation[] = []
  for (let index = 0; index < candles.length - 1; index += 1) {
    const candle = candles[index]
    const dailyPosition = historicalPosition(candle.close, candle.closeTime, dailySeries, 'daily')
    const hourlyPosition = historicalPosition(candle.close, candle.closeTime, series, 'hourly')
    if (dailyPosition !== null && hourlyPosition !== null) {
      const nextCandle = candles[index + 1]
      const nextReturn = nextCandle.close / nextCandle.open - 1
      observations.push({
        dailyPosition,
        hourlyPosition,
        outcome: nextReturn > 0 ? 'LONG' : nextReturn < 0 ? 'SHORT' : 'FLAT',
      })
    }
    if (index % PROGRESS_UPDATE_INTERVAL === 0 || index === candles.length - 2) {
      onProgress({
        stage: `Preparing next-H1 observations (${index + 1}/${candles.length - 1})`,
        percent: candles.length > 1 ? 5 + (index + 1) / (candles.length - 1) * 15 : 20,
      })
      await yieldToBrowser()
    }
  }
  return observations
}

export function evaluateAutoSideThresholds(
  observations: HourlyObservation[],
  thresholds: AutoSideThresholds,
): AutoSideOptimizationMetrics {
  return scoreThresholds(createThresholdSearchContext(observations), thresholds)
}

function compareCandidates(left: CandidateResult, right: CandidateResult): number {
  const scoreDifference = right.metrics.balancedF1Percent - left.metrics.balancedF1Percent
  if (Math.abs(scoreDifference) > 1e-12) return scoreDifference
  const leftFalseSignals = left.metrics.falseSignalPercent ?? 100
  const rightFalseSignals = right.metrics.falseSignalPercent ?? 100
  if (leftFalseSignals !== rightFalseSignals) return leftFalseSignals - rightFalseSignals
  if (left.signalCount !== right.signalCount) return right.signalCount - left.signalCount
  return left.thresholdDistance - right.thresholdDistance
}

function thresholdValues(
  bounds: AutoSideThresholdBounds[AutoSideThresholdKey],
  step: number,
): number[] {
  const values = [bounds.min]
  for (let value = bounds.min + step; value < bounds.max; value += step) {
    values.push(value)
  }
  if (bounds.max !== bounds.min) values.push(bounds.max)
  return values
}

function thresholdPairs(
  shortBounds: AutoSideThresholdBounds['dailyShortMax'],
  longBounds: AutoSideThresholdBounds['dailyLongMin'],
  step: number,
): Array<[number, number]> {
  const pairs: Array<[number, number]> = []
  for (const shortMax of thresholdValues(shortBounds, step)) {
    for (const longMin of thresholdValues(longBounds, step)) {
      if (shortMax <= longMin) pairs.push([shortMax, longMin])
    }
  }
  return pairs
}

function thresholdKey(thresholds: AutoSideThresholds): string {
  return [
    thresholds.dailyShortMax,
    thresholds.dailyLongMin,
    thresholds.hourlyShortMax,
    thresholds.hourlyLongMin,
  ].join(':')
}

function makeCandidate(
  context: ThresholdSearchContext,
  thresholds: AutoSideThresholds,
  currentThresholds: AutoSideThresholds,
): CandidateResult {
  const metrics = scoreThresholds(context, thresholds)
  return {
    thresholds,
    metrics,
    signalCount: metrics.longSignals + metrics.shortSignals,
    thresholdDistance: (
      Math.abs(thresholds.dailyLongMin - currentThresholds.dailyLongMin)
      + Math.abs(thresholds.dailyShortMax - currentThresholds.dailyShortMax)
      + Math.abs(thresholds.hourlyLongMin - currentThresholds.hourlyLongMin)
      + Math.abs(thresholds.hourlyShortMax - currentThresholds.hourlyShortMax)
    ),
  }
}

function outcomeCount(observations: HourlyObservation[], outcome: 'LONG' | 'SHORT'): number {
  return observations.filter((item) => item.outcome === outcome).length
}

function fineValues(
  value: number,
  bounds: AutoSideThresholdBounds[AutoSideThresholdKey],
): number[] {
  return [...new Set(Array.from(
    { length: FINE_RADIUS_PERCENT * 2 + 1 },
    (_, index) => Math.max(bounds.min, Math.min(bounds.max, value - FINE_RADIUS_PERCENT + index)),
  ))]
}

function createThresholdSearchContext(observations: HourlyObservation[]): ThresholdSearchContext {
  const wordCount = Math.ceil(observations.length / 32)
  const longOutcomes = new Uint32Array(wordCount)
  const shortOutcomes = new Uint32Array(wordCount)
  let longOutcomeCount = 0
  let shortOutcomeCount = 0
  observations.forEach((observation, index) => {
    const word = index >>> 5
    const bit = 1 << (index & 31)
    if (observation.outcome === 'LONG') {
      longOutcomes[word] |= bit
      longOutcomeCount += 1
    } else if (observation.outcome === 'SHORT') {
      shortOutcomes[word] |= bit
      shortOutcomeCount += 1
    }
  })
  return {
    observations,
    wordCount,
    longOutcomes,
    shortOutcomes,
    longOutcomeCount,
    shortOutcomeCount,
    dailyMasks: new Map(),
    hourlyMasks: new Map(),
  }
}

function positionMasks(
  context: ThresholdSearchContext,
  period: 'daily' | 'hourly',
  shortMax: number,
  longMin: number,
): PositionSideMasks {
  const cache = period === 'daily' ? context.dailyMasks : context.hourlyMasks
  const key = `${shortMax}:${longMin}`
  const cached = cache.get(key)
  if (cached) return cached

  const masks: PositionSideMasks = {
    long: new Uint32Array(context.wordCount),
    short: new Uint32Array(context.wordCount),
  }
  context.observations.forEach((observation, index) => {
    const position = period === 'daily'
      ? observation.dailyPosition
      : observation.hourlyPosition
    const long = position > longMin
    const short = position < shortMax
    const bit = 1 << (index & 31)
    if (period !== 'daily' || long !== short) {
      if (long) masks.long[index >>> 5] |= bit
      if (short) masks.short[index >>> 5] |= bit
    }
  })
  cache.set(key, masks)
  return masks
}

function countBits32(value: number): number {
  let bits = value - ((value >>> 1) & 0x55555555)
  bits = (bits & 0x33333333) + ((bits >>> 2) & 0x33333333)
  return (((bits + (bits >>> 4)) & 0x0f0f0f0f) * 0x01010101) >>> 24
}

function scoreThresholds(
  context: ThresholdSearchContext,
  thresholds: AutoSideThresholds,
): AutoSideOptimizationMetrics {
  const daily = positionMasks(
    context,
    'daily',
    thresholds.dailyShortMax,
    thresholds.dailyLongMin,
  )
  const hourly = positionMasks(
    context,
    'hourly',
    thresholds.hourlyShortMax,
    thresholds.hourlyLongMin,
  )
  let trueLong = 0
  let longSignals = 0
  let trueShort = 0
  let shortSignals = 0
  for (let index = 0; index < context.wordCount; index += 1) {
    const longMask = daily.long[index] & hourly.long[index]
    const shortMask = daily.short[index] & hourly.short[index]
    longSignals += countBits32(longMask)
    trueLong += countBits32(longMask & context.longOutcomes[index])
    shortSignals += countBits32(shortMask)
    trueShort += countBits32(shortMask & context.shortOutcomes[index])
  }
  const falseLong = longSignals - trueLong
  const falseShort = shortSignals - trueShort
  const falseSignals = falseLong + falseShort
  const signals = longSignals + shortSignals
  const f1 = (truePositive: number, falsePositive: number, falseNegative: number) => (
    truePositive || falsePositive || falseNegative
      ? 2 * truePositive / (2 * truePositive + falsePositive + falseNegative) * 100
      : 0
  )
  return {
    samples: context.observations.length,
    longSignals,
    shortSignals,
    falseSignalPercent: signals ? falseSignals / signals * 100 : null,
    balancedF1Percent: (
      f1(trueLong, falseLong, context.longOutcomeCount - trueLong)
      + f1(trueShort, falseShort, context.shortOutcomeCount - trueShort)
    ) / 2,
  }
}

export async function optimizeAutoSideThresholds(
  dailyChart: ForexChartData,
  hourlyChart: ForexChartData,
  currentThresholds: AutoSideThresholds,
  searchBounds: AutoSideThresholdBounds,
  onProgress: (progress: AutoSideOptimizationProgress) => void = () => {},
): Promise<AutoSideOptimizationResult> {
  onProgress({ stage: 'Preparing next-H1 candle observations', percent: 2 })
  const dailySeries = candleSeries(completedCandles(dailyChart.candles, 'daily'))
  const observations = await hourlyObservations(
    hourlyChart.candles,
    dailySeries,
    onProgress,
  )
  const splitIndex = Math.floor(observations.length * 0.8)
  const training = observations.slice(0, splitIndex)
  const validation = observations.slice(splitIndex)
  if (
    outcomeCount(training, 'LONG') < MIN_TRAINING_OUTCOMES_PER_SIDE
    || outcomeCount(training, 'SHORT') < MIN_TRAINING_OUTCOMES_PER_SIDE
    || outcomeCount(validation, 'LONG') < MIN_VALIDATION_OUTCOMES_PER_SIDE
    || outcomeCount(validation, 'SHORT') < MIN_VALIDATION_OUTCOMES_PER_SIDE
  ) {
    onProgress({ stage: 'Insufficient next-hour moves in train/validation periods', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: 'More completed H1 data with at least five moves each way in training and two each way in validation is required.',
    }
  }

  const dailyPairs = thresholdPairs(
    searchBounds.dailyShortMax,
    searchBounds.dailyLongMin,
    COARSE_STEP_PERCENT,
  )
  const hourlyPairs = thresholdPairs(
    searchBounds.hourlyShortMax,
    searchBounds.hourlyLongMin,
    COARSE_STEP_PERCENT,
  )
  if (!dailyPairs.length || !hourlyPairs.length) {
    onProgress({ stage: 'Search bounds have no non-overlapping LONG/SHORT cutoffs', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: 'Adjust the search bounds so each period can place the SHORT maximum at or below the LONG minimum.',
    }
  }
  const searchContext = createThresholdSearchContext(training)
  const coarseCandidateCount = dailyPairs.length * hourlyPairs.length
  const coarseTop: CandidateResult[] = []
  const evaluatedKeys = new Set<string>()
  let evaluatedCandidates = 0
  for (const [dailyShortMax, dailyLongMin] of dailyPairs) {
    for (const [hourlyShortMax, hourlyLongMin] of hourlyPairs) {
      const thresholds = { dailyLongMin, dailyShortMax, hourlyLongMin, hourlyShortMax }
      const candidate = makeCandidate(searchContext, thresholds, currentThresholds)
      evaluatedKeys.add(thresholdKey(thresholds))
      evaluatedCandidates += 1
      if (
        candidate.metrics.longSignals >= MIN_TRAINING_SIGNALS_PER_SIDE
        && candidate.metrics.shortSignals >= MIN_TRAINING_SIGNALS_PER_SIDE
      ) {
        coarseTop.push(candidate)
        coarseTop.sort(compareCandidates)
        if (coarseTop.length > TOP_COARSE_CANDIDATES) coarseTop.pop()
      }
      if (evaluatedCandidates % 256 === 0 || evaluatedCandidates === coarseCandidateCount) {
        onProgress({
          stage: `Joint 5% grid · ${evaluatedCandidates.toLocaleString()}/${coarseCandidateCount.toLocaleString()} combinations`,
          percent: 20 + evaluatedCandidates / coarseCandidateCount * 52,
        })
        await yieldToBrowser()
      }
    }
  }

  if (!coarseTop.length) {
    onProgress({ stage: 'No joint threshold combination met minimum signal counts', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: 'No Daily/Hourly combination produced at least three training signals in each direction.',
    }
  }

  let bestCandidate = coarseTop[0]
  const fineCandidates = new Set<string>()
  for (const coarse of coarseTop) {
    const dailyShortValues = fineValues(
      coarse.thresholds.dailyShortMax,
      searchBounds.dailyShortMax,
    )
    const dailyLongValues = fineValues(
      coarse.thresholds.dailyLongMin,
      searchBounds.dailyLongMin,
    )
    const hourlyShortValues = fineValues(
      coarse.thresholds.hourlyShortMax,
      searchBounds.hourlyShortMax,
    )
    const hourlyLongValues = fineValues(
      coarse.thresholds.hourlyLongMin,
      searchBounds.hourlyLongMin,
    )
    for (const dailyShortMax of dailyShortValues) {
      for (const dailyLongMin of dailyLongValues) {
        if (dailyShortMax > dailyLongMin) continue
        for (const hourlyShortMax of hourlyShortValues) {
          for (const hourlyLongMin of hourlyLongValues) {
            if (hourlyShortMax > hourlyLongMin) continue
            const thresholds = { dailyLongMin, dailyShortMax, hourlyLongMin, hourlyShortMax }
            const key = thresholdKey(thresholds)
            if (evaluatedKeys.has(key) || fineCandidates.has(key)) continue
            fineCandidates.add(key)
            const candidate = makeCandidate(searchContext, thresholds, currentThresholds)
            evaluatedCandidates += 1
            if (
              candidate.metrics.longSignals >= MIN_TRAINING_SIGNALS_PER_SIDE
              && candidate.metrics.shortSignals >= MIN_TRAINING_SIGNALS_PER_SIDE
              && compareCandidates(candidate, bestCandidate) < 0
            ) {
              bestCandidate = candidate
            }
            if (evaluatedCandidates % 256 === 0) {
              onProgress({
                stage: `Fine 1% search · ${fineCandidates.size.toLocaleString()} combinations`,
                percent: 72 + Math.min(
                  1,
                  fineCandidates.size / (TOP_COARSE_CANDIDATES * 6561),
                ) * 20,
              })
              await yieldToBrowser()
            }
          }
        }
      }
    }
  }

  onProgress({ stage: 'Scoring the untouched chronological holdout', percent: 95 })
  const trainingMetrics = evaluateAutoSideThresholds(training, bestCandidate.thresholds)
  const validationMetrics = evaluateAutoSideThresholds(validation, bestCandidate.thresholds)
  onProgress({ stage: 'Joint threshold optimization complete', percent: 100 })
  return {
    ...bestCandidate.thresholds,
    method: 'joint-next-hour',
    training: trainingMetrics,
    validation: validationMetrics,
    evaluatedCandidates,
    coarseStepPercent: COARSE_STEP_PERCENT,
    fineStepPercent: 1,
  }
}
