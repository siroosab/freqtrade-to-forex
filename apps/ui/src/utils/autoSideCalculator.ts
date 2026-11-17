import type { ForexChartData } from '../components/ForexChart'

export type AutoSideOptimizationProgress = {
  stage: string
  percent: number
}

export type AutoSideOptimizationMetrics = {
  evaluatedTrades: number
  losingTrades: number
  winningTrades: number
  filteredLosingTrades: number
  retainedWinningTrades: number
  balancedAccuracyPercent: number
  approvedGrossReturnPercent: number
}

export type AutoSideThresholds = {
  dailyThreshold: number
  hourlyThreshold: number
}

export type AutoSideOptimizationResult = AutoSideThresholds & (
  | {
    method: 'completed-signals'
    training: AutoSideOptimizationMetrics
    validation: AutoSideOptimizationMetrics
  }
  | {
    method: 'current-settings'
  }
)

type HistoricalTrade = {
  side: 'LONG' | 'SHORT'
  entryPrice: number
  exitPrice: number
  dailyPosition: number
  hourlyPosition: number
  returnPercent: number
}

type ThresholdCandidate = {
  dailyThreshold: number
  hourlyThreshold: number
}

type ScoredCandidate = ThresholdCandidate & {
  metrics: AutoSideOptimizationMetrics
  correctTrades: number
}

type CompletedCandleSeries = {
  closeTimes: number[]
  highs: number[]
  lows: number[]
}

export type DailyVolatilitySide = 'LONG' | 'SHORT' | 'NEUTRAL' | null

const DAY_MS = 24 * 60 * 60 * 1000
const HOUR_MS = 60 * 60 * 1000
const COARSE_STEP = 5
const COARSE_TOP_CANDIDATES = 5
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

function completedCandleSeries(
  candles: ForexChartData['candles'],
  period: 'daily' | 'hourly',
): CompletedCandleSeries {
  const duration = period === 'daily' ? DAY_MS : HOUR_MS
  const sorted = candles
    .filter((candle) => candle.complete !== false)
    .map((candle) => ({
      closeTime: Date.parse(candle.time) + duration,
      high: candle.high,
      low: candle.low,
    }))
    .filter((candle) => Number.isFinite(candle.closeTime))
    .sort((left, right) => left.closeTime - right.closeTime)
  return {
    closeTimes: sorted.map((candle) => candle.closeTime),
    highs: sorted.map((candle) => candle.high),
    lows: sorted.map((candle) => candle.low),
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

async function completedTrades(
  signals: ForexChartData['signals'],
  dailyCandles: ForexChartData['candles'],
  hourlyCandles: ForexChartData['candles'],
  onProgress: (progress: AutoSideOptimizationProgress) => void,
): Promise<HistoricalTrade[]> {
  const orderedSignals = signals
    .map((signal, index) => ({
      signal,
      index,
      timestamp: Date.parse(signal.signalTime ?? signal.time),
    }))
    .filter(({ timestamp }) => Number.isFinite(timestamp))
    .sort((left, right) => left.timestamp - right.timestamp || left.index - right.index)
  const dailySeries = completedCandleSeries(dailyCandles, 'daily')
  const hourlySeries = completedCandleSeries(hourlyCandles, 'hourly')
  const trades: HistoricalTrade[] = []
  let openTrade: (Omit<HistoricalTrade, 'exitPrice' | 'returnPercent'> & {
    entryTime: number
    entryPrice: number
  }) | null = null
  const entries = orderedSignals.filter(({ signal }) => (
    signal.signalType === 'entry_long' || signal.signalType === 'entry_short'
  )).length
  let processedEntries = 0

  const closeTrade = (exitPrice: number) => {
    if (openTrade && Number.isFinite(exitPrice) && exitPrice > 0) {
      const returnPercent = openTrade.side === 'LONG'
        ? (exitPrice / openTrade.entryPrice - 1) * 100
        : (openTrade.entryPrice - exitPrice) / openTrade.entryPrice * 100
      if (Number.isFinite(returnPercent) && returnPercent !== 0) {
        trades.push({
          ...openTrade,
          exitPrice,
          returnPercent,
        })
      }
    }
    openTrade = null
  }

  for (const { signal, timestamp } of orderedSignals) {
    if (signal.signalType === 'entry_long' || signal.signalType === 'entry_short') {
      processedEntries += 1
      if (processedEntries % PROGRESS_UPDATE_INTERVAL === 0 || processedEntries === entries) {
        onProgress({
          stage: 'Preparing historical signals',
          percent: entries ? 5 + processedEntries / entries * 10 : 15,
        })
        await yieldToBrowser()
      }
      if (signal.repeat || !Number.isFinite(signal.price) || signal.price <= 0) continue
      closeTrade(signal.price)
      const dailyPosition = historicalPosition(signal.price, timestamp, dailySeries, 'daily')
      const hourlyPosition = historicalPosition(signal.price, timestamp, hourlySeries, 'hourly')
      if (dailyPosition === null || hourlyPosition === null) continue
      openTrade = {
        side: signal.signalType === 'entry_long' ? 'LONG' : 'SHORT',
        entryPrice: signal.price,
        dailyPosition,
        hourlyPosition,
        entryTime: timestamp,
      }
      continue
    }

    const exitSide = signal.signalType === 'exit_long' ? 'LONG' : 'SHORT'
    if (openTrade?.side === exitSide && timestamp > openTrade.entryTime) {
      closeTrade(signal.price)
    }
  }

  return trades
}

function approvesTrade(
  trade: HistoricalTrade,
  dailyThreshold: number,
  hourlyThreshold: number,
): boolean {
  return isVolatilityTradeApproved(
    trade.side,
    trade.dailyPosition,
    trade.hourlyPosition,
    dailyThreshold,
    hourlyThreshold,
  )
}

function evaluateCandidate(
  trades: HistoricalTrade[],
  candidate: ThresholdCandidate,
): ScoredCandidate {
  let losingTrades = 0
  let winningTrades = 0
  let filteredLosingTrades = 0
  let retainedWinningTrades = 0
  let correctTrades = 0
  let approvedGrossReturnPercent = 0

  for (const trade of trades) {
    const approved = approvesTrade(
      trade,
      candidate.dailyThreshold,
      candidate.hourlyThreshold,
    )
    const winning = trade.returnPercent > 0
    if (winning) winningTrades += 1
    else losingTrades += 1
    if (approved) approvedGrossReturnPercent += trade.returnPercent
    if (winning && approved) {
      retainedWinningTrades += 1
      correctTrades += 1
    } else if (!winning && !approved) {
      filteredLosingTrades += 1
      correctTrades += 1
    }
  }

  const classScores = [
    losingTrades ? filteredLosingTrades / losingTrades : null,
    winningTrades ? retainedWinningTrades / winningTrades : null,
  ].filter((score): score is number => score !== null)
  const balancedAccuracyPercent = classScores.length
    ? classScores.reduce((total, score) => total + score, 0) / classScores.length * 100
    : 0

  return {
    ...candidate,
    correctTrades,
    metrics: {
      evaluatedTrades: trades.length,
      losingTrades,
      winningTrades,
      filteredLosingTrades,
      retainedWinningTrades,
      balancedAccuracyPercent,
      approvedGrossReturnPercent,
    },
  }
}

function compareCandidates(left: ScoredCandidate, right: ScoredCandidate): number {
  const scoreDifference = right.metrics.balancedAccuracyPercent
    - left.metrics.balancedAccuracyPercent
  if (Math.abs(scoreDifference) > 1e-12) return scoreDifference
  if (left.correctTrades !== right.correctTrades) return right.correctTrades - left.correctTrades
  const thresholdDifference = left.dailyThreshold + left.hourlyThreshold
    - right.dailyThreshold - right.hourlyThreshold
  if (thresholdDifference) return thresholdDifference
  return left.dailyThreshold - right.dailyThreshold
    || left.hourlyThreshold - right.hourlyThreshold
}

function thresholdKey(candidate: ThresholdCandidate): string {
  return `${candidate.dailyThreshold}:${candidate.hourlyThreshold}`
}

function candidateNeighborhood(candidate: ThresholdCandidate): ThresholdCandidate[] {
  const neighbors: ThresholdCandidate[] = []
  for (
    let dailyThreshold = Math.max(0, candidate.dailyThreshold - COARSE_STEP);
    dailyThreshold <= Math.min(100, candidate.dailyThreshold + COARSE_STEP);
    dailyThreshold += 1
  ) {
    for (
      let hourlyThreshold = Math.max(0, candidate.hourlyThreshold - COARSE_STEP);
      hourlyThreshold <= Math.min(100, candidate.hourlyThreshold + COARSE_STEP);
      hourlyThreshold += 1
    ) {
      neighbors.push({ dailyThreshold, hourlyThreshold })
    }
  }
  return neighbors
}

function hasBothOutcomes(trades: HistoricalTrade[]): boolean {
  const hasWinners = trades.some((trade) => trade.returnPercent > 0)
  const hasLosers = trades.some((trade) => trade.returnPercent < 0)
  return hasWinners && hasLosers
}

export async function optimizeAutoSideThresholds(
  chart: ForexChartData,
  dailyChart: ForexChartData,
  hourlyChart: ForexChartData,
  currentThresholds: AutoSideThresholds,
  onProgress: (progress: AutoSideOptimizationProgress) => void = () => {},
): Promise<AutoSideOptimizationResult> {
  onProgress({ stage: 'Preparing historical signals', percent: 2 })
  const trades = await completedTrades(
    chart.signals,
    dailyChart.candles,
    hourlyChart.candles,
    onProgress,
  )
  const splitIndex = Math.floor(trades.length * 0.75)
  const trainingTrades = trades.slice(0, splitIndex)
  const validationTrades = trades.slice(splitIndex)
  if (!hasBothOutcomes(trainingTrades) || !hasBothOutcomes(validationTrades)) {
    onProgress({
      stage: 'Insufficient winning and losing outcomes; keeping current thresholds',
      percent: 100,
    })
    return {
      ...currentThresholds,
      method: 'current-settings',
    }
  }

  const coarseCandidates: ThresholdCandidate[] = []
  for (let dailyThreshold = 0; dailyThreshold <= 100; dailyThreshold += COARSE_STEP) {
    for (let hourlyThreshold = 0; hourlyThreshold <= 100; hourlyThreshold += COARSE_STEP) {
      coarseCandidates.push({ dailyThreshold, hourlyThreshold })
    }
  }

  const scoredByKey = new Map<string, ScoredCandidate>()
  onProgress({ stage: 'Testing 5% threshold grid', percent: 15 })
  for (let index = 0; index < coarseCandidates.length; index += 1) {
    const candidate = coarseCandidates[index]
    scoredByKey.set(
      thresholdKey(candidate),
      evaluateCandidate(trainingTrades, candidate),
    )
    if (
      (index + 1) % PROGRESS_UPDATE_INTERVAL === 0
      || index + 1 === coarseCandidates.length
    ) {
      onProgress({
        stage: `Testing 5% threshold grid (${index + 1}/${coarseCandidates.length})`,
        percent: 15 + (index + 1) / coarseCandidates.length * 55,
      })
      await yieldToBrowser()
    }
  }

  const refinementCandidates = new Map<string, ThresholdCandidate>()
  const topCoarseCandidates = [...scoredByKey.values()]
    .sort(compareCandidates)
    .slice(0, COARSE_TOP_CANDIDATES)
  for (const candidate of topCoarseCandidates) {
    for (const neighbor of candidateNeighborhood(candidate)) {
      const key = thresholdKey(neighbor)
      if (!scoredByKey.has(key)) refinementCandidates.set(key, neighbor)
    }
  }

  const candidates = [...refinementCandidates.values()]
  for (let index = 0; index < candidates.length; index += 1) {
    const candidate = candidates[index]
    scoredByKey.set(
      thresholdKey(candidate),
      evaluateCandidate(trainingTrades, candidate),
    )
    if (
      (index + 1) % PROGRESS_UPDATE_INTERVAL === 0
      || index + 1 === candidates.length
    ) {
      onProgress({
        stage: `Refining top candidates at 1% (${index + 1}/${candidates.length})`,
        percent: candidates.length
          ? 70 + (index + 1) / candidates.length * 25
          : 95,
      })
      await yieldToBrowser()
    }
  }

  const best = [...scoredByKey.values()].sort(compareCandidates)[0]
  if (!best) throw new Error('No valid volatility thresholds could be calculated.')

  onProgress({ stage: 'Validating on later signals', percent: 97 })
  await yieldToBrowser()
  const validation = evaluateCandidate(validationTrades, best).metrics
  onProgress({ stage: 'Validation complete', percent: 100 })
  return {
    dailyThreshold: best.dailyThreshold,
    hourlyThreshold: best.hourlyThreshold,
    method: 'completed-signals',
    training: best.metrics,
    validation,
  }
}
