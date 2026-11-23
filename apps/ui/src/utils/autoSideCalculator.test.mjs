import assert from 'node:assert/strict'
import test from 'node:test'
import {
  classifyAutoSideTrend,
  classifyAutoSidePosition,
  evaluateAutoSideThresholds,
  optimizeAutoSideThresholds,
} from './autoSideCalculator.ts'

const DAY_MS = 24 * 60 * 60 * 1000
const HOUR_MS = 60 * 60 * 1000
const start = Date.parse('2025-01-01T00:00:00Z')

function candle(time, open, close, range) {
  return {
    time: new Date(time).toISOString(),
    open,
    high: Math.max(open, close) + range,
    low: Math.min(open, close) - range,
    close,
    complete: true,
  }
}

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

const thresholds = {
  dailyLongMin: 95,
  dailyLongMax: 100,
  dailyShortMin: 0,
  dailyShortMax: 85,
  hourlyLongMin: 90,
  hourlyLongMax: 100,
  hourlyShortMin: 0,
  hourlyShortMax: 10,
}

const searchBounds = {
  dailyLongMin: { min: 80, max: 90 },
  dailyLongMax: { min: 90, max: 100 },
  dailyShortMin: { min: 0, max: 10 },
  dailyShortMax: { min: 10, max: 20 },
  hourlyLongMin: { min: 0, max: 100 },
  hourlyLongMax: { min: 0, max: 100 },
  hourlyShortMin: { min: 0, max: 100 },
  hourlyShortMax: { min: 0, max: 100 },
}

test('classifies independently configured Daily and Hourly LONG/SHORT cutoffs', () => {
  assert.equal(classifyAutoSidePosition(80, 5, thresholds), 'SHORT')
  assert.equal(classifyAutoSidePosition(96, 95, thresholds), 'LONG')
  assert.equal(classifyAutoSidePosition(90, 5, thresholds), null)
  assert.equal(classifyAutoSidePosition(80, 50, thresholds), null)
})

test('overlapping side ranges and exact cutoff boundaries do not approve a direction', () => {
  assert.equal(classifyAutoSidePosition(50, 5, {
    ...thresholds,
    dailyLongMin: 40,
    dailyLongMax: 60,
    dailyShortMin: 0,
    dailyShortMax: 60,
  }), null)
  assert.equal(classifyAutoSidePosition(96, 50, {
    ...thresholds,
    hourlyLongMin: 40,
    hourlyLongMax: 60,
    hourlyShortMin: 45,
    hourlyShortMax: 55,
  }), null)
  assert.equal(classifyAutoSidePosition(85, 10, thresholds), null)
})

test('scores wrong-direction and flat next-hour signals as false positives', () => {
  const observations = [
    { dailyPosition: 80, hourlyPosition: 95, dailyTrend: 'UP', hourlyTrend: 'UP', outcome: 'UP' },
    { dailyPosition: 80, hourlyPosition: 95, dailyTrend: 'UP', hourlyTrend: 'UP', outcome: 'DOWN' },
    { dailyPosition: 20, hourlyPosition: 5, dailyTrend: 'DOWN', hourlyTrend: 'DOWN', outcome: 'NEUTRAL' },
    { dailyPosition: 20, hourlyPosition: 5, dailyTrend: 'DOWN', hourlyTrend: 'DOWN', outcome: 'DOWN' },
    { dailyPosition: 50, hourlyPosition: 50, dailyTrend: 'NEUTRAL', hourlyTrend: 'NEUTRAL', outcome: 'NEUTRAL' },
    { dailyPosition: 50, hourlyPosition: 50, dailyTrend: 'NEUTRAL', hourlyTrend: 'NEUTRAL', outcome: 'UP' },
  ]
  const metrics = evaluateAutoSideThresholds(observations, {
    dailyLongMin: 70,
    dailyLongMax: 100,
    dailyShortMin: 0,
    dailyShortMax: 30,
    hourlyLongMin: 70,
    hourlyLongMax: 100,
    hourlyShortMin: 0,
    hourlyShortMax: 30,
  })

  assert.equal(metrics.samples, 6)
  assert.equal(metrics.longSignals, 2)
  assert.equal(metrics.shortSignals, 2)
  assert.equal(metrics.neutralSignals, 2)
  assert.equal(metrics.falseSignalPercent, 50)
  assert.equal(metrics.neutralRecallPercent, 50)
  assert.ok(Math.abs(metrics.coveragePercent - (4 / 6 * 100)) < 1e-10)
  assert.equal(metrics.balancedF1Percent, 50)
})

test('trend classifier separates rising, falling and sideways synthetic histories', () => {
  const rising = Array.from({ length: 60 }, (_, index) => (
    candle(start + index * HOUR_MS, 1.1 + index * 0.001, 1.101 + index * 0.001, 0.0002)
  ))
  const falling = Array.from({ length: 60 }, (_, index) => (
    candle(start + index * HOUR_MS, 1.16 - index * 0.001, 1.159 - index * 0.001, 0.0002)
  ))
  const sideways = Array.from({ length: 60 }, (_, index) => (
    candle(start + index * HOUR_MS, 1.1, 1.1, 0.001)
  ))

  assert.equal(classifyAutoSideTrend(rising).state, 'UP')
  assert.equal(classifyAutoSideTrend(falling).state, 'DOWN')
  assert.equal(classifyAutoSideTrend(sideways).state, 'NEUTRAL')
  assert.equal(classifyAutoSideTrend(sideways.slice(0, 24)).score, null)
})

test('optimizer scores four-hour three-state labels, purges overlap and reports a chronological holdout', async () => {
  const dailyCandles = []
  let dailyPrice = 1.1
  for (let index = 0; index < 300; index += 1) {
    const change = Math.floor(index / 5) % 2 === 0 ? 0.003 : -0.003
    const close = dailyPrice + change
    dailyCandles.push(candle(start + index * DAY_MS, dailyPrice, close, 0.0005))
    dailyPrice = close
  }
  const hourlyCandles = []
  let hourlyPrice = 1.1
  for (let index = 0; index < 5000; index += 1) {
    const phase = index % 48
    const change = phase < 12 ? 0.0008 : phase < 24 ? 0 : phase < 36 ? -0.0008 : 0
    const close = hourlyPrice + change
    hourlyCandles.push(candle(
      start + (30 * 24 + index) * HOUR_MS,
      hourlyPrice,
      close,
      0.0001,
    ))
    hourlyPrice = close
  }
  const progress = []
  const trendSearchBounds = Object.fromEntries(
    Object.keys(thresholds).map((key) => [key, { min: 0, max: 100 }]),
  )
  const result = await optimizeAutoSideThresholds(
    history(dailyCandles, [
      { signalType: 'entry_long', time: '2025-01-01T00:00:00Z', price: 999 },
    ]),
    history(hourlyCandles, [
      { signalType: 'entry_short', time: '2025-01-01T00:00:00Z', price: 0.001 },
    ]),
    thresholds,
    trendSearchBounds,
    (update) => progress.push(update),
    0.0002,
  )

  assert.equal(result.method, 'joint-three-state', result.method === 'current-settings' ? result.reason : undefined)
  assert.ok(result.dailyLongMin >= 0 && result.dailyLongMin <= 100)
  assert.ok(result.dailyLongMax >= 0 && result.dailyLongMax <= 100)
  assert.ok(result.dailyShortMin >= 0 && result.dailyShortMin <= 100)
  assert.ok(result.dailyShortMax >= 0 && result.dailyShortMax <= 100)
  assert.ok(result.hourlyLongMin >= 0 && result.hourlyLongMin <= 100)
  assert.ok(result.hourlyLongMax >= 0 && result.hourlyLongMax <= 100)
  assert.ok(result.hourlyShortMin >= 0 && result.hourlyShortMin <= 100)
  assert.ok(result.hourlyShortMax >= 0 && result.hourlyShortMax <= 100)
  assert.ok(result.dailyLongMin < result.dailyLongMax)
  assert.ok(result.dailyShortMin < result.dailyShortMax)
  assert.ok(result.hourlyLongMin < result.hourlyLongMax)
  assert.ok(result.hourlyShortMin < result.hourlyShortMax)
  assert.ok(result.evaluatedCandidates > 0)
  assert.ok(result.selectionFolds >= 2)
  assert.equal(result.selection.length, result.selectionFolds)
  assert.ok(result.selection.every((fold) => fold.samples > 0))
  assert.ok(result.training.samples > result.validation.samples)
  assert.ok(Number.isFinite(result.validation.balancedF1Percent))
  assert.ok(progress.some(({ stage }) => stage.includes('holdout')))
  assert.equal(progress.at(-1).percent, 100)

})

test('keeps current independent cutoffs when the history is insufficient', async () => {
  const result = await optimizeAutoSideThresholds(
    history([]),
    history([]),
    thresholds,
    searchBounds,
  )
  assert.deepEqual(result, {
    ...thresholds,
    method: 'current-settings',
    reason: 'More contiguous H1 data with at least five UP, DOWN and NEUTRAL training outcomes and two of each in validation is required.',
  })
})
