import assert from 'node:assert/strict'
import test from 'node:test'
import {
  classifyAutoSidePosition,
  optimizeAutoSideThresholds,
} from './autoSideCalculator.ts'

const chart = {
  pair: 'EUR/USD',
  timeframe: 'M15',
  approvedTimeframe: 'M15',
  approvedStrategy: 'TestStrategy',
  candles: [],
  signals: [],
  trades: [],
  indicators: { ema: [] },
}

function settings(timeframePair) {
  return {
    timeframePair,
    lowerMinPercent: 30,
    lowerMaxPercent: 80,
    higherMinPercent: 30,
    higherMaxPercent: 80,
  }
}

function history(timeframe, count) {
  const durationMs = {
    M15: 15 * 60 * 1000,
    M30: 30 * 60 * 1000,
    H1: 60 * 60 * 1000,
    H4: 4 * 60 * 60 * 1000,
    H8: 8 * 60 * 60 * 1000,
    H12: 12 * 60 * 60 * 1000,
  }[timeframe]
  const candles = Array.from({ length: count }, (_, index) => {
    const close = 1.1 + Math.sin(index / 8) * 0.001
    return {
      time: new Date(Date.parse('2025-01-01T00:00:00Z') + index * durationMs).toISOString(),
      open: close,
      high: close + 0.001,
      low: close - 0.001,
      close,
      complete: true,
    }
  })
  return { ...chart, timeframe, candles }
}

test('accepts timeframe-pair settings without treating the pair key as a range', async () => {
  const currentSettings = settings('M15_H1')
  const result = await optimizeAutoSideThresholds(
    chart,
    chart,
    currentSettings,
    'M15',
    'H1',
  )

  assert.equal(result.method, 'current-settings')
  assert.equal(result.settings, currentSettings)
  assert.match(result.reason, /M15\/H1/)
})

test('supports every configured timeframe pair in Calculator history', async () => {
  const pairs = [
    { pair: 'M15_H1', lower: 'M15', higher: 'H1' },
    { pair: 'M30_H4', lower: 'M30', higher: 'H4' },
    { pair: 'H1_H8', lower: 'H1', higher: 'H8' },
    { pair: 'H4_H12', lower: 'H4', higher: 'H12' },
  ]
  for (const { pair, lower, higher } of pairs) {
    const result = await optimizeAutoSideThresholds(
      chart,
      chart,
      settings(pair),
      lower,
      higher,
    )

    assert.equal(result.method, 'current-settings')
    assert.equal(result.settings.timeframePair, pair)
  }
})

test('calculates ranges with 4h and 12h histories', async () => {
  const result = await optimizeAutoSideThresholds(
    history('H4', 200),
    history('H12', 80),
    settings('H4_H12'),
    'H4',
    'H12',
  )

  assert.equal(result.method, 'price-ranges')
  assert.equal(result.settings.timeframePair, 'H4_H12')
  assert.ok(result.sampleCount > 0)
  assert.ok(result.validationSampleCount > 0)
  assert.ok(result.lowerMinPercent < result.lowerMaxPercent)
  assert.ok(result.higherMinPercent < result.higherMaxPercent)
  assert.ok(result.lowerMaxPercent <= 50 || result.lowerMinPercent >= 50)
  assert.ok(result.higherMaxPercent <= 50 || result.higherMinPercent >= 50)
  assert.ok(result.f1ScorePercent >= 0 && result.f1ScorePercent <= 100)
  assert.ok(result.approvalCoveragePercent >= 0 && result.approvalCoveragePercent <= 100)
})

test('blocks positions that match both LONG and SHORT conditions', () => {
  assert.deepEqual(classifyAutoSidePosition(50, 30, 80), [])
  assert.deepEqual(classifyAutoSidePosition(30, 10, 40), ['SHORT'])
  assert.deepEqual(classifyAutoSidePosition(70, 10, 40), ['LONG'])
})

test('rejects invalid numeric ranges explicitly', async () => {
  await assert.rejects(
    optimizeAutoSideThresholds(
      chart,
      chart,
      { ...settings('H4_H12'), higherMinPercent: 90, higherMaxPercent: 80 },
      'H4',
      'H12',
    ),
    { message: 'Auto side position ranges are invalid.' },
  )
})
