import assert from 'node:assert/strict'
import test from 'node:test'
import { optimizeAutoSideThresholds } from './autoSideCalculator.ts'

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

test('balances filtering losing entries with retaining winning entries', () => {
  const result = optimizeAutoSideThresholds(
    chart([
      signal('entry_long', 1, 60, false, -24),
      signal('exit_long', 2, 55, false, -24),
      signal('entry_long', 3, 90, false, -24),
      signal('exit_long', 4, 95, false, -24),
      signal('entry_short', 5, 40, false, -24),
      signal('exit_short', 6, 45, false, -24),
      signal('entry_short', 7, 10, false, -24),
      signal('exit_short', 8, 5, false, -24),
    ]),
    history(dailyCandles),
    history(hourlyCandles),
  )

  assert.equal(result.evaluatedTrades, 4)
  assert.equal(result.losingTrades, 2)
  assert.equal(result.winningTrades, 2)
  assert.equal(result.filteredLosingTrades, 2)
  assert.equal(result.retainedWinningTrades, 2)
})

test('does not tune thresholds from repeated or unresolved entries', () => {
  assert.throws(
    () => optimizeAutoSideThresholds(
      chart([
        signal('entry_long', 1, 60, true),
        signal('entry_short', 2, 40),
      ]),
      history(dailyCandles),
      history(hourlyCandles),
    ),
    /at least one completed winning and one losing signal/,
  )
})
