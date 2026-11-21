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
  dailyShortMax: 85,
  hourlyLongMin: 90,
  hourlyShortMax: 10,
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
    dailyShortMax: 60,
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
    dailyShortMax: 30,
    hourlyLongMin: 70,
    hourlyShortMax: 30,
  })

  assert.equal(metrics.samples, 4)
  assert.equal(metrics.longSignals, 2)
  assert.equal(metrics.shortSignals, 2)
  assert.equal(metrics.falseSignalPercent, 50)
  assert.ok(Math.abs(metrics.balancedF1Percent - (200 / 3 + 50) / 2) < 1e-10)
})

test('joint optimizer scores next-H1 candles, searches four cutoffs and reports a chronological holdout', async () => {
  const dailyCandles = Array.from({ length: 30 }, (_, index) => {
    const close = 1.1 + Math.sin(index / 3) * 0.008
    return candle(start + index * DAY_MS, close, close, 0.01)
  })
  const hourlyCandles = Array.from({ length: 120 }, (_, index) => {
    const time = start + (8 * 24 + index) * HOUR_MS
    const open = 1.1 + Math.sin((index - 1) / 8) * 0.006
    const close = 1.1 + Math.sin(index / 8) * 0.006
    return candle(time, open, close, 0.001)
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
    (update) => progress.push(update),
  )

  assert.equal(result.method, 'joint-next-hour')
  assert.ok(result.dailyShortMax <= result.dailyLongMin)
  assert.ok(result.hourlyShortMax <= result.hourlyLongMin)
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
  )
  assert.deepEqual(result, {
    ...thresholds,
    method: 'current-settings',
    reason: 'More completed H1 data with at least five moves each way in training and two each way in validation is required.',
  })
})
