import assert from 'node:assert/strict'
import test from 'node:test'
import {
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
    { dailyPosition: 80, hourlyPosition: 95, outcome: 'LONG' },
    { dailyPosition: 80, hourlyPosition: 95, outcome: 'SHORT' },
    { dailyPosition: 20, hourlyPosition: 5, outcome: 'FLAT' },
    { dailyPosition: 20, hourlyPosition: 5, outcome: 'SHORT' },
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

  assert.equal(metrics.samples, 4)
  assert.equal(metrics.longSignals, 2)
  assert.equal(metrics.shortSignals, 2)
  assert.equal(metrics.falseSignalPercent, 50)
  assert.ok(Math.abs(metrics.balancedF1Percent - (200 / 3 + 50) / 2) < 1e-10)
})

test('joint optimizer scores next-H1 candles, searches eight cutoffs and reports a chronological holdout', async () => {
  const dailyCandles = Array.from({ length: 30 }, (_, index) => {
    return candle(start + index * DAY_MS, 1.1, 1.1, 0.1)
  })
  const hourlyCandles = Array.from({ length: 400 }, (_, index) => {
    const time = start + (8 * 24 + index) * HOUR_MS
    const open = 1.1 + Math.sin((index - 1) / 8) * 0.09
    const close = 1.1 + Math.sin(index / 8) * 0.09
    return candle(time, open, close, 0.002)
  })
  const progress = []
  const result = await optimizeAutoSideThresholds(
    history(dailyCandles, [
      { signalType: 'entry_long', time: '2025-01-01T00:00:00Z', price: 999 },
    ]),
    history(hourlyCandles, [
      { signalType: 'entry_short', time: '2025-01-01T00:00:00Z', price: 0.001 },
    ]),
    thresholds,
    searchBounds,
    (update) => progress.push(update),
  )

  assert.equal(result.method, 'joint-next-hour', result.method === 'current-settings' ? result.reason : undefined)
  assert.ok(result.dailyLongMin >= 80 && result.dailyLongMin <= 90)
  assert.ok(result.dailyLongMax >= 90 && result.dailyLongMax <= 100)
  assert.ok(result.dailyShortMin >= 0 && result.dailyShortMin <= 10)
  assert.ok(result.dailyShortMax >= 10 && result.dailyShortMax <= 20)
  assert.ok(result.hourlyLongMin >= 0 && result.hourlyLongMin <= 100)
  assert.ok(result.hourlyLongMax >= 0 && result.hourlyLongMax <= 100)
  assert.ok(result.hourlyShortMin >= 0 && result.hourlyShortMin <= 100)
  assert.ok(result.hourlyShortMax >= 0 && result.hourlyShortMax <= 100)
  assert.ok(result.dailyLongMin < result.dailyLongMax)
  assert.ok(result.dailyShortMin < result.dailyShortMax)
  assert.ok(result.hourlyLongMin < result.hourlyLongMax)
  assert.ok(result.hourlyShortMin < result.hourlyShortMax)
  assert.ok(result.evaluatedCandidates > 0)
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
    reason: 'More completed H1 data with at least five moves each way in training and two each way in validation is required.',
  })
})
