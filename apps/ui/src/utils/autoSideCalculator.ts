import type { ForexChartData } from '../components/ForexChart'

export type AutoSideOptimizationProgress = {
  stage: string
  percent: number
}

export type AutoSideTrendState = 'UP' | 'DOWN' | 'NEUTRAL'

export type AutoSideThresholds = {
  dailyLongMin: number
  dailyLongMax: number
  dailyShortMin: number
  dailyShortMax: number
  hourlyLongMin: number
  hourlyLongMax: number
  hourlyShortMin: number
  hourlyShortMax: number
}

export type AutoSideThresholdKey = keyof AutoSideThresholds
export const AUTO_SIDE_THRESHOLD_KEYS: AutoSideThresholdKey[] = [
  'dailyLongMin',
  'dailyLongMax',
  'dailyShortMin',
  'dailyShortMax',
  'hourlyLongMin',
  'hourlyLongMax',
  'hourlyShortMin',
  'hourlyShortMax',
]

export type AutoSideThresholdBounds = Record<AutoSideThresholdKey, {
  min: number
  max: number
}>

export type AutoSideCalculatorScope = {
  pair: string
  timeframe: string
  searchBounds: AutoSideThresholdBounds
  roundTripCostFraction?: number | null
}

export function autoSideCalculatorScopeMatches(
  calculation: AutoSideCalculatorScope | undefined,
  current: AutoSideCalculatorScope,
): boolean {
  return Boolean(calculation
    && calculation.pair === current.pair
    && calculation.timeframe === current.timeframe
    && AUTO_SIDE_THRESHOLD_KEYS.every((key) => (
      calculation.searchBounds[key].min === current.searchBounds[key].min
      && calculation.searchBounds[key].max === current.searchBounds[key].max
    )))
}

export type AutoSideOptimizationMetrics = {
  samples: number
  longSignals: number
  shortSignals: number
  neutralSignals: number
  longOutcomes: number
  shortOutcomes: number
  neutralOutcomes: number
  falseSignalPercent: number | null
  neutralRecallPercent: number
  coveragePercent: number
  balancedF1Percent: number
}

export type AutoSideStrategyTradeMetrics = {
  samples: number
  selectedTrades: number
  longSignals: number
  shortSignals: number
  longPivotAlignedTrades: number
  shortPivotAlignedTrades: number
  neutralSignals: number
  winningTrades: number
  winRatePercent: number | null
  longWinRatePercent: number | null
  shortWinRatePercent: number | null
  pivotAlignedTrades: number
  pivotPrecisionPercent: number | null
  pivotWinRatePercent: number | null
  netReturnPercent: number
  averageReturnPercent: number | null
  coveragePercent: number
}

export type AutoSideOptimizationResult = AutoSideThresholds & (
  | {
    method: 'joint-three-state'
    training: AutoSideOptimizationMetrics
    selection: AutoSideOptimizationMetrics[]
    validation: AutoSideOptimizationMetrics
    selectionFolds: number
    evaluatedCandidates: number
    coarseStepPercent: number
    fineStepPercent: number
  }
  | {
    method: 'strategy-pivot-trades'
    training: AutoSideStrategyTradeMetrics
    selection: AutoSideStrategyTradeMetrics[]
    validation: AutoSideStrategyTradeMetrics
    selectionFolds: number
    evaluatedCandidates: number
    pivotConfirmationBars: number
  }
  | {
    method: 'current-settings'
    reason: string
  }
)

export type AutoSideTrendCandle = {
  closeTime: number
  open: number
  high: number
  low: number
  close: number
}

type CompletedCandleSeries = {
  closeTimes: number[]
  opens: number[]
  highs: number[]
  lows: number[]
  closes: number[]
}

type HourlyObservation = {
  timestamp: number
  dailyPosition: number
  hourlyPosition: number
  dailyTrend: AutoSideTrendState
  hourlyTrend: AutoSideTrendState
  outcome: AutoSideTrendState
}

export type AutoSideStrategyTradeObservation = {
  timestamp: number
  exitTimestamp: number
  labelEndTimestamp: number
  dailyPosition: number
  hourlyPosition: number
  dailyTrend: AutoSideTrendState
  hourlyTrend: AutoSideTrendState
  side: 'LONG' | 'SHORT'
  netReturnPercent: number
  pivotAligned: boolean
}

type StrategyTradeSearchContext = {
  observations: AutoSideStrategyTradeObservation[]
}

type CandidateResult = {
  thresholds: AutoSideThresholds
  metrics: AutoSideOptimizationMetrics
  foldMetrics: AutoSideOptimizationMetrics[]
  signalCount: number
  thresholdDistance: number
}

type StrategyTradeCandidate = {
  thresholds: AutoSideThresholds
  metrics: AutoSideStrategyTradeMetrics
  foldMetrics: AutoSideStrategyTradeMetrics[]
  thresholdDistance: number
}

type PositionSideMasks = {
  long: Uint32Array
  short: Uint32Array
}

type ThresholdSearchContext = {
  observations: HourlyObservation[]
  wordCount: number
  allObservations: Uint32Array
  longOutcomes: Uint32Array
  shortOutcomes: Uint32Array
  neutralOutcomes: Uint32Array
  dailyLongTrends: Uint32Array
  dailyShortTrends: Uint32Array
  hourlyLongTrends: Uint32Array
  hourlyShortTrends: Uint32Array
  longOutcomeCount: number
  shortOutcomeCount: number
  neutralOutcomeCount: number
  dailyMasks: Map<string, PositionSideMasks>
  hourlyMasks: Map<string, PositionSideMasks>
}

const DAY_MS = 24 * 60 * 60 * 1000
const HOUR_MS = 60 * 60 * 1000
const PROGRESS_UPDATE_INTERVAL = 8
const COARSE_STEP_PERCENT = 5
const COARSE_SEED_COUNT = 8
const COARSE_SWEEPS = 3
const FINE_RADIUS_PERCENT = 4
const FINE_SWEEPS = 1
const MIN_TRAINING_OUTCOMES_PER_SIDE = 5
const MIN_TRAINING_SIGNALS_PER_SIDE = 3
const MIN_STRATEGY_SELECTION_SIGNALS_PER_SIDE = 1
const MIN_VALIDATION_OUTCOMES_PER_SIDE = 2
const LABEL_HORIZON_HOURS = 4
const PIVOT_CONFIRMATION_BARS = 5
const MIN_PIVOT_PROMINENCE_ATR = 0.5
const MAX_PIVOT_ENTRY_DISTANCE_ATR = 0.75
const NEUTRAL_VOLATILITY_MULTIPLIER = 0.25
const TREND_SLOPE_THRESHOLD_ATR = 0.25
const TOP_COARSE_CANDIDATES = 4
const THRESHOLD_INTERVALS: ReadonlyArray<readonly [AutoSideThresholdKey, AutoSideThresholdKey]> = [
  ['dailyLongMin', 'dailyLongMax'],
  ['dailyShortMin', 'dailyShortMax'],
  ['hourlyLongMin', 'hourlyLongMax'],
  ['hourlyShortMin', 'hourlyShortMax'],
] as const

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

function atrLast(candles: AutoSideTrendCandle[], period = 14): number | null {
  if (candles.length < period + 1) return null
  const trueRanges: number[] = []
  for (let index = 1; index < candles.length; index += 1) {
    const candle = candles[index]
    const previousClose = candles[index - 1].close
    trueRanges.push(Math.max(
      candle.high - candle.low,
      Math.abs(candle.high - previousClose),
      Math.abs(candle.low - previousClose),
    ))
  }
  const recent = trueRanges.slice(-period)
  return recent.every(Number.isFinite)
    ? recent.reduce((total, value) => total + value, 0) / period
    : null
}

export function labelSwingPivot(
  candles: AutoSideTrendCandle[],
  pivotIndex: number,
): 'LONG' | 'SHORT' | null {
  if (
    pivotIndex < PIVOT_CONFIRMATION_BARS
    || pivotIndex + PIVOT_CONFIRMATION_BARS >= candles.length
  ) return null

  const pivot = candles[pivotIndex]
  const left = candles.slice(pivotIndex - PIVOT_CONFIRMATION_BARS, pivotIndex)
  const right = candles.slice(pivotIndex + 1, pivotIndex + PIVOT_CONFIRMATION_BARS + 1)
  const window = [...left, pivot, ...right]
  const lowest = Math.min(...window.map((candle) => candle.low))
  const highest = Math.max(...window.map((candle) => candle.high))
  const isUniqueLow = pivot.low === lowest
    && window.filter((candle) => candle.low === lowest).length === 1
  const isUniqueHigh = pivot.high === highest
    && window.filter((candle) => candle.high === highest).length === 1
  if (isUniqueLow === isUniqueHigh) return null

  const atr = atrLast(candles.slice(0, pivotIndex + 1))
  if (atr === null || atr <= 0) return null
  const leftMove = isUniqueLow
    ? Math.max(...left.map((candle) => candle.high)) - pivot.low
    : pivot.high - Math.min(...left.map((candle) => candle.low))
  const rightMove = isUniqueLow
    ? Math.max(...right.map((candle) => candle.high)) - pivot.low
    : pivot.high - Math.min(...right.map((candle) => candle.low))
  if (
    leftMove < MIN_PIVOT_PROMINENCE_ATR * atr
    || rightMove < MIN_PIVOT_PROMINENCE_ATR * atr
  ) return null

  return isUniqueLow ? 'LONG' : 'SHORT'
}

export function classifyAutoSideTrend(candles: AutoSideTrendCandle[]): {
  state: AutoSideTrendState
  score: number | null
} {
  const closes = candles.map((candle) => candle.close)
  if (closes.length < 25 || closes.some((value) => !Number.isFinite(value))) {
    return { state: 'NEUTRAL', score: null }
  }
  const currentEma = emaLast(closes, 20)
  const previousEma = emaLast(closes.slice(0, -5), 20)
  const atr = atrLast(candles)
  if (currentEma === null || previousEma === null || atr === null || atr <= 0) {
    return { state: 'NEUTRAL', score: null }
  }
  const score = (currentEma - previousEma) / atr
  if (!Number.isFinite(score)) return { state: 'NEUTRAL', score: null }
  return {
    state: score > TREND_SLOPE_THRESHOLD_ATR
      ? 'UP'
      : score < -TREND_SLOPE_THRESHOLD_ATR ? 'DOWN' : 'NEUTRAL',
    score,
  }
}

function completedCandles(
  candles: ForexChartData['candles'],
  period: 'daily' | 'hourly',
): AutoSideTrendCandle[] {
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

function candleSeries(candles: AutoSideTrendCandle[]): CompletedCandleSeries {
  return {
    closeTimes: candles.map((candle) => candle.closeTime),
    opens: candles.map((candle) => candle.open),
    highs: candles.map((candle) => candle.high),
    lows: candles.map((candle) => candle.low),
    closes: candles.map((candle) => candle.close),
  }
}

function candlesAt(series: CompletedCandleSeries, end: number): AutoSideTrendCandle[] {
  return Array.from({ length: end }, (_, index) => ({
    closeTime: series.closeTimes[index],
    open: series.opens[index],
    high: series.highs[index],
    low: series.lows[index],
    close: series.closes[index],
  }))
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
    && dailyPosition < thresholds.dailyLongMax
  const dailyShort = dailyPosition > thresholds.dailyShortMin
    && dailyPosition < thresholds.dailyShortMax
  if (dailyLong === dailyShort) return null
  const hourlyLong = hourlyPosition > thresholds.hourlyLongMin
    && hourlyPosition < thresholds.hourlyLongMax
  const hourlyShort = hourlyPosition > thresholds.hourlyShortMin
    && hourlyPosition < thresholds.hourlyShortMax
  if (hourlyLong === hourlyShort) return null
  if (dailyLong && hourlyLong) return 'LONG'
  if (dailyShort && hourlyShort) return 'SHORT'
  return null
}

async function hourlyObservations(
  hourlyCandles: ForexChartData['candles'],
  dailySeries: CompletedCandleSeries,
  roundTripCostFraction: number,
  onProgress: (progress: AutoSideOptimizationProgress) => void,
): Promise<HourlyObservation[]> {
  const candles = completedCandles(hourlyCandles, 'hourly')
  const series = candleSeries(candles)
  const observations: HourlyObservation[] = []
  for (let index = 0; index < candles.length - LABEL_HORIZON_HOURS; index += 1) {
    const candle = candles[index]
    const dailyPosition = historicalPosition(candle.close, candle.closeTime, dailySeries, 'daily')
    const hourlyPosition = historicalPosition(candle.close, candle.closeTime, series, 'hourly')
    const dailyTrend = classifyAutoSideTrend(
      candlesAt(dailySeries, completedCandleCount(dailySeries, candle.closeTime)),
    )
    const hourlyTrend = classifyAutoSideTrend(candles.slice(0, index + 1))
    const hourlyHistory = candles.slice(index, index + LABEL_HORIZON_HOURS + 1)
    const contiguous = hourlyHistory.length === LABEL_HORIZON_HOURS + 1
      && hourlyHistory.slice(1).every((next, offset) => (
        next.closeTime - hourlyHistory[offset].closeTime === HOUR_MS
      ))
    const atr = atrLast(candles.slice(0, index + 1))
    if (
      dailyPosition !== null
      && hourlyPosition !== null
      && dailyTrend.score !== null
      && hourlyTrend.score !== null
      && contiguous
      && atr !== null
    ) {
      const future = candles.slice(index + 1, index + LABEL_HORIZON_HOURS + 1)
      const forwardReturn = Math.log(future[future.length - 1].close / future[0].open)
      const volatilityBand = NEUTRAL_VOLATILITY_MULTIPLIER
        * atr / candle.close * Math.sqrt(LABEL_HORIZON_HOURS)
      const neutralBand = Math.max(roundTripCostFraction, volatilityBand)
      observations.push({
        timestamp: candle.closeTime,
        dailyPosition,
        hourlyPosition,
        dailyTrend: dailyTrend.state,
        hourlyTrend: hourlyTrend.state,
        outcome: forwardReturn > neutralBand
          ? 'UP'
          : forwardReturn < -neutralBand ? 'DOWN' : 'NEUTRAL',
      })
    }
    if (
      index % PROGRESS_UPDATE_INTERVAL === 0
      || index === candles.length - LABEL_HORIZON_HOURS - 1
    ) {
      onProgress({
        stage: `Preparing four-hour trend labels (${index + 1}/${candles.length - LABEL_HORIZON_HOURS})`,
        percent: candles.length > LABEL_HORIZON_HOURS
          ? 5 + (index + 1) / (candles.length - LABEL_HORIZON_HOURS) * 15
          : 20,
      })
      await yieldToBrowser()
    }
  }
  return observations
}

function strategyTradeObservations(
  signals: ForexChartData['signals'],
  dailySeries: CompletedCandleSeries,
  hourlyChart: ForexChartData,
  roundTripCostFraction: number,
): AutoSideStrategyTradeObservation[] {
  const candles = completedCandles(hourlyChart.candles, 'hourly')
  const hourlySeries = candleSeries(candles)
  const orderedSignals = signals
    .map((signal, index) => ({
      signal,
      index,
      timestamp: Date.parse(signal.signalTime ?? signal.time),
    }))
    .filter(({ timestamp }) => Number.isFinite(timestamp))
    .sort((left, right) => (
      left.timestamp - right.timestamp
      || Number(left.signal.signalType.startsWith('entry_'))
        - Number(right.signal.signalType.startsWith('entry_'))
      || left.index - right.index
    ))
  const observations: AutoSideStrategyTradeObservation[] = []
  let openTrade: Omit<AutoSideStrategyTradeObservation, 'exitTimestamp' | 'netReturnPercent'> & {
    entryPrice: number
  } | null = null

  const closeTrade = (exitPrice: number, exitTimestamp: number) => {
    if (!openTrade || !Number.isFinite(exitPrice) || exitPrice <= 0) return
    const grossReturnPercent = openTrade.side === 'LONG'
      ? (exitPrice / openTrade.entryPrice - 1) * 100
      : (openTrade.entryPrice - exitPrice) / openTrade.entryPrice * 100
    const netReturnPercent = grossReturnPercent - roundTripCostFraction * 100
    if (Number.isFinite(netReturnPercent) && exitTimestamp > openTrade.timestamp) {
      observations.push({
        timestamp: openTrade.timestamp,
        labelEndTimestamp: openTrade.labelEndTimestamp,
        dailyPosition: openTrade.dailyPosition,
        hourlyPosition: openTrade.hourlyPosition,
        dailyTrend: openTrade.dailyTrend,
        hourlyTrend: openTrade.hourlyTrend,
        side: openTrade.side,
        pivotAligned: openTrade.pivotAligned,
        exitTimestamp,
        netReturnPercent,
      })
    }
    openTrade = null
  }

  orderedSignals.forEach(({ signal, timestamp }) => {
    const price = Number(signal.price)
    if (!Number.isFinite(price) || price <= 0) return
    if (signal.signalType === 'entry_long' || signal.signalType === 'entry_short') {
      if (signal.repeat) return
      const side = signal.signalType === 'entry_long' ? 'LONG' : 'SHORT'
      if (openTrade?.side === side) return
      if (openTrade) closeTrade(price, timestamp)

      const dailyEnd = completedCandleCount(dailySeries, timestamp)
      const hourlyEnd = completedCandleCount(hourlySeries, timestamp)
      const dailyCandles = candlesAt(dailySeries, dailyEnd)
      const hourlyCandles = candles.slice(0, hourlyEnd)
      const dailyPosition = historicalPosition(price, timestamp, dailySeries, 'daily')
      const hourlyPosition = historicalPosition(price, timestamp, hourlySeries, 'hourly')
      const dailyTrend = classifyAutoSideTrend(dailyCandles)
      const hourlyTrend = classifyAutoSideTrend(hourlyCandles)
      const pivotIndex = hourlyEnd - 1
      if (
        dailyPosition === null
        || hourlyPosition === null
        || dailyTrend.score === null
        || hourlyTrend.score === null
        || pivotIndex < PIVOT_CONFIRMATION_BARS
        || pivotIndex + PIVOT_CONFIRMATION_BARS >= candles.length
      ) return

      const pivotSide = labelSwingPivot(candles, pivotIndex)
      const pivot = candles[pivotIndex]
      const pivotAtr = atrLast(candles.slice(0, pivotIndex + 1))
      const pivotPrice = side === 'LONG' ? pivot.low : pivot.high
      const pivotAligned = pivotSide === side
        && pivotAtr !== null
        && Math.abs(price - pivotPrice) <= MAX_PIVOT_ENTRY_DISTANCE_ATR * pivotAtr
      openTrade = {
        timestamp,
        labelEndTimestamp: timestamp + (PIVOT_CONFIRMATION_BARS + 1) * HOUR_MS,
        dailyPosition,
        hourlyPosition,
        dailyTrend: dailyTrend.state,
        hourlyTrend: hourlyTrend.state,
        side,
        pivotAligned,
        entryPrice: price,
      }
      return
    }

    const exitSide = signal.signalType === 'exit_long' ? 'LONG' : 'SHORT'
    if (openTrade?.side === exitSide) closeTrade(price, timestamp)
  })

  return observations
}

export function buildAutoSideStrategyTradeObservations(
  dailyChart: ForexChartData,
  hourlyChart: ForexChartData,
  strategySignals: ForexChartData['signals'],
  roundTripCostFraction = 0,
): AutoSideStrategyTradeObservation[] {
  if (!Number.isFinite(roundTripCostFraction) || roundTripCostFraction < 0) {
    throw new RangeError('Estimated round-trip cost must be a non-negative finite fraction.')
  }
  return strategyTradeObservations(
    strategySignals,
    candleSeries(completedCandles(dailyChart.candles, 'daily')),
    hourlyChart,
    roundTripCostFraction,
  )
}

export function evaluateAutoSideThresholds(
  observations: HourlyObservation[],
  thresholds: AutoSideThresholds,
): AutoSideOptimizationMetrics {
  return scoreThresholds(createThresholdSearchContext(observations), thresholds)
}

function compareCandidates(left: CandidateResult, right: CandidateResult): number {
  const leftSignalDeficit = Math.max(
    0,
    MIN_TRAINING_SIGNALS_PER_SIDE - left.metrics.longSignals,
  ) + Math.max(0, MIN_TRAINING_SIGNALS_PER_SIDE - left.metrics.shortSignals)
  const rightSignalDeficit = Math.max(
    0,
    MIN_TRAINING_SIGNALS_PER_SIDE - right.metrics.longSignals,
  ) + Math.max(0, MIN_TRAINING_SIGNALS_PER_SIDE - right.metrics.shortSignals)
  if (leftSignalDeficit !== rightSignalDeficit) return leftSignalDeficit - rightSignalDeficit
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

function thresholdIntervals(
  minBounds: AutoSideThresholdBounds[AutoSideThresholdKey],
  maxBounds: AutoSideThresholdBounds[AutoSideThresholdKey],
  step: number,
): Array<[number, number]> {
  const intervals: Array<[number, number]> = []
  for (const minimum of thresholdValues(minBounds, step)) {
    for (const maximum of thresholdValues(maxBounds, step)) {
      if (minimum < maximum) intervals.push([minimum, maximum])
    }
  }
  return intervals
}

function thresholdKey(thresholds: AutoSideThresholds): string {
  return AUTO_SIDE_THRESHOLD_KEYS.map((key) => thresholds[key]).join(':')
}

function validIntervals(thresholds: AutoSideThresholds): boolean {
  return THRESHOLD_INTERVALS.every(([minimumKey, maximumKey]) => (
    thresholds[minimumKey] < thresholds[maximumKey]
  ))
}

function candidateMeetsSignalMinimums(candidate: CandidateResult): boolean {
  return candidate.foldMetrics.every((metrics) => (
    metrics.longSignals >= MIN_TRAINING_SIGNALS_PER_SIDE
      && metrics.shortSignals >= MIN_TRAINING_SIGNALS_PER_SIDE
  ))
}

function aggregateFoldMetrics(foldMetrics: AutoSideOptimizationMetrics[]): AutoSideOptimizationMetrics {
  const samples = foldMetrics.reduce((total, metrics) => total + metrics.samples, 0)
  const longSignals = foldMetrics.reduce((total, metrics) => total + metrics.longSignals, 0)
  const shortSignals = foldMetrics.reduce((total, metrics) => total + metrics.shortSignals, 0)
  const neutralSignals = foldMetrics.reduce((total, metrics) => total + metrics.neutralSignals, 0)
  const longOutcomes = foldMetrics.reduce((total, metrics) => total + metrics.longOutcomes, 0)
  const shortOutcomes = foldMetrics.reduce((total, metrics) => total + metrics.shortOutcomes, 0)
  const neutralOutcomes = foldMetrics.reduce((total, metrics) => total + metrics.neutralOutcomes, 0)
  const directionalSignals = longSignals + shortSignals
  const falseDirectionalSignals = foldMetrics.reduce((total, metrics) => (
    total + (metrics.falseSignalPercent === null
      ? 0
      : metrics.falseSignalPercent * (metrics.longSignals + metrics.shortSignals) / 100)
  ), 0)
  const neutralTruePositives = foldMetrics.reduce((total, metrics) => (
    total + metrics.neutralRecallPercent * metrics.neutralOutcomes / 100
  ), 0)
  return {
    samples,
    longSignals,
    shortSignals,
    neutralSignals,
    longOutcomes,
    shortOutcomes,
    neutralOutcomes,
    falseSignalPercent: directionalSignals
      ? falseDirectionalSignals / directionalSignals * 100
      : null,
    neutralRecallPercent: neutralOutcomes
      ? neutralTruePositives / neutralOutcomes * 100
      : 0,
    coveragePercent: samples ? directionalSignals / samples * 100 : 0,
    balancedF1Percent: foldMetrics.length
      ? foldMetrics.reduce((total, metrics) => total + metrics.balancedF1Percent, 0) / foldMetrics.length
      : 0,
  }
}

function makeCandidate(
  contexts: ThresholdSearchContext[],
  thresholds: AutoSideThresholds,
  currentThresholds: AutoSideThresholds,
): CandidateResult {
  const foldMetrics = contexts.map((context) => scoreThresholds(context, thresholds))
  const metrics = aggregateFoldMetrics(foldMetrics)
  return {
    thresholds,
    metrics,
    foldMetrics,
    signalCount: metrics.longSignals + metrics.shortSignals,
    thresholdDistance: AUTO_SIDE_THRESHOLD_KEYS.reduce(
      (total, key) => total + Math.abs(thresholds[key] - currentThresholds[key]),
      0,
    ),
  }
}

function closestInterval(
  intervals: Array<[number, number]>,
  minimum: number,
  maximum: number,
): [number, number] {
  return intervals.reduce((best, candidate) => {
    const bestDistance = Math.abs(best[0] - minimum) + Math.abs(best[1] - maximum)
    const candidateDistance = Math.abs(candidate[0] - minimum) + Math.abs(candidate[1] - maximum)
    return candidateDistance < bestDistance ? candidate : best
  })
}

function outcomeCount(observations: HourlyObservation[], outcome: 'LONG' | 'SHORT'): number {
  const mappedOutcome = outcome === 'LONG' ? 'UP' : 'DOWN'
  return observations.filter((item) => item.outcome === mappedOutcome).length
}

function strategyTradeCount(
  observations: AutoSideStrategyTradeObservation[],
  side: 'LONG' | 'SHORT',
): number {
  return observations.filter((trade) => trade.side === side).length
}

export function hasMinimumAutoSideStrategyTrades(
  observations: AutoSideStrategyTradeObservation[],
  side: 'LONG' | 'SHORT',
  minimum: number,
): boolean {
  return strategyTradeCount(observations, side) >= minimum
}

export function hasMinimumAutoSideStrategySignalsAcrossFolds(
  folds: Array<Pick<AutoSideStrategyTradeMetrics, 'longSignals' | 'shortSignals'>>,
  minimum: number,
): boolean {
  return folds.length > 0
    && Number.isInteger(minimum)
    && minimum > 0
    && folds.reduce((total, fold) => total + fold.longSignals, 0) >= minimum
    && folds.reduce((total, fold) => total + fold.shortSignals, 0) >= minimum
}

function pivotTradeCount(
  observations: AutoSideStrategyTradeObservation[],
  side: 'LONG' | 'SHORT',
): number {
  return observations.filter((trade) => trade.side === side && trade.pivotAligned).length
}

function neutralOutcomeCount(observations: HourlyObservation[]): number {
  return observations.filter((item) => item.outcome === 'NEUTRAL').length
}

function scoreStrategyTrades(
  context: StrategyTradeSearchContext,
  thresholds: AutoSideThresholds,
): AutoSideStrategyTradeMetrics {
  let longSignals = 0
  let shortSignals = 0
  let longPivotAlignedTrades = 0
  let shortPivotAlignedTrades = 0
  let winningTrades = 0
  let pivotAlignedTrades = 0
  let pivotWinningTrades = 0
  let netReturnPercent = 0
  let longWins = 0
  let shortWins = 0
  for (const trade of context.observations) {
    const trend = trade.side === 'LONG' ? 'UP' : 'DOWN'
    if (
      trade.dailyTrend !== trend
      || trade.hourlyTrend !== trend
      || classifyAutoSidePosition(
        trade.dailyPosition,
        trade.hourlyPosition,
        thresholds,
      ) !== trade.side
    ) continue

    if (trade.side === 'LONG') longSignals += 1
    else shortSignals += 1
    netReturnPercent += trade.netReturnPercent
    if (trade.netReturnPercent > 0) {
      winningTrades += 1
      if (trade.side === 'LONG') longWins += 1
      else shortWins += 1
    }
    if (trade.pivotAligned) {
      pivotAlignedTrades += 1
      if (trade.side === 'LONG') longPivotAlignedTrades += 1
      else shortPivotAlignedTrades += 1
      if (trade.netReturnPercent > 0) pivotWinningTrades += 1
    }
  }
  const selectedTrades = longSignals + shortSignals
  return {
    samples: context.observations.length,
    selectedTrades,
    longSignals,
    shortSignals,
    longPivotAlignedTrades,
    shortPivotAlignedTrades,
    neutralSignals: context.observations.length - selectedTrades,
    winningTrades,
    winRatePercent: selectedTrades ? winningTrades / selectedTrades * 100 : null,
    longWinRatePercent: longSignals ? longWins / longSignals * 100 : null,
    shortWinRatePercent: shortSignals ? shortWins / shortSignals * 100 : null,
    pivotAlignedTrades,
    pivotPrecisionPercent: selectedTrades
      ? pivotAlignedTrades / selectedTrades * 100
      : null,
    pivotWinRatePercent: selectedTrades
      ? pivotWinningTrades / selectedTrades * 100
      : null,
    netReturnPercent,
    averageReturnPercent: selectedTrades ? netReturnPercent / selectedTrades : null,
    coveragePercent: context.observations.length
      ? selectedTrades / context.observations.length * 100
      : 0,
  }
}

function aggregateStrategyTradeMetrics(
  folds: AutoSideStrategyTradeMetrics[],
): AutoSideStrategyTradeMetrics {
  const sums = folds.reduce((total, fold) => ({
    samples: total.samples + fold.samples,
    selectedTrades: total.selectedTrades + fold.selectedTrades,
    longSignals: total.longSignals + fold.longSignals,
    shortSignals: total.shortSignals + fold.shortSignals,
    longPivotAlignedTrades: total.longPivotAlignedTrades + fold.longPivotAlignedTrades,
    shortPivotAlignedTrades: total.shortPivotAlignedTrades + fold.shortPivotAlignedTrades,
    neutralSignals: total.neutralSignals + fold.neutralSignals,
    winningTrades: total.winningTrades + fold.winningTrades,
    pivotAlignedTrades: total.pivotAlignedTrades + fold.pivotAlignedTrades,
    pivotWinningTrades: total.pivotWinningTrades
      + (fold.pivotWinRatePercent === null
        ? 0
        : fold.pivotWinRatePercent * fold.pivotAlignedTrades / 100),
    netReturnPercent: total.netReturnPercent + fold.netReturnPercent,
    longWins: total.longWins
      + (fold.longWinRatePercent === null ? 0 : fold.longWinRatePercent * fold.longSignals / 100),
    shortWins: total.shortWins
      + (fold.shortWinRatePercent === null ? 0 : fold.shortWinRatePercent * fold.shortSignals / 100),
  }), {
    samples: 0,
    selectedTrades: 0,
    longSignals: 0,
    shortSignals: 0,
    longPivotAlignedTrades: 0,
    shortPivotAlignedTrades: 0,
    neutralSignals: 0,
    winningTrades: 0,
    pivotAlignedTrades: 0,
    pivotWinningTrades: 0,
    netReturnPercent: 0,
    longWins: 0,
    shortWins: 0,
  })
  return {
    samples: sums.samples,
    selectedTrades: sums.selectedTrades,
    longSignals: sums.longSignals,
    shortSignals: sums.shortSignals,
    longPivotAlignedTrades: sums.longPivotAlignedTrades,
    shortPivotAlignedTrades: sums.shortPivotAlignedTrades,
    neutralSignals: sums.neutralSignals,
    winningTrades: sums.winningTrades,
    winRatePercent: sums.selectedTrades
      ? sums.winningTrades / sums.selectedTrades * 100
      : null,
    longWinRatePercent: sums.longSignals
      ? sums.longWins / sums.longSignals * 100
      : null,
    shortWinRatePercent: sums.shortSignals
      ? sums.shortWins / sums.shortSignals * 100
      : null,
    pivotAlignedTrades: sums.pivotAlignedTrades,
    pivotPrecisionPercent: sums.selectedTrades
      ? sums.pivotAlignedTrades / sums.selectedTrades * 100
      : null,
    pivotWinRatePercent: sums.pivotAlignedTrades
      ? sums.pivotWinningTrades / sums.pivotAlignedTrades * 100
      : null,
    netReturnPercent: sums.netReturnPercent,
    averageReturnPercent: sums.selectedTrades
      ? sums.netReturnPercent / sums.selectedTrades
      : null,
    coveragePercent: sums.samples ? sums.selectedTrades / sums.samples * 100 : 0,
  }
}

function makeStrategyTradeCandidate(
  contexts: StrategyTradeSearchContext[],
  thresholds: AutoSideThresholds,
  currentThresholds: AutoSideThresholds,
): StrategyTradeCandidate {
  const foldMetrics = contexts.map((context) => scoreStrategyTrades(context, thresholds))
  return {
    thresholds,
    metrics: aggregateStrategyTradeMetrics(foldMetrics),
    foldMetrics,
    thresholdDistance: AUTO_SIDE_THRESHOLD_KEYS.reduce(
      (total, key) => total + Math.abs(thresholds[key] - currentThresholds[key]),
      0,
    ),
  }
}

function compareStrategyTradeCandidates(
  left: StrategyTradeCandidate,
  right: StrategyTradeCandidate,
): number {
  const signalDeficit = (candidate: StrategyTradeCandidate) => (
    Math.max(
      0,
      MIN_STRATEGY_SELECTION_SIGNALS_PER_SIDE - candidate.metrics.longSignals,
    )
    + Math.max(
      0,
      MIN_STRATEGY_SELECTION_SIGNALS_PER_SIDE - candidate.metrics.shortSignals,
    )
  )
  const deficitDifference = signalDeficit(left) - signalDeficit(right)
  if (deficitDifference) return deficitDifference
  const pivotPrecisionDifference = (
    right.metrics.pivotPrecisionPercent ?? 0
  ) - (left.metrics.pivotPrecisionPercent ?? 0)
  if (Math.abs(pivotPrecisionDifference) > 1e-12) return pivotPrecisionDifference
  const pivotWinRateDifference = (
    right.metrics.pivotWinRatePercent ?? 0
  ) - (left.metrics.pivotWinRatePercent ?? 0)
  if (Math.abs(pivotWinRateDifference) > 1e-12) return pivotWinRateDifference
  const winRateDifference = (right.metrics.winRatePercent ?? 0)
    - (left.metrics.winRatePercent ?? 0)
  if (Math.abs(winRateDifference) > 1e-12) return winRateDifference
  if (left.metrics.netReturnPercent !== right.metrics.netReturnPercent) {
    return right.metrics.netReturnPercent - left.metrics.netReturnPercent
  }
  if (left.metrics.selectedTrades !== right.metrics.selectedTrades) {
    return right.metrics.selectedTrades - left.metrics.selectedTrades
  }
  return left.thresholdDistance - right.thresholdDistance
}

function strategyCandidateMeetsSignalMinimums(candidate: StrategyTradeCandidate): boolean {
  return hasMinimumAutoSideStrategySignalsAcrossFolds(
    candidate.foldMetrics,
    MIN_STRATEGY_SELECTION_SIGNALS_PER_SIDE,
  )
}

function optimizeStrategyPivotThresholds(
  dailyChart: ForexChartData,
  hourlyChart: ForexChartData,
  strategySignals: ForexChartData['signals'],
  currentThresholds: AutoSideThresholds,
  searchBounds: AutoSideThresholdBounds,
  onProgress: (progress: AutoSideOptimizationProgress) => void,
  roundTripCostFraction: number,
): AutoSideOptimizationResult {
  const countSignals = (signalType: string) => strategySignals.filter(
    (signal) => signal.signalType === signalType,
  ).length
  const signalSummary = [
    `${countSignals('entry_long')} LONG entries`,
    `${countSignals('entry_short')} SHORT entries`,
    `${countSignals('exit_long')} LONG exits`,
    `${countSignals('exit_short')} SHORT exits`,
    `${strategySignals.filter((signal) => signal.repeat).length} repeated entries`,
  ].join(', ')
  const observations = buildAutoSideStrategyTradeObservations(
    dailyChart,
    hourlyChart,
    strategySignals,
    roundTripCostFraction,
  )
  const splitIndex = Math.floor(observations.length * 0.8)
  const validation = observations.slice(splitIndex)
  const validationStart = validation[0]?.timestamp
  const training = validationStart === undefined
    ? []
    : observations.slice(0, splitIndex).filter((trade) => (
      trade.exitTimestamp <= validationStart
      && trade.labelEndTimestamp <= validationStart
    ))
  if (
    !hasMinimumAutoSideStrategyTrades(training, 'LONG', MIN_TRAINING_OUTCOMES_PER_SIDE)
    || !hasMinimumAutoSideStrategyTrades(training, 'SHORT', MIN_TRAINING_OUTCOMES_PER_SIDE)
    || !hasMinimumAutoSideStrategyTrades(validation, 'LONG', MIN_VALIDATION_OUTCOMES_PER_SIDE)
    || !hasMinimumAutoSideStrategyTrades(validation, 'SHORT', MIN_VALIDATION_OUTCOMES_PER_SIDE)
  ) {
    onProgress({ stage: 'Insufficient closed strategy trades per direction', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: `Need at least ${MIN_TRAINING_OUTCOMES_PER_SIDE} completed strategy trades per direction in training and ${MIN_VALIDATION_OUTCOMES_PER_SIDE} per direction in the final holdout. Current: training ${training.length} total (LONG ${strategyTradeCount(training, 'LONG')}, SHORT ${strategyTradeCount(training, 'SHORT')}; pivot-aligned LONG ${pivotTradeCount(training, 'LONG')}, SHORT ${pivotTradeCount(training, 'SHORT')}), validation ${validation.length} total (LONG ${strategyTradeCount(validation, 'LONG')}, SHORT ${strategyTradeCount(validation, 'SHORT')}; pivot-aligned LONG ${pivotTradeCount(validation, 'LONG')}, SHORT ${pivotTradeCount(validation, 'SHORT')}). Inputs: ${hourlyChart.candles.length} H1 candles, ${dailyChart.candles.length} D1 candles; ${signalSummary}; ${observations.length} completed usable trades before splitting.`,
    }
  }

  const selectionContexts: StrategyTradeSearchContext[] = []
  for (const [validationStartFraction, validationEndFraction] of [
    [0.4, 0.6],
    [0.6, 0.8],
  ]) {
    const foldStart = Math.floor(training.length * validationStartFraction)
    const foldEnd = Math.floor(training.length * validationEndFraction)
    const foldEndTime = training[foldEnd]?.timestamp
    const foldValidation = training.slice(foldStart, foldEnd).filter((trade) => (
      foldEndTime !== undefined
      && trade.exitTimestamp <= foldEndTime
      && trade.labelEndTimestamp <= foldEndTime
    ))
    const foldStartTime = foldValidation[0]?.timestamp
    if (foldStartTime === undefined) continue
    const foldTraining = training.slice(0, foldStart).filter((trade) => (
      trade.exitTimestamp <= foldStartTime
      && trade.labelEndTimestamp <= foldStartTime
    ))
    if (
      hasMinimumAutoSideStrategyTrades(foldTraining, 'LONG', MIN_TRAINING_OUTCOMES_PER_SIDE)
      && hasMinimumAutoSideStrategyTrades(foldTraining, 'SHORT', MIN_TRAINING_OUTCOMES_PER_SIDE)
      && hasMinimumAutoSideStrategyTrades(foldValidation, 'LONG', MIN_VALIDATION_OUTCOMES_PER_SIDE)
      && hasMinimumAutoSideStrategyTrades(foldValidation, 'SHORT', MIN_VALIDATION_OUTCOMES_PER_SIDE)
    ) {
      selectionContexts.push({ observations: foldValidation })
    }
  }
  if (selectionContexts.length < 2) {
    onProgress({ stage: 'Insufficient purged strategy-trade windows', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: `Only ${selectionContexts.length} of the required two purged chronological windows met the per-direction closed-trade minimums. Full training counts: LONG ${strategyTradeCount(training, 'LONG')}, SHORT ${strategyTradeCount(training, 'SHORT')}; final holdout: LONG ${strategyTradeCount(validation, 'LONG')}, SHORT ${strategyTradeCount(validation, 'SHORT')}.`,
    }
  }

  const intervalCandidates = THRESHOLD_INTERVALS.map(([minimumKey, maximumKey]) => (
    thresholdIntervals(
      searchBounds[minimumKey],
      searchBounds[maximumKey],
      COARSE_STEP_PERCENT,
    )
  ))
  if (intervalCandidates.some((intervals) => intervals.length === 0)) {
    onProgress({ stage: 'A cutoff search range cannot form a valid interval', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: 'Adjust each LONG and SHORT search range so its minimum can be lower than its maximum.',
    }
  }

  const seeds = new Map<string, AutoSideThresholds>()
  const currentSeed = { ...currentThresholds }
  THRESHOLD_INTERVALS.forEach(([minimumKey, maximumKey], index) => {
    const [minimum, maximum] = closestInterval(
      intervalCandidates[index],
      currentThresholds[minimumKey],
      currentThresholds[maximumKey],
    )
    currentSeed[minimumKey] = minimum
    currentSeed[maximumKey] = maximum
  })
  seeds.set(thresholdKey(currentSeed), currentSeed)
  for (const selectInterval of [
    (intervals: Array<[number, number]>) => intervals.reduce((widest, current) => (
      current[1] - current[0] > widest[1] - widest[0] ? current : widest
    )),
    (intervals: Array<[number, number]>) => intervals.reduce((narrowest, current) => (
      current[1] - current[0] < narrowest[1] - narrowest[0] ? current : narrowest
    )),
  ]) {
    const seed = { ...currentSeed }
    THRESHOLD_INTERVALS.forEach(([minimumKey, maximumKey], index) => {
      const interval = selectInterval(intervalCandidates[index])
      seed[minimumKey] = interval[0]
      seed[maximumKey] = interval[1]
    })
    seeds.set(thresholdKey(seed), seed)
  }
  const longTargets: Array<[number, number]> = [[0, 25], [0, 30], [10, 40], [20, 50]]
  const shortTargets: Array<[number, number]> = [[75, 100], [70, 100], [60, 100], [50, 90]]
  for (let targetIndex = 0; targetIndex < longTargets.length; targetIndex += 1) {
    const seed = { ...currentSeed }
    THRESHOLD_INTERVALS.forEach(([minimumKey, maximumKey], intervalIndex) => {
      const target = minimumKey.toLowerCase().includes('long')
        ? longTargets[targetIndex]
        : shortTargets[targetIndex]
      const interval = closestInterval(
        intervalCandidates[intervalIndex],
        target[0],
        target[1],
      )
      seed[minimumKey] = interval[0]
      seed[maximumKey] = interval[1]
    })
    seeds.set(thresholdKey(seed), seed)
  }

  let randomState = 0x6d2b79f5
  const randomIndex = (length: number) => {
    randomState = (Math.imul(randomState, 1664525) + 1013904223) >>> 0
    return randomState % length
  }
  for (let index = 0; index < COARSE_SEED_COUNT; index += 1) {
    const seed = { ...currentSeed }
    THRESHOLD_INTERVALS.forEach(([minimumKey, maximumKey], intervalIndex) => {
      const interval = intervalCandidates[intervalIndex][randomIndex(
        intervalCandidates[intervalIndex].length,
      )]
      seed[minimumKey] = interval[0]
      seed[maximumKey] = interval[1]
    })
    seeds.set(thresholdKey(seed), seed)
  }

  let evaluatedCandidates = 0
  let coarseWork = 0
  let fineWork = 0
  const coarseValues = new Map<AutoSideThresholdKey, number[]>()
  for (const key of AUTO_SIDE_THRESHOLD_KEYS) {
    coarseValues.set(key, thresholdValues(searchBounds[key], COARSE_STEP_PERCENT))
  }
  const coarseEvaluationsPerSeed = AUTO_SIDE_THRESHOLD_KEYS.reduce(
    (total, key) => total + (coarseValues.get(key)?.length ?? 0),
    0,
  ) * COARSE_SWEEPS
  const coarseBudget = seeds.size * coarseEvaluationsPerSeed
  const coarseTop: StrategyTradeCandidate[] = []
  const rememberCandidate = (
    candidate: StrategyTradeCandidate,
  ) => {
    const key = thresholdKey(candidate.thresholds)
    if (coarseTop.some((item) => thresholdKey(item.thresholds) === key)) return
    coarseTop.push(candidate)
    coarseTop.sort(compareStrategyTradeCandidates)
    if (coarseTop.length > TOP_COARSE_CANDIDATES) coarseTop.pop()
  }
  const coordinateSearch = (
    startingThresholds: AutoSideThresholds,
    candidateValues: (
      key: AutoSideThresholdKey,
      currentValue: number,
    ) => number[],
    sweeps: number,
    phase: 'coarse' | 'fine',
    phaseBudget: number,
  ): StrategyTradeCandidate => {
    let best = makeStrategyTradeCandidate(
      selectionContexts,
      startingThresholds,
      currentThresholds,
    )
    for (let sweep = 0; sweep < sweeps; sweep += 1) {
      let changed = false
      for (const key of AUTO_SIDE_THRESHOLD_KEYS) {
        let coordinateBest = best
        for (const value of candidateValues(key, best.thresholds[key])) {
          const thresholds = { ...best.thresholds, [key]: value }
          if (!validIntervals(thresholds)) continue
          const candidate = makeStrategyTradeCandidate(
            selectionContexts,
            thresholds,
            currentThresholds,
          )
          evaluatedCandidates += 1
          if (phase === 'coarse' && strategyCandidateMeetsSignalMinimums(candidate)) {
            rememberCandidate(candidate)
          }
          if (compareStrategyTradeCandidates(candidate, coordinateBest) < 0) {
            coordinateBest = candidate
          }
          if (phase === 'coarse') coarseWork += 1
          else fineWork += 1
          if (evaluatedCandidates % 256 === 0) {
            const work = phase === 'coarse' ? coarseWork : fineWork
            const progress = Math.min(1, work / Math.max(1, phaseBudget))
            onProgress({
              stage: phase === 'coarse'
                ? `Joint pivot-label coarse search · ${evaluatedCandidates.toLocaleString()} candidates`
                : `Joint pivot-label fine search · ${evaluatedCandidates.toLocaleString()} candidates`,
              percent: phase === 'coarse' ? 20 + progress * 52 : 72 + progress * 23,
            })
          }
        }
        if (coordinateBest !== best) {
          best = coordinateBest
          changed = true
        }
      }
      if (!changed) break
    }
    return best
  }

  onProgress({ stage: 'Optimizing on purged strategy-trade folds', percent: 20 })
  for (const seed of seeds.values()) {
    const seedCandidate = makeStrategyTradeCandidate(
      selectionContexts,
      seed,
      currentThresholds,
    )
    evaluatedCandidates += 1
    if (strategyCandidateMeetsSignalMinimums(seedCandidate)) {
      rememberCandidate(seedCandidate)
    }
    const candidate = coordinateSearch(
      seed,
      (key) => coarseValues.get(key) ?? [],
      COARSE_SWEEPS,
      'coarse',
      coarseBudget,
    )
    if (strategyCandidateMeetsSignalMinimums(candidate)) rememberCandidate(candidate)
  }

  if (!coarseTop.length) {
    const trendEligibleCounts = selectionContexts.map(({ observations }) => ({
      long: observations.filter((trade) => (
        trade.side === 'LONG'
        && trade.dailyTrend === 'UP'
        && trade.hourlyTrend === 'UP'
      )).length,
      short: observations.filter((trade) => (
        trade.side === 'SHORT'
        && trade.dailyTrend === 'DOWN'
        && trade.hourlyTrend === 'DOWN'
      )).length,
    }))
    const trendSummary = trendEligibleCounts.map((counts, index) => (
      `fold ${index + 1}: ${counts.long} LONG / ${counts.short} SHORT`
    )).join('; ')
    const trendEligibleTotals = trendEligibleCounts.reduce((total, counts) => ({
      long: total.long + counts.long,
      short: total.short + counts.short,
    }), { long: 0, short: 0 })
    onProgress({ stage: 'No position-cutoff candidate met sample requirements', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: trendEligibleTotals.long === 0 || trendEligibleTotals.short === 0
        ? `The fixed Daily/H1 trend gate leaves no trade on one side, so position cutoffs cannot produce a two-sided suggestion. Trend-compatible strategy trades before position cutoffs: ${trendSummary}.`
        : `The trend gate has both directions, but no position-cutoff combination retained at least ${MIN_STRATEGY_SELECTION_SIGNALS_PER_SIDE} LONG and SHORT trades across the ${selectionContexts.length} selection folds. Trend-compatible trades before position cutoffs: ${trendSummary}. Check the configured search bounds or widen the history.`,
    }
  }

  const fineBudget = coarseTop.length * FINE_SWEEPS
    * AUTO_SIDE_THRESHOLD_KEYS.length * (FINE_RADIUS_PERCENT * 2 + 1)
  let bestCandidate = coarseTop[0]
  for (const coarse of coarseTop) {
    const candidate = coordinateSearch(
      coarse.thresholds,
      (key, value) => fineValues(value, searchBounds[key]),
      FINE_SWEEPS,
      'fine',
      fineBudget,
    )
    if (
      strategyCandidateMeetsSignalMinimums(candidate)
      && compareStrategyTradeCandidates(candidate, bestCandidate) < 0
    ) bestCandidate = candidate
  }

  const trainingMetrics = scoreStrategyTrades(
    { observations: training },
    bestCandidate.thresholds,
  )
  const validationMetrics = scoreStrategyTrades(
    { observations: validation },
    bestCandidate.thresholds,
  )
  onProgress({ stage: 'Strategy pivot-label Hyperopt complete', percent: 100 })
  return {
    ...bestCandidate.thresholds,
    method: 'strategy-pivot-trades',
    training: trainingMetrics,
    selection: bestCandidate.foldMetrics,
    validation: validationMetrics,
    selectionFolds: selectionContexts.length,
    evaluatedCandidates,
    pivotConfirmationBars: PIVOT_CONFIRMATION_BARS,
  }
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
  const allObservations = new Uint32Array(wordCount)
  const longOutcomes = new Uint32Array(wordCount)
  const shortOutcomes = new Uint32Array(wordCount)
  const neutralOutcomes = new Uint32Array(wordCount)
  const dailyLongTrends = new Uint32Array(wordCount)
  const dailyShortTrends = new Uint32Array(wordCount)
  const hourlyLongTrends = new Uint32Array(wordCount)
  const hourlyShortTrends = new Uint32Array(wordCount)
  let longOutcomeCount = 0
  let shortOutcomeCount = 0
  let neutralOutcomeCount = 0
  observations.forEach((observation, index) => {
    const word = index >>> 5
    const bit = 1 << (index & 31)
    allObservations[word] |= bit
    if (observation.outcome === 'UP') {
      longOutcomes[word] |= bit
      longOutcomeCount += 1
    } else if (observation.outcome === 'DOWN') {
      shortOutcomes[word] |= bit
      shortOutcomeCount += 1
    } else {
      neutralOutcomes[word] |= bit
      neutralOutcomeCount += 1
    }
    if (observation.dailyTrend === 'UP') dailyLongTrends[word] |= bit
    if (observation.dailyTrend === 'DOWN') dailyShortTrends[word] |= bit
    if (observation.hourlyTrend === 'UP') hourlyLongTrends[word] |= bit
    if (observation.hourlyTrend === 'DOWN') hourlyShortTrends[word] |= bit
  })
  return {
    observations,
    wordCount,
    allObservations,
    longOutcomes,
    shortOutcomes,
    neutralOutcomes,
    dailyLongTrends,
    dailyShortTrends,
    hourlyLongTrends,
    hourlyShortTrends,
    longOutcomeCount,
    shortOutcomeCount,
    neutralOutcomeCount,
    dailyMasks: new Map(),
    hourlyMasks: new Map(),
  }
}

function positionMasks(
  context: ThresholdSearchContext,
  period: 'daily' | 'hourly',
  longMin: number,
  longMax: number,
  shortMin: number,
  shortMax: number,
): PositionSideMasks {
  const cache = period === 'daily' ? context.dailyMasks : context.hourlyMasks
  const key = `${longMin}:${longMax}:${shortMin}:${shortMax}`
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
    const long = position > longMin && position < longMax
    const short = position > shortMin && position < shortMax
    const bit = 1 << (index & 31)
    if (long !== short) {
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
    thresholds.dailyLongMin,
    thresholds.dailyLongMax,
    thresholds.dailyShortMin,
    thresholds.dailyShortMax,
  )
  const hourly = positionMasks(
    context,
    'hourly',
    thresholds.hourlyLongMin,
    thresholds.hourlyLongMax,
    thresholds.hourlyShortMin,
    thresholds.hourlyShortMax,
  )
  let trueLong = 0
  let longSignals = 0
  let trueShort = 0
  let shortSignals = 0
  let trueNeutral = 0
  for (let index = 0; index < context.wordCount; index += 1) {
    const longMask = daily.long[index]
      & hourly.long[index]
      & context.dailyLongTrends[index]
      & context.hourlyLongTrends[index]
    const shortMask = daily.short[index]
      & hourly.short[index]
      & context.dailyShortTrends[index]
      & context.hourlyShortTrends[index]
    longSignals += countBits32(longMask)
    trueLong += countBits32(longMask & context.longOutcomes[index])
    shortSignals += countBits32(shortMask)
    trueShort += countBits32(shortMask & context.shortOutcomes[index])
    const neutralMask = context.allObservations[index] & ~(longMask | shortMask)
    trueNeutral += countBits32(neutralMask & context.neutralOutcomes[index])
  }
  const falseLong = longSignals - trueLong
  const falseShort = shortSignals - trueShort
  const neutralSignals = context.observations.length - longSignals - shortSignals
  const falseNeutral = neutralSignals - trueNeutral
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
    neutralSignals,
    longOutcomes: context.longOutcomeCount,
    shortOutcomes: context.shortOutcomeCount,
    neutralOutcomes: context.neutralOutcomeCount,
    falseSignalPercent: signals ? falseSignals / signals * 100 : null,
    neutralRecallPercent: context.neutralOutcomeCount
      ? trueNeutral / context.neutralOutcomeCount * 100
      : 0,
    coveragePercent: context.observations.length
      ? signals / context.observations.length * 100
      : 0,
    balancedF1Percent: (
      f1(trueLong, falseLong, context.longOutcomeCount - trueLong)
      + f1(trueShort, falseShort, context.shortOutcomeCount - trueShort)
      + f1(trueNeutral, falseNeutral, context.neutralOutcomeCount - trueNeutral)
    ) / 3,
  }
}

export async function optimizeAutoSideThresholds(
  dailyChart: ForexChartData,
  hourlyChart: ForexChartData,
  currentThresholds: AutoSideThresholds,
  searchBounds: AutoSideThresholdBounds,
  onProgress: (progress: AutoSideOptimizationProgress) => void = () => {},
  roundTripCostFraction = 0,
  strategySignals?: ForexChartData['signals'],
): Promise<AutoSideOptimizationResult> {
  if (!Number.isFinite(roundTripCostFraction) || roundTripCostFraction < 0) {
    throw new RangeError('Estimated round-trip cost must be a non-negative finite fraction.')
  }
  if (strategySignals !== undefined) {
    return optimizeStrategyPivotThresholds(
      dailyChart,
      hourlyChart,
      strategySignals,
      currentThresholds,
      searchBounds,
      onProgress,
      roundTripCostFraction,
    )
  }
  onProgress({ stage: 'Preparing four-hour trend labels', percent: 2 })
  const dailySeries = candleSeries(completedCandles(dailyChart.candles, 'daily'))
  const observations = await hourlyObservations(
    hourlyChart.candles,
    dailySeries,
    roundTripCostFraction,
    onProgress,
  )
  const splitIndex = Math.floor(observations.length * 0.8)
  const validation = observations.slice(splitIndex)
  const validationStart = validation[0]?.timestamp
  const training = validationStart === undefined
    ? []
    : observations.slice(0, splitIndex).filter((observation) => (
      observation.timestamp + LABEL_HORIZON_HOURS * HOUR_MS <= validationStart
    ))
  if (
    outcomeCount(training, 'LONG') < MIN_TRAINING_OUTCOMES_PER_SIDE
    || outcomeCount(training, 'SHORT') < MIN_TRAINING_OUTCOMES_PER_SIDE
    || neutralOutcomeCount(training) < MIN_TRAINING_OUTCOMES_PER_SIDE
    || outcomeCount(validation, 'LONG') < MIN_VALIDATION_OUTCOMES_PER_SIDE
    || outcomeCount(validation, 'SHORT') < MIN_VALIDATION_OUTCOMES_PER_SIDE
    || neutralOutcomeCount(validation) < MIN_VALIDATION_OUTCOMES_PER_SIDE
  ) {
    onProgress({ stage: 'Insufficient three-state outcomes in train/validation periods', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: 'More contiguous H1 data with at least five UP, DOWN and NEUTRAL training outcomes and two of each in validation is required.',
    }
  }

  const selectionContexts: ThresholdSearchContext[] = []
  for (const [validationStartFraction, validationEndFraction] of [
    [0.5, 0.6],
    [0.6, 0.7],
    [0.7, 0.8],
  ]) {
    const foldStart = Math.floor(training.length * validationStartFraction)
    const foldEnd = Math.floor(training.length * validationEndFraction)
    const foldValidation = training.slice(foldStart, foldEnd)
    const foldStartTime = foldValidation[0]?.timestamp
    if (foldStartTime === undefined) continue
    const foldTraining = training.slice(0, foldStart).filter((observation) => (
      observation.timestamp + LABEL_HORIZON_HOURS * HOUR_MS <= foldStartTime
    ))
    if (
      outcomeCount(foldTraining, 'LONG') >= MIN_TRAINING_OUTCOMES_PER_SIDE
      && outcomeCount(foldTraining, 'SHORT') >= MIN_TRAINING_OUTCOMES_PER_SIDE
      && neutralOutcomeCount(foldTraining) >= MIN_TRAINING_OUTCOMES_PER_SIDE
      && outcomeCount(foldValidation, 'LONG') >= MIN_VALIDATION_OUTCOMES_PER_SIDE
      && outcomeCount(foldValidation, 'SHORT') >= MIN_VALIDATION_OUTCOMES_PER_SIDE
      && neutralOutcomeCount(foldValidation) >= MIN_VALIDATION_OUTCOMES_PER_SIDE
    ) {
      selectionContexts.push(createThresholdSearchContext(foldValidation))
    }
  }
  if (selectionContexts.length < 2) {
    onProgress({ stage: 'Insufficient purged walk-forward windows', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: 'At least two purged chronological selection windows containing UP, DOWN and NEUTRAL outcomes are required before optimizing cutoffs.',
    }
  }

  const intervalCandidates = THRESHOLD_INTERVALS.map(([minimumKey, maximumKey]) => (
    thresholdIntervals(
      searchBounds[minimumKey],
      searchBounds[maximumKey],
      COARSE_STEP_PERCENT,
    )
  ))
  if (intervalCandidates.some((intervals) => intervals.length === 0)) {
    onProgress({ stage: 'A cutoff search range cannot form a valid interval', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: 'Adjust each LONG and SHORT search range so its minimum can be lower than its maximum.',
    }
  }

  const seeds = new Map<string, AutoSideThresholds>()
  const currentSeed = { ...currentThresholds }
  THRESHOLD_INTERVALS.forEach(([minimumKey, maximumKey], index) => {
    const [minimum, maximum] = closestInterval(
      intervalCandidates[index],
      currentThresholds[minimumKey],
      currentThresholds[maximumKey],
    )
    currentSeed[minimumKey] = minimum
    currentSeed[maximumKey] = maximum
  })
  seeds.set(thresholdKey(currentSeed), currentSeed)
  for (const selectInterval of [
    (intervals: Array<[number, number]>) => intervals.reduce((widest, current) => (
      current[1] - current[0] > widest[1] - widest[0] ? current : widest
    )),
    (intervals: Array<[number, number]>) => intervals.reduce((narrowest, current) => (
      current[1] - current[0] < narrowest[1] - narrowest[0] ? current : narrowest
    )),
  ]) {
    const seed = { ...currentSeed }
    THRESHOLD_INTERVALS.forEach(([minimumKey, maximumKey], index) => {
      const interval = selectInterval(intervalCandidates[index])
      seed[minimumKey] = interval[0]
      seed[maximumKey] = interval[1]
    })
    seeds.set(thresholdKey(seed), seed)
  }
  const longTargets: Array<[number, number]> = [[70, 100], [60, 90], [80, 100], [50, 80]]
  const shortTargets: Array<[number, number]> = [[0, 30], [10, 40], [0, 20], [20, 50]]
  for (let targetIndex = 0; targetIndex < longTargets.length; targetIndex += 1) {
    const seed = { ...currentSeed }
    THRESHOLD_INTERVALS.forEach(([minimumKey, maximumKey], intervalIndex) => {
      const target = minimumKey.toLowerCase().includes('long')
        ? longTargets[targetIndex]
        : shortTargets[targetIndex]
      const interval = closestInterval(
        intervalCandidates[intervalIndex],
        target[0],
        target[1],
      )
      seed[minimumKey] = interval[0]
      seed[maximumKey] = interval[1]
    })
    seeds.set(thresholdKey(seed), seed)
  }

  let randomState = 0x6d2b79f5
  const randomIndex = (length: number) => {
    randomState = (Math.imul(randomState, 1664525) + 1013904223) >>> 0
    return randomState % length
  }
  for (let index = 0; index < COARSE_SEED_COUNT; index += 1) {
    const seed = { ...currentSeed }
    THRESHOLD_INTERVALS.forEach(([minimumKey, maximumKey], intervalIndex) => {
      const interval = intervalCandidates[intervalIndex][randomIndex(
        intervalCandidates[intervalIndex].length,
      )]
      seed[minimumKey] = interval[0]
      seed[maximumKey] = interval[1]
    })
    seeds.set(thresholdKey(seed), seed)
  }

  let evaluatedCandidates = 0
  let coarseWork = 0
  let fineWork = 0
  const coarseValues = new Map<AutoSideThresholdKey, number[]>()
  for (const key of AUTO_SIDE_THRESHOLD_KEYS) {
    coarseValues.set(key, thresholdValues(searchBounds[key], COARSE_STEP_PERCENT))
  }
  const coarseEvaluationsPerSeed = AUTO_SIDE_THRESHOLD_KEYS.reduce(
    (total, key) => total + (coarseValues.get(key)?.length ?? 0),
    0,
  ) * COARSE_SWEEPS
  const coarseBudget = seeds.size * coarseEvaluationsPerSeed
  const coarseTop: CandidateResult[] = []
  let bestAttempt: CandidateResult | null = null
  const rememberCandidate = (
    target: CandidateResult[],
    candidate: CandidateResult,
  ) => {
    const key = thresholdKey(candidate.thresholds)
    if (target.some((item) => thresholdKey(item.thresholds) === key)) return
    target.push(candidate)
    target.sort(compareCandidates)
    if (target.length > TOP_COARSE_CANDIDATES) target.pop()
  }
  const coordinateSearch = async (
    startingThresholds: AutoSideThresholds,
    candidateValues: (
      key: AutoSideThresholdKey,
      currentValue: number,
    ) => number[],
    sweeps: number,
    phase: 'coarse' | 'fine',
    phaseBudget: number,
  ): Promise<CandidateResult> => {
    let best = makeCandidate(selectionContexts, startingThresholds, currentThresholds)
    for (let sweep = 0; sweep < sweeps; sweep += 1) {
      let changed = false
      for (const key of AUTO_SIDE_THRESHOLD_KEYS) {
        let coordinateBest = best
        for (const value of candidateValues(key, best.thresholds[key])) {
          const thresholds = { ...best.thresholds, [key]: value }
          if (!validIntervals(thresholds)) continue
          const candidate = makeCandidate(selectionContexts, thresholds, currentThresholds)
          evaluatedCandidates += 1
          if (!bestAttempt || compareCandidates(candidate, bestAttempt) < 0) {
            bestAttempt = candidate
          }
          if (phase === 'coarse' && candidateMeetsSignalMinimums(candidate)) {
            rememberCandidate(coarseTop, candidate)
          }
          if (compareCandidates(candidate, coordinateBest) < 0) {
            coordinateBest = candidate
          }
          if (phase === 'coarse') coarseWork += 1
          else fineWork += 1
          if (evaluatedCandidates % 256 === 0) {
            const work = phase === 'coarse' ? coarseWork : fineWork
            const progress = Math.min(1, work / Math.max(1, phaseBudget))
            onProgress({
              stage: phase === 'coarse'
                ? `Joint 8-cutoff coarse search · ${evaluatedCandidates.toLocaleString()} candidates`
                : `Joint 8-cutoff fine search · ${evaluatedCandidates.toLocaleString()} candidates`,
              percent: phase === 'coarse' ? 20 + progress * 52 : 72 + progress * 23,
            })
            await yieldToBrowser()
          }
        }
        if (coordinateBest !== best) {
          best = coordinateBest
          changed = true
        }
      }
      if (!changed) break
    }
    return best
  }

  onProgress({ stage: 'Joint walk-forward 8-cutoff coarse search', percent: 20 })
  for (const seed of seeds.values()) {
    const seedCandidate = makeCandidate(selectionContexts, seed, currentThresholds)
    evaluatedCandidates += 1
    if (!bestAttempt || compareCandidates(seedCandidate, bestAttempt) < 0) {
      bestAttempt = seedCandidate
    }
    if (candidateMeetsSignalMinimums(seedCandidate)) {
      rememberCandidate(coarseTop, seedCandidate)
    }
    const candidate = await coordinateSearch(
      seed,
      (key) => coarseValues.get(key) ?? [],
      COARSE_SWEEPS,
      'coarse',
      coarseBudget,
    )
    if (candidateMeetsSignalMinimums(candidate)) rememberCandidate(coarseTop, candidate)
  }

  if (!coarseTop.length) {
    onProgress({ stage: 'No eight-cutoff combination met minimum signal counts', percent: 100 })
    return {
      ...currentThresholds,
      method: 'current-settings',
      reason: `No Daily/Hourly interval combination produced at least three LONG and SHORT signals in every selection fold; the best aggregate produced ${bestAttempt?.metrics.longSignals ?? 0} LONG and ${bestAttempt?.metrics.shortSignals ?? 0} SHORT signals across ${selectionContexts.length} folds.`,
    }
  }

  const fineBudget = coarseTop.length * FINE_SWEEPS
    * AUTO_SIDE_THRESHOLD_KEYS.length * (FINE_RADIUS_PERCENT * 2 + 1)
  let bestCandidate = coarseTop[0]
  for (const coarse of coarseTop) {
    const candidate = await coordinateSearch(
      coarse.thresholds,
      (key, value) => fineValues(value, searchBounds[key]),
      FINE_SWEEPS,
      'fine',
      fineBudget,
    )
    if (
      candidateMeetsSignalMinimums(candidate)
      && compareCandidates(candidate, bestCandidate) < 0
    ) bestCandidate = candidate
  }

  onProgress({ stage: 'Scoring the untouched purged chronological holdout', percent: 95 })
  const trainingMetrics = evaluateAutoSideThresholds(training, bestCandidate.thresholds)
  const validationMetrics = evaluateAutoSideThresholds(validation, bestCandidate.thresholds)
  onProgress({ stage: 'Joint three-state optimization complete', percent: 100 })
  return {
    ...bestCandidate.thresholds,
    method: 'joint-three-state',
    training: trainingMetrics,
    selection: bestCandidate.foldMetrics,
    validation: validationMetrics,
    selectionFolds: selectionContexts.length,
    evaluatedCandidates,
    coarseStepPercent: COARSE_STEP_PERCENT,
    fineStepPercent: 1,
  }
}
