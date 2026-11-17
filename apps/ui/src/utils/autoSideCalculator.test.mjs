import assert from 'node:assert/strict'
import test from 'node:test'
import {
  classifyDailyVolatilityPosition,
  isVolatilityTradeApproved,
  optimizeAutoSideThresholds,
} from './autoSideCalculator.ts'

const start = Date.parse('2025-01-05T00:00:00Z')
const candle = (time, high = 100, low = 1, close = 50) => ({
  time: new Date(time).toISOString(),
  open: close,
  high,
  low,
  close,
  complete: true,
})

const dailyCandles = Array.from({ length: 16 }, (_, index) => (
  candle(start - (16 - index) * 24 * 60 * 60 * 1000)
))
const hourlyCandles = Array.from({ length: 48 }, (_, index) => (
  candle(start - (48 - index) * 60 * 60 * 1000)
))

function signal(signalType, hour, price, repeat = false, mappedTimeHour = hour) {
  return {
    time: new Date(start + mappedTimeHour * 60 * 60 * 1000).toISOString(),
    signalTime: new Date(start + hour * 60 * 60 * 1000).toISOString(),
    side: signalType.endsWith('long') ? 'BUY' : 'SELL',
    price,
    sourceTimeframe: 'H1',
    signalType,
    repeat,
  }
}

function chart(signals) {
  return {
    pair: 'EUR/USD',
    timeframe: 'H1',
    approvedTimeframe: '1h',
    approvedStrategy: 'TestStrategy',
    candles: [],
    signals,
    trades: [],
    indicators: { ema: [] },
  }
}

function history(candles) {
  return { ...chart([]), candles }
}

test('classifies a Daily LONG/SHORT overlap as neutral, without changing side boundaries', () => {
  assert.equal(classifyDailyVolatilityPosition(50, 30), 'NEUTRAL')
  assert.equal(classifyDailyVolatilityPosition(20, 30), 'SHORT')
  assert.equal(classifyDailyVolatilityPosition(80, 30), 'LONG')
  assert.equal(classifyDailyVolatilityPosition(50, 50), null)
  assert.equal(classifyDailyVolatilityPosition(20, 70), 'SHORT')
})

test('calculator rejects trades when Daily overlaps, even if Hourly is directional', () => {
  assert.equal(isVolatilityTradeApproved('LONG', 50, 90, 30, 70), false)
  assert.equal(isVolatilityTradeApproved('LONG', 80, 90, 30, 70), true)
  assert.equal(isVolatilityTradeApproved('SHORT', 20, 10, 30, 70), true)
})

test('coarse search and refinement generalize to later losing and winning signals', async () => {
  const progress = []
  const result = await optimizeAutoSideThresholds(
    chart([
      signal('entry_long', 1, 60, false, -24),
      signal('exit_long', 2, 55, false, -24),
      signal('entry_long', 3, 90, false, -24),
      signal('exit_long', 4, 95, false, -24),
      signal('entry_short', 5, 40, false, -24),
      signal('exit_short', 6, 45, false, -24),
      signal('entry_short', 7, 10, false, -24),
      signal('exit_short', 8, 5, false, -24),
      signal('entry_long', 9, 20, false, -24),
      signal('exit_long', 10, 15, false, -24),
      signal('entry_long', 11, 80, false, -24),
      signal('exit_long', 12, 85, false, -24),
      signal('entry_short', 13, 80, false, -24),
      signal('exit_short', 14, 85, false, -24),
      signal('entry_short', 15, 20, false, -24),
      signal('exit_short', 16, 15, false, -24),
    ]),
    history(dailyCandles),
    history(hourlyCandles),
    { dailyThreshold: 10, hourlyThreshold: 90 },
    (update) => progress.push(update),
  )

  assert.equal(result.method, 'completed-signals')
  assert.ok(result.dailyThreshold % 1 === 0)
  assert.ok(result.hourlyThreshold % 1 === 0)
  assert.equal(result.training.evaluatedTrades, 6)
  assert.equal(result.training.losingTrades, 3)
  assert.equal(result.training.winningTrades, 3)
  assert.equal(result.training.filteredLosingTrades, 3)
  assert.equal(result.training.retainedWinningTrades, 3)
  assert.equal(result.training.balancedAccuracyPercent, 100)
  assert.equal(result.validation.evaluatedTrades, 2)
  assert.equal(result.validation.filteredLosingTrades, 1)
  assert.equal(result.validation.retainedWinningTrades, 1)
  assert.equal(result.validation.balancedAccuracyPercent, 100)
  assert.ok(result.validation.approvedGrossReturnPercent > 0)
  assert.ok(progress.some(({ stage }) => stage.includes('5% threshold grid (441/441)')))
  assert.ok(progress.some(({ stage }) => stage.includes('1%')))
  assert.equal(progress.at(-1).percent, 100)
})

test('preserves current thresholds when completed signals lack both outcomes per split', async () => {
  const signals = Array.from({ length: 8 }, (_, index) => [
    signal('entry_long', 1 + index * 2, 60),
    signal('exit_long', 2 + index * 2, 61),
  ]).flat()
  const progress = []
  const result = await optimizeAutoSideThresholds(
    chart(signals),
    history(dailyCandles),
    history(hourlyCandles),
    { dailyThreshold: 37, hourlyThreshold: 61 },
    (update) => progress.push(update),
  )

  assert.deepEqual(result, {
    dailyThreshold: 37,
    hourlyThreshold: 61,
    method: 'current-settings',
  })
  assert.match(progress.at(-1).stage, /keeping current thresholds/)
  assert.equal(progress.at(-1).percent, 100)
})

test('preserves current thresholds when there are no completed trades', async () => {
  const result = await optimizeAutoSideThresholds(
    chart([
      signal('entry_long', 1, 60, true),
      signal('entry_short', 2, 40),
    ]),
    history(dailyCandles),
    history(hourlyCandles),
    { dailyThreshold: 25, hourlyThreshold: 75 },
  )

  assert.deepEqual(result, {
    dailyThreshold: 25,
    hourlyThreshold: 75,
    method: 'current-settings',
  })
})
