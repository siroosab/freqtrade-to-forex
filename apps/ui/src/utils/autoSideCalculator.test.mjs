import assert from 'node:assert/strict'
import test from 'node:test'
import {
  classifyDailyVolatilityPosition,
  isVolatilityTradeApproved,
  optimizeAutoSideThresholds,
} from './autoSideCalculator.ts'

const DAY_MS = 24 * 60 * 60 * 1000
const HOUR_MS = 60 * 60 * 1000
const start = Date.parse('2025-01-01T00:00:00Z')

function candle(time, close, range) {
  return {
    time: new Date(time).toISOString(),
    open: close,
    high: close + range,
    low: close - range,
    close,
    complete: true,
  }
}

function dailyPrice(index) {
  const phase = index % 20
  return 1.1 + (phase <= 10 ? phase : 20 - phase) * 0.001
}

const dailyCandles = Array.from({ length: 100 }, (_, index) => (
  candle(start + index * DAY_MS, dailyPrice(index), 0.0005)
))
const hourlyCandles = Array.from({ length: 100 * 24 }, (_, index) => {
  const day = Math.floor(index / 24)
  const intraday = Math.sin(index / 5) * 0.00025
  return candle(
    start + index * HOUR_MS,
    dailyPrice(day) + intraday,
    0.0001,
  )
})

function history(candles, signals = []) {
  return {
    pair: 'EUR/USD',
    timeframe: 'H1',
    approvedTimeframe: '1h',
    approvedStrategy: 'TestStrategy',
    candles,
    signals,
    trades: [],
    indicators: { ema: [] },
  }
}

test('classifies a Daily LONG/SHORT overlap as neutral, without changing side boundaries', () => {
  assert.equal(classifyDailyVolatilityPosition(50, 30), 'NEUTRAL')
  assert.equal(classifyDailyVolatilityPosition(20, 30), 'SHORT')
  assert.equal(classifyDailyVolatilityPosition(80, 30), 'LONG')
  assert.equal(classifyDailyVolatilityPosition(50, 50), null)
  assert.equal(classifyDailyVolatilityPosition(20, 70), 'SHORT')
})

test('rejects a LONG trade when Daily conditions overlap, even if Hourly is directional', () => {
  assert.equal(isVolatilityTradeApproved('LONG', 50, 90, 30, 70), false)
  assert.equal(isVolatilityTradeApproved('LONG', 80, 90, 30, 70), true)
  assert.equal(isVolatilityTradeApproved('SHORT', 20, 10, 30, 70), true)
})

test('optimizes Daily overlap and Hourly directional ranges using candles, not signals', async () => {
  const progress = []
  const dailyChart = history(dailyCandles, [
    { signalType: 'entry_long', time: '2025-01-01T00:00:00Z', price: 999 },
  ])
  const hourlyChart = history(hourlyCandles, [
    { signalType: 'entry_short', time: '2025-01-01T00:00:00Z', price: 0.001 },
  ])
  const result = await optimizeAutoSideThresholds(
    dailyChart,
    hourlyChart,
    { dailyThreshold: 10, hourlyThreshold: 90 },
    (update) => progress.push(update),
  )

  assert.equal(result.method, 'price-ranges')
  assert.ok(result.dailyThreshold >= 0 && result.dailyThreshold <= 50)
  assert.ok(result.hourlyThreshold >= 0 && result.hourlyThreshold <= 100)
  assert.ok(result.dailyOverlapSamples >= 0)
  assert.ok(result.dailySamples > 0)
  assert.ok(result.evaluatedHourlyMoves > 0)
  assert.ok(Number.isFinite(result.longCapturedRangePercent))
  assert.ok(Number.isFinite(result.shortCapturedRangePercent))
  assert.ok(progress.some(({ stage }) => stage.includes('Phase 1/2')))
  assert.ok(progress.some(({ stage }) => stage.includes('Phase 2/2')))
  assert.equal(progress.at(-1).percent, 100)

  const withoutSignals = await optimizeAutoSideThresholds(
    history(dailyCandles),
    history(hourlyCandles),
    { dailyThreshold: 10, hourlyThreshold: 90 },
  )
  assert.deepEqual(result, withoutSignals)
})

test('keeps current thresholds when candles do not contain both directions', async () => {
  const result = await optimizeAutoSideThresholds(
    history([]),
    history([]),
    { dailyThreshold: 37, hourlyThreshold: 61 },
  )
  assert.deepEqual(result, {
    dailyThreshold: 37,
    hourlyThreshold: 61,
    method: 'current-settings',
    reason: 'More complete Daily and Hourly candles with both upward and downward moves are required.',
  })
})
