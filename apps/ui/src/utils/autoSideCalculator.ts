import type { ForexChartData } from '../components/ForexChart'

export type AutoSideOptimizationResult = {
  dailyThreshold: number
  hourlyThreshold: number
  evaluatedTrades: number
  losingTrades: number
  winningTrades: number
  filteredLosingTrades: number
  retainedWinningTrades: number
}

type HistoricalTrade = {
  side: 'LONG' | 'SHORT'
  entryPrice: number
  exitPrice: number
  dailyPosition: number
  hourlyPosition: number
}

const DAY_MS = 24 * 60 * 60 * 1000
const HOUR_MS = 60 * 60 * 1000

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

function historicalPosition(
  price: number,
  timestamp: number,
  candles: ForexChartData['candles'],
  period: 'daily' | 'hourly',
): number | null {
  const duration = period === 'daily' ? DAY_MS : HOUR_MS
  const completed = candles.filter((candle) => {
    const time = Date.parse(candle.time)
    return candle.complete !== false && Number.isFinite(time) && time + duration <= timestamp
  })

  if (period === 'daily') {
    if (completed.length < 7) return null
    const recent = completed.slice(-7)
    return positionPercent(
      price,
      Math.min(...recent.map((candle) => candle.low)),
      Math.max(...recent.map((candle) => candle.high)),
    )
  }

  if (completed.length < 30) return null
  const recent = completed.slice(-30)
  const emaHigh = emaLast(recent.map((candle) => candle.high), 4)
  const emaLow = emaLast(recent.map((candle) => candle.low), 4)
  return emaHigh === null || emaLow === null
    ? null
    : positionPercent(price, emaLow, emaHigh)
}

function completedTrades(
  signals: ForexChartData['signals'],
  dailyCandles: ForexChartData['candles'],
  hourlyCandles: ForexChartData['candles'],
): HistoricalTrade[] {
  const orderedSignals = signals
    .map((signal, index) => ({
      signal,
      index,
      timestamp: Date.parse(signal.signalTime ?? signal.time),
    }))
    .filter(({ timestamp }) => Number.isFinite(timestamp))
    .sort((left, right) => left.timestamp - right.timestamp || left.index - right.index)
  const trades: HistoricalTrade[] = []
  let openTrade: (HistoricalTrade & { entryTime: number }) | null = null

  const closeTrade = (exitPrice: number) => {
    if (openTrade && Number.isFinite(exitPrice) && exitPrice > 0) {
      trades.push({ ...openTrade, exitPrice })
    }
    openTrade = null
  }

  for (const { signal, timestamp } of orderedSignals) {
    if (signal.signalType === 'entry_long' || signal.signalType === 'entry_short') {
      if (signal.repeat || !Number.isFinite(signal.price) || signal.price <= 0) continue
      closeTrade(signal.price)
      const dailyPosition = historicalPosition(signal.price, timestamp, dailyCandles, 'daily')
      const hourlyPosition = historicalPosition(signal.price, timestamp, hourlyCandles, 'hourly')
      if (dailyPosition === null || hourlyPosition === null) continue
      openTrade = {
        side: signal.signalType === 'entry_long' ? 'LONG' : 'SHORT',
        entryPrice: signal.price,
        exitPrice: signal.price,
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

  return trades.filter((trade) => {
    const change = trade.side === 'LONG'
      ? trade.exitPrice - trade.entryPrice
      : trade.entryPrice - trade.exitPrice
    return change !== 0
  })
}

function approvesTrade(
  trade: HistoricalTrade,
  dailyThreshold: number,
  hourlyThreshold: number,
): boolean {
  const longApproved = trade.dailyPosition > dailyThreshold
    && trade.hourlyPosition > hourlyThreshold
  const shortApproved = trade.dailyPosition < 100 - dailyThreshold
    && trade.hourlyPosition < 100 - hourlyThreshold
  if (longApproved === shortApproved) return false
  return trade.side === 'LONG' ? longApproved : shortApproved
}

export function optimizeAutoSideThresholds(
  chart: ForexChartData,
  dailyChart: ForexChartData,
  hourlyChart: ForexChartData,
): AutoSideOptimizationResult {
  const trades = completedTrades(chart.signals, dailyChart.candles, hourlyChart.candles)
  const winningTrades = trades.filter((trade) => (
    trade.side === 'LONG'
      ? trade.exitPrice > trade.entryPrice
      : trade.exitPrice < trade.entryPrice
  )).length
  const losingTrades = trades.length - winningTrades

  if (!winningTrades || !losingTrades) {
    throw new Error('Calculator needs at least one completed winning and one losing signal in the selected candles.')
  }

  let best: AutoSideOptimizationResult | null = null
  let bestBalancedAccuracy = Number.NEGATIVE_INFINITY
  let bestCorrectCount = -1
  let bestThresholdSum = Number.POSITIVE_INFINITY

  for (let dailyThreshold = 0; dailyThreshold <= 100; dailyThreshold += 1) {
    for (let hourlyThreshold = 0; hourlyThreshold <= 100; hourlyThreshold += 1) {
      let filteredLosingTrades = 0
      let retainedWinningTrades = 0
      let correctCount = 0

      for (const trade of trades) {
        const approved = approvesTrade(trade, dailyThreshold, hourlyThreshold)
        const winning = trade.side === 'LONG'
          ? trade.exitPrice > trade.entryPrice
          : trade.exitPrice < trade.entryPrice
        if (winning && approved) {
          retainedWinningTrades += 1
          correctCount += 1
        } else if (!winning && !approved) {
          filteredLosingTrades += 1
          correctCount += 1
        }
      }

      const balancedAccuracy = (
        filteredLosingTrades / losingTrades
        + retainedWinningTrades / winningTrades
      ) / 2
      const thresholdSum = dailyThreshold + hourlyThreshold
      const scoreDifference = balancedAccuracy - bestBalancedAccuracy
      const scoreIsBetter = scoreDifference > 1e-12
      const scoreIsTied = Math.abs(scoreDifference) <= 1e-12
      if (
        scoreIsBetter
        || (scoreIsTied && correctCount > bestCorrectCount)
        || (
          scoreIsTied
          && correctCount === bestCorrectCount
          && thresholdSum < bestThresholdSum
        )
      ) {
        bestBalancedAccuracy = balancedAccuracy
        bestCorrectCount = correctCount
        bestThresholdSum = thresholdSum
        best = {
          dailyThreshold,
          hourlyThreshold,
          evaluatedTrades: trades.length,
          losingTrades,
          winningTrades,
          filteredLosingTrades,
          retainedWinningTrades,
        }
      }
    }
  }

  if (!best) throw new Error('No valid volatility thresholds could be calculated.')
  return best
}
