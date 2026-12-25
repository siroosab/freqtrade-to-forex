import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useEffect, useMemo, useState } from 'react'
import { cancelPendingOrder, closeManualPosition, createManualClientOrderId, findRecentStrategySignal, getAccountPerformanceHistory, getAccountSummary, getPortfolioRiskSummary, getAutoExecutionStatus, getBrokerPendingOrders, getBrokerPositions, getMarketQuote, getMarketStatus, getPortfolioSummary, getSetupStatus, getTradePriceHistory, modifyManualPosition, modifyPendingOrder, setAutoExecution, setFastTrade, submitLimitOrder, submitMarketOrder, type AutoExecutionResult, type BrokerPendingOrder, type BrokerTrade, type GlobalSignalEntryTracking, type TradePriceHistory } from '../api/mockApi'
import type { AccountPerformancePoint } from '../types'
import { useForexSocket } from '../hooks/useForexSocket'
import { useUiStore } from '../store/useUiStore'

type IconName = 'desk' | 'allocation' | 'monitor' | 'orders' | 'cockpit' | 'ticket' | 'pairs' | 'wallet' | 'pulse' | 'shield' | 'layers'

const ICON_PATHS: Record<IconName, string> = {
  desk: 'M3 17l5-5 4 4 8-9M15 7h5v5',
  allocation: 'M12 3v9h9A9 9 0 1 1 12 3zM15 3.5A9 9 0 0 1 20.5 9H15z',
  monitor: 'M4 5h16v11H4zM8 20h8M12 16v4',
  orders: 'M7 3h10a1 1 0 0 1 1 1v17l-3-2-3 2-3-2-3 2V4a1 1 0 0 1 1-1zM9 8h6M9 12h6',
  cockpit: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM15.5 8.5l-2 5-5 2 2-5z',
  ticket: 'M13 2L4 14h7l-1 8 9-12h-7z',
  pairs: 'M7 7h13l-3-3M17 17H4l3 3',
  wallet: 'M3 7a2 2 0 0 1 2-2h13v4M3 7v11a2 2 0 0 0 2 2h15V9H5a2 2 0 0 1-2-2zM16 14h2',
  pulse: 'M3 12h4l3-8 4 16 3-8h4',
  shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  layers: 'M12 3l9 5-9 5-9-5zM3 13l9 5 9-5',
}

function Icon({ name }: { name: IconName }) {
  return (
    <svg className="ui-icon" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={ICON_PATHS[name]} />
    </svg>
  )
}

type PerformanceRange = 'day' | 'week' | 'month' | 'sixMonths'
type MiniChartPoint = { label: string; value: number; title: string }

const PERFORMANCE_RANGES: Array<{ id: PerformanceRange; label: string }> = [
  { id: 'day', label: '1D' },
  { id: 'week', label: '1W' },
  { id: 'month', label: '1M' },
  { id: 'sixMonths', label: '6M' },
]

function formatPerformanceMoney(value: number, currency: string): string {
  const sign = value > 0 ? '+' : ''
  return `${sign}${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${currency}`
}

function formatPerformanceDate(value: string, hourly = false): string {
  const date = new Date(hourly ? value : `${value}T00:00:00Z`)
  if (!Number.isFinite(date.getTime())) return value
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: 'UTC',
    ...(hourly
      ? { hour: '2-digit', minute: '2-digit' }
      : { day: '2-digit', month: 'short' }),
  }).format(date)
}

function MiniLineChart({ points, label }: { points: MiniChartPoint[]; label: string }) {
  const width = 520
  const height = 156
  const left = 52
  const right = 12
  const top = 12
  const bottom = 25
  const values = points.map((point) => point.value)
  const minimum = Math.min(0, ...values)
  const maximum = Math.max(0, ...values)
  const valueRange = maximum - minimum || 1
  const plotWidth = width - left - right
  const plotHeight = height - top - bottom
  const coordinates = points.map((point, index) => ({
    ...point,
    x: left + (points.length < 2 ? plotWidth / 2 : (index / (points.length - 1)) * plotWidth),
    y: top + ((maximum - point.value) / valueRange) * plotHeight,
  }))
  const line = coordinates.map((point, index) => `${index === 0 ? 'M' : 'L'} ${point.x} ${point.y}`).join(' ')
  const zeroY = top + (maximum / valueRange) * plotHeight
  const axisLabels = [coordinates[0], coordinates[Math.floor((coordinates.length - 1) / 2)], coordinates.at(-1)]
    .filter((point, index, list): point is (typeof coordinates)[number] => Boolean(point) && list.indexOf(point) === index)

  return (
    <svg
      className="performance-line-chart"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={label}
    >
      <title>{label}</title>
      <line className="performance-grid-line" x1={left} x2={width - right} y1={top} y2={top} />
      <line className="performance-zero-line" x1={left} x2={width - right} y1={zeroY} y2={zeroY} />
      <line className="performance-grid-line" x1={left} x2={width - right} y1={height - bottom} y2={height - bottom} />
      <text className="performance-axis-label" x={left - 7} y={top + 4} textAnchor="end">
        {maximum.toLocaleString(undefined, { maximumFractionDigits: 0 })}
      </text>
      <text className="performance-axis-label" x={left - 7} y={height - bottom} textAnchor="end">
        {minimum.toLocaleString(undefined, { maximumFractionDigits: 0 })}
      </text>
      <path className="performance-line" d={line} />
      {coordinates.map((point) => (
        <circle className="performance-point" key={`${point.label}-${point.title}`} cx={point.x} cy={point.y} r="2.5">
          <title>{point.title}</title>
        </circle>
      ))}
      {axisLabels.map((point) => (
        <text className="performance-axis-label" key={point.label} x={point.x} y={height - 5} textAnchor="middle">
          {point.label}
        </text>
      ))}
    </svg>
  )
}

function PerformanceDataTable({
  rows,
  financeBalance = false,
}: {
  rows: Array<AccountPerformancePoint & { label: string }>
  financeBalance?: boolean
}) {
  return (
    <details className="performance-data-details">
      <summary>View {rows.length} data points</summary>
      <div className="performance-data-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">Time</th>
              {financeBalance
                ? <><th scope="col">Finance</th><th scope="col">Balance</th></>
                : <><th scope="col">Realized P/L</th><th scope="col">Finance</th><th scope="col">Net P/L</th></>}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.label}>
                <th scope="row">{row.label}</th>
                {financeBalance
                  ? <><td>{row.finance}</td><td>{row.cumulativeFinance ?? '—'}</td></>
                  : <><td>{row.realizedPnl}</td><td>{row.finance}</td><td>{row.netProfit}</td></>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  )
}

function formatMarketCountdown(transitionAt: string | null | undefined, now: number): string | null {
  if (!transitionAt) return null
  const remaining = Date.parse(transitionAt) - now
  if (!Number.isFinite(remaining) || remaining < 0) return null
  const totalMinutes = Math.ceil(remaining / 60_000)
  const days = Math.floor(totalMinutes / 1440)
  const hours = Math.floor((totalMinutes % 1440) / 60)
  const minutes = totalMinutes % 60
  if (days > 0) return `${days}d ${hours}h`
  if (hours > 0) return `${hours}h ${minutes}m`
  return `${minutes}m`
}

function formatLondonTransition(transitionAt: string | null | undefined): string | null {
  if (!transitionAt) return null
  const timestamp = Date.parse(transitionAt)
  if (!Number.isFinite(timestamp)) return null
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Europe/London',
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).format(timestamp)
}

function formatFastTradeCountdown(milliseconds: number): string {
  const totalSeconds = Math.max(0, Math.ceil(milliseconds / 1000))
  const minutes = Math.floor(totalSeconds / 60)
  return `${minutes}:${String(totalSeconds % 60).padStart(2, '0')}`
}

function formatTradePrice(value: number, reference: string): string {
  const precision = Math.min(8, Math.max(2, reference.split('.')[1]?.length ?? 2))
  return value.toLocaleString(undefined, {
    minimumFractionDigits: precision,
    maximumFractionDigits: precision,
  })
}

function getTradeAgeHours(openedAt: string | null, now: number): number | null {
  if (!openedAt) return null
  const opened = Date.parse(openedAt)
  return Number.isFinite(opened) && Number.isFinite(now)
    ? Math.max(0, (now - opened) / 3_600_000)
    : null
}

function formatTradeAge(hours: number | null): string {
  if (hours === null) return 'Trade time unavailable'
  if (hours < 1) return `${Math.max(1, Math.floor(hours * 60))}m elapsed`
  const days = Math.floor(hours / 24)
  const remainingHours = Math.floor(hours % 24)
  return days > 0 ? `${days}d ${remainingHours}h elapsed` : `${Math.floor(hours)}h elapsed`
}

function formatCycleDuration(minutes: number): string {
  if (minutes < 60) return `${Math.round(minutes)}m`
  const days = Math.floor(minutes / 1440)
  const remainingMinutes = Math.round(minutes % 1440)
  const remainingHours = Math.floor(remainingMinutes / 60)
  const minutesAfterHours = remainingMinutes % 60
  return days > 0
    ? `${days}d${remainingHours > 0 ? ` ${remainingHours}h` : ''}${minutesAfterHours > 0 ? ` ${minutesAfterHours}m` : ''}`
    : `${remainingHours}h${minutesAfterHours > 0 ? ` ${minutesAfterHours}m` : ''}`
}

function formatSignalAge(signalTime: string, now: number): string | null {
  const timestamp = Date.parse(signalTime)
  const ageHours = (now - timestamp) / 3_600_000
  if (!Number.isFinite(timestamp) || ageHours < 0 || ageHours >= 24) return null
  return ageHours < 1 ? '<1h ago' : `${Math.floor(ageHours)}h ago`
}

function trailingTimeMultiplier(elapsedMinutes: number, cycleMinutes: number): number {
  return Math.max(0, 1 - elapsedMinutes / cycleMinutes)
}

function trailingCycleForPosition(position: BrokerTrade, fallback: number): number | null {
  const profile = position.trailingProfile
  if (!profile) return fallback
  if (
    profile.status !== 'ready'
    || (profile.mode === 'automatic' && profile.cycleMinutes === null)
  ) return null
  return profile.cycleMinutes ?? fallback
}

function TradeCycleChart({
  ageHours,
  closed,
  cycleMinutes,
  initialActivationOffsetPips,
}: {
  ageHours: number | null
  closed: boolean
  cycleMinutes: number
  initialActivationOffsetPips: string | null
}) {
  const width = 360
  const left = 54
  const right = 340
  const top = 18
  const bottom = 105
  const initialOffset = initialActivationOffsetPips === null
    ? Number.NaN
    : Number(initialActivationOffsetPips)
  const hasOffset = Number.isFinite(initialOffset) && initialOffset > 0
  const x = (minute: number) => left + (minute / cycleMinutes) * (right - left)
  const y = (pips: number) => bottom - (pips / initialOffset) * (bottom - top)
  const wave = hasOffset
    ? Array.from({ length: 49 }, (_, index) => {
      const minute = cycleMinutes * index / 48
      const pips = initialOffset * trailingTimeMultiplier(minute, cycleMinutes)
      return `${index === 0 ? 'M' : 'L'} ${x(minute)} ${y(pips)}`
    }).join(' ')
    : ''
  const elapsed = Math.min((ageHours ?? 0) * 60, cycleMinutes)
  const requiredPips = ageHours === null || !hasOffset
    ? null
    : initialOffset * trailingTimeMultiplier(elapsed, cycleMinutes)
  const markerX = x(elapsed)
  const markerY = requiredPips === null ? null : y(requiredPips)
  const formatPips = (value: number) => Number(value.toFixed(2)).toString()
  const label = requiredPips === null
    ? 'Trade time unavailable'
    : `${closed ? 'At close' : 'Now'}: ${formatPips(requiredPips)} pips required for profit trailing after ${formatTradeAge(ageHours)}`

  return (
    <svg className="trade-cycle-chart" viewBox={`0 0 ${width} 132`} role="img" aria-label={`Profit trailing activation threshold decreases continuously from ${hasOffset ? `${formatPips(initialOffset)} pips` : 'unavailable'} at trade open to breakeven at ${formatCycleDuration(cycleMinutes)}. ${label}. The initial trailing gap is not shown.`}>
      <title>Trailing distance time cycle</title>
      <line className="trade-chart-grid" x1={left} x2={right} y1={top} y2={top} />
      <line className="trade-chart-grid" x1={left} x2={right} y1={bottom} y2={bottom} />
      {hasOffset && <path className="trade-cycle-line" d={wave} />}
      {requiredPips !== null && markerY !== null && (
        <>
          <line className="trade-cycle-cursor" x1={markerX} x2={markerX} y1={top - 2} y2={bottom} />
          <circle className="trade-cycle-marker" cx={markerX} cy={markerY} r="5" />
        </>
      )}
      <text className="trade-chart-axis" x={left - 7} y={top + 4} textAnchor="end">{hasOffset ? `${formatPips(initialOffset)} pips` : '—'}</text>
      <text className="trade-chart-axis" x={left - 7} y={bottom + 4} textAnchor="end">0 pips</text>
      <text className="trade-chart-axis" x={left} y="126" textAnchor="middle">Open</text>
      <text className="trade-chart-axis" x={x(cycleMinutes / 3)} y="126" textAnchor="middle">{formatCycleDuration(cycleMinutes / 3)}</text>
      <text className="trade-chart-axis" x={x(cycleMinutes * 2 / 3)} y="126" textAnchor="middle">{formatCycleDuration(cycleMinutes * 2 / 3)}</text>
      <text className="trade-chart-axis" x={right} y="126" textAnchor="middle">{formatCycleDuration(cycleMinutes)}</text>
    </svg>
  )
}

function TradePriceChart({
  trade,
  history,
}: {
  trade: BrokerTrade
  history: TradePriceHistory
}) {
  const candles = history.candles
    .map((candle) => ({
      ...candle,
      highValue: Number(candle.high),
      lowValue: Number(candle.low),
      closeValue: Number(candle.close),
    }))
    .filter((candle) => [candle.highValue, candle.lowValue, candle.closeValue].every(Number.isFinite))
  if (!candles.length) {
    return <p className="trade-chart-empty">No price candles were returned for this trade.</p>
  }

  const entry = Number(trade.entryPrice)
  const currentPrice = trade.status === 'open' ? trade.currentPrice : trade.exitPrice
  const current = currentPrice ? Number(currentPrice) : Number.NaN
  const stop = trade.stopLoss ? Number(trade.stopLoss) : null
  const virtualStop = trade.virtualStopPrice ? Number(trade.virtualStopPrice) : null
  const target = trade.takeProfit ? Number(trade.takeProfit) : null
  const plottedEntry = Number.isFinite(entry) ? entry : candles[0].closeValue
  const levels = [
    ...candles.flatMap((candle) => [candle.highValue, candle.lowValue]),
    plottedEntry,
    ...(Number.isFinite(current) ? [current] : []),
    ...(virtualStop !== null && Number.isFinite(virtualStop) ? [virtualStop] : []),
  ]
  const minimum = Math.min(...levels)
  const maximum = Math.max(...levels)
  const padding = Math.max((maximum - minimum) * 0.12, Math.abs(minimum) * 0.00001)
  const lowBound = minimum - padding
  const highBound = maximum + padding
  const left = 14
  const right = 408
  const top = 14
  const bottom = 126
  const x = (index: number) => left + (candles.length < 2 ? (right - left) / 2 : (index / (candles.length - 1)) * (right - left))
  const y = (price: number) => top + ((highBound - price) / (highBound - lowBound)) * (bottom - top)
  const stride = Math.max(1, Math.ceil(candles.length / 180))
  const sampled = candles.filter((_, index) => index % stride === 0 || index === candles.length - 1)
  const highs = sampled.map((candle) => candle.highValue)
  const lows = sampled.map((candle) => candle.lowValue)
  const closes = sampled.map((candle) => candle.closeValue)
  const pathFor = (values: number[]) => values
    .map((value, index) => `${index === 0 ? 'M' : 'L'} ${x(candles.indexOf(sampled[index]))} ${y(value)}`)
    .join(' ')
  const highPath = pathFor(highs)
  const lowPath = pathFor(lows)
  const closePath = pathFor(closes)
  const areaPath = `${pathFor(highs)} ${lows.map((value, index) => ({
    value,
    candleIndex: candles.indexOf(sampled[index]),
  })).reverse().map(({ value, candleIndex }) => `L ${x(candleIndex)} ${y(value)}`).join(' ')} Z`
  const high = Math.max(...candles.map((candle) => candle.highValue))
  const low = Math.min(...candles.map((candle) => candle.lowValue))
  const entryPrice = Number.isFinite(entry) ? entry : candles[0].closeValue
  const favorable = Math.max(0, trade.side === 'BUY' ? high - entryPrice : entryPrice - low)
  const adverse = Math.max(0, trade.side === 'BUY' ? entryPrice - low : high - entryPrice)
  const reference = trade.currentPrice ?? trade.exitPrice ?? trade.entryPrice
  const priceLevels = [
    { name: 'Entry', value: entry, className: 'entry' },
    { name: trade.status === 'open' ? 'Current' : 'Exit', value: current, className: 'current' },
    { name: 'Broker stop', value: stop, className: 'stop' },
    { name: 'Bot trigger', value: virtualStop, className: 'virtual-stop' },
    { name: 'Target', value: target, className: 'target' },
  ]
  const distanceTo = (level: number | null) => (
    Number.isFinite(current) && level !== null && Number.isFinite(level)
      ? Math.abs(current - level)
      : null
  )
  const stopDistanceTo = distanceTo(stop)
  const targetDistanceTo = distanceTo(target)
  const closePrice = trade.status === 'closed'
    ? Number.isFinite(current) ? current : null
    : trade.stopLossType === 'trailing' && stop !== null && Number.isFinite(stop) ? stop : null

  return (
    <div className="trade-price-chart-wrap">
      <svg className="trade-price-chart" viewBox="0 0 422 150" role="img" aria-label={`${trade.symbol} mid-price range from trade open to ${trade.status === 'open' ? 'now' : 'close'}. Highest ${formatTradePrice(high, reference)}, lowest ${formatTradePrice(low, reference)}.`}>
        <title>{trade.symbol} price movement during this trade</title>
        <line className="trade-chart-grid" x1={left} x2={right} y1={top} y2={top} />
        <line className="trade-chart-grid" x1={left} x2={right} y1={(top + bottom) / 2} y2={(top + bottom) / 2} />
        <line className="trade-chart-grid" x1={left} x2={right} y1={bottom} y2={bottom} />
        <path className="trade-price-range" d={areaPath} />
        {priceLevels.map((level) => (
          level.value !== null && Number.isFinite(level.value) && level.value >= lowBound && level.value <= highBound
            ? <line key={level.name} className={`trade-price-guide ${level.className}`} x1={left} x2={right} y1={y(level.value)} y2={y(level.value)}>
                <title>{`${level.name}: ${formatTradePrice(level.value, reference)}`}</title>
              </line>
            : null
        ))}
        <path className="trade-price-close" d={closePath} />
        <path className="trade-price-high" d={highPath} />
        <path className="trade-price-low" d={lowPath} />
        {Number.isFinite(current) && (
          <circle className="trade-price-current-marker" cx={right} cy={y(current)} r="4">
            <title>{`${trade.status === 'open' ? 'Current' : 'Exit'}: ${formatTradePrice(current, reference)}`}</title>
          </circle>
        )}
        <text className="trade-chart-axis" x={left} y="146" textAnchor="start">Entry</text>
        <text className="trade-chart-axis" x={right} y="146" textAnchor="end">{trade.status === 'open' ? 'Now' : 'Close'}</text>
      </svg>
      <div className="trade-chart-legend" aria-hidden="true">
        <span><i className="entry" />Entry</span>
        <span><i className="current" />{trade.status === 'open' ? 'Current' : 'Exit'}</span>
        {trade.stopLoss && <span><i className="stop" />Stop</span>}
        {trade.virtualStopPrice && <span><i className="virtual-stop" />Bot trigger</span>}
        {trade.takeProfit && <span><i className="target" />Target</span>}
      </div>
      <dl className="trade-chart-stats">
        {(trade.status === 'closed' || trade.stopLossType === 'trailing') && (
          <div className={trade.status === 'closed' ? 'closed-trade-price' : 'trailing-close-price'}>
            <dt>{trade.status === 'closed' ? 'Closed at' : 'Trailing close trigger'}</dt>
            <dd>{closePrice === null ? '—' : formatTradePrice(closePrice, reference)}</dd>
          </div>
        )}
        <div><dt>High</dt><dd>{formatTradePrice(high, reference)}</dd></div>
        <div><dt>Low</dt><dd>{formatTradePrice(low, reference)}</dd></div>
        <div><dt>Favorable move</dt><dd className={favorable >= 0 ? 'positive' : 'negative'}>{formatTradePrice(Math.abs(favorable), reference)}</dd></div>
        <div><dt>Adverse move</dt><dd className={adverse >= 0 ? 'negative' : 'positive'}>{formatTradePrice(Math.abs(adverse), reference)}</dd></div>
        <div><dt>To broker stop</dt><dd>{stopDistanceTo === null ? '—' : formatTradePrice(stopDistanceTo, reference)}</dd></div>
        {virtualStop !== null && Number.isFinite(virtualStop) && (
          <div><dt>Bot trigger</dt><dd>{formatTradePrice(Math.abs(current - virtualStop), reference)}</dd></div>
        )}
        <div><dt>To target</dt><dd>{targetDistanceTo === null ? '—' : formatTradePrice(targetDistanceTo, reference)}</dd></div>
      </dl>
    </div>
  )
}

function TradeDetailsPanel({
  trade,
  accountCurrency,
  now,
  cycleMinutes,
  initialActivationOffsetPips,
}: {
  trade: BrokerTrade
  accountCurrency: string
  now: number
  cycleMinutes: number
  initialActivationOffsetPips: string | null
}) {
  const historyQuery = useQuery({
    queryKey: ['trade-price-history', trade.id, trade.openedAt, trade.closedAt],
    queryFn: () => {
      if (!trade.openedAt) throw new Error('Trade open time is unavailable')
      return getTradePriceHistory(trade.symbol, trade.openedAt, trade.closedAt ?? undefined)
    },
    enabled: Boolean(trade.openedAt),
    refetchInterval: trade.status === 'open' ? 60_000 : false,
    retry: false,
  })
  const ageHours = getTradeAgeHours(
    trade.openedAt,
    trade.status === 'closed' && trade.closedAt ? Date.parse(trade.closedAt) : now,
  )
  const profile = trade.trailingProfile
  const automaticProfilePending = profile?.mode === 'automatic'
    && (profile.status !== 'ready'
      || profile.cycleMinutes === null
      || profile.activationOffsetPips === null
      || profile.initialGapPips === null)
  const effectiveCycleMinutes = profile?.status === 'ready'
    && profile.cycleMinutes !== null
    ? profile.cycleMinutes
    : cycleMinutes
  const effectiveActivationOffsetPips = profile?.status === 'ready'
    && profile.activationOffsetPips !== null
    ? profile.activationOffsetPips
    : profile?.mode === 'automatic' ? null : initialActivationOffsetPips
  const effectiveInitialGapPips = profile?.status === 'ready'
    && profile.initialGapPips !== null
    ? profile.initialGapPips
    : null
  const pnl = Number(trade.pnl)
  const stopDistance = trade.currentPrice && trade.stopLoss
    ? Math.abs(Number(trade.currentPrice) - Number(trade.stopLoss))
    : null
  const targetDistance = trade.currentPrice && trade.takeProfit
    ? Math.abs(Number(trade.currentPrice) - Number(trade.takeProfit))
    : null

  return (
    <section className="trade-details-panel" id={`trade-details-${trade.id}`} aria-label={`${trade.symbol} trade details`}>
      <div className="trade-details-heading">
        <div>
          <h4>{trade.symbol} price path</h4>
          <p>OANDA mid-price candles · {historyQuery.data?.granularity ?? 'loading resolution'}</p>
        </div>
        <span>{formatTradeAge(ageHours)}</span>
      </div>
      <div className="trade-details-grid">
        <section className="trade-detail-chart-block">
          <div className="trade-detail-chart-heading">
            <div>
              <h5>Trailing distance cycle</h5>
              <p>{automaticProfilePending
                ? `Automatic profile ${profile?.status === 'pending' ? 'is being calculated' : 'is unavailable'}.`
                : `${profile?.mode === 'automatic' ? 'Automatic trade snapshot' : 'Manual account profile'} · ${formatCycleDuration(effectiveCycleMinutes)} cycle.`}</p>
            </div>
            <strong>{automaticProfilePending || ageHours === null || effectiveActivationOffsetPips === null
              ? '—'
              : `${(Number(effectiveActivationOffsetPips) * trailingTimeMultiplier(ageHours * 60, effectiveCycleMinutes)).toFixed(2)} pips`}</strong>
          </div>
          {automaticProfilePending
            ? <p className="trade-chart-empty" role="status">
                The automatic cycle and pip values are shown after the trade profile snapshot is available; manual settings are not substituted.
              </p>
            : <>
                <TradeCycleChart
                  ageHours={ageHours}
                  closed={trade.status === 'closed'}
                  cycleMinutes={effectiveCycleMinutes}
                  initialActivationOffsetPips={effectiveActivationOffsetPips}
                />
                <p className="trade-chart-caption">
                  Activation buffer: {effectiveActivationOffsetPips ?? '—'} pips at open → 0 pips at {formatCycleDuration(effectiveCycleMinutes)}.
                  {effectiveInitialGapPips !== null && ` Initial gap: ${effectiveInitialGapPips} pips.`}
                  {' '}The broker stop distance and its minimum can change the actual close level.
                </p>
              </>}
        </section>
        <section className="trade-detail-chart-block">
          <div className="trade-detail-chart-heading">
            <div><h5>Movement since entry</h5><p>{historyQuery.data ? `${historyQuery.data.candles.length} candles · ${trade.status === 'open' ? 'through now' : 'through close'}` : 'Observed range from broker candles'}</p></div>
            <strong className={pnl < 0 ? 'negative' : 'positive'}>{Number.isFinite(pnl) ? `${pnl > 0 ? '+' : ''}${trade.pnl}${accountCurrency ? ` ${accountCurrency}` : ''}` : '—'}</strong>
          </div>
          {historyQuery.isLoading
            ? <p className="trade-chart-empty" role="status">Loading price history…</p>
            : historyQuery.isError
              ? <p className="trade-chart-empty trade-chart-error" role="status">{historyQuery.error instanceof Error ? historyQuery.error.message : 'Price history unavailable.'}</p>
              : historyQuery.data
                ? <TradePriceChart trade={trade} history={historyQuery.data} />
                : <p className="trade-chart-empty">Trade open time is unavailable, so its price range cannot be shown.</p>}
        </section>
      </div>
      {trade.status === 'open' && (
        <div className="trade-detail-levels">
          {trade.virtualStopPrice && <span>Bot trigger <strong>{trade.virtualStopPrice}</strong><small>{trade.virtualStopActivated ? 'Reached' : 'Waiting'}</small></span>}
          <span>Broker stop <strong>{trade.stopLoss ?? 'Not set'}</strong>{stopDistance !== null && <small>Δ {formatTradePrice(stopDistance, trade.currentPrice ?? trade.entryPrice)}</small>}</span>
          <span>Target <strong>{trade.takeProfit ?? 'Not set'}</strong>{targetDistance !== null && <small>Δ {formatTradePrice(targetDistance, trade.currentPrice ?? trade.entryPrice)}</small>}</span>
          {trade.stopLossType === 'trailing' && trade.trailingStopDistance && <span>Trailing gap <strong>{trade.trailingStopDistance}</strong></span>}
        </div>
      )}
    </section>
  )
}

function GlobalSignalEntryChart({
  tracker,
  now,
}: {
  tracker: GlobalSignalEntryTracking
  now: number
}) {
  const precision = Number.isInteger(tracker.displayPrecision)
    ? Math.min(10, Math.max(0, tracker.displayPrecision))
    : 5
  const samples = tracker.samples
    .map((sample) => ({
      ...sample,
      timestamp: Date.parse(sample.time),
      priceValue: Number(sample.price),
      supertrendValue: sample.supertrend
        ? Number(sample.supertrend)
        : tracker.algorithmVersion?.startsWith('minute-supertrend-v')
          ? Number.NaN
          : Number(sample.triggerPrice),
    }))
    .filter((sample) => Number.isFinite(sample.priceValue)
      && sample.priceValue > 0
      && Number.isFinite(sample.timestamp))
  const minuteRanges = (tracker.minuteHistory ?? [])
    .map((candle) => ({
      timestamp: Date.parse(candle.time),
      high: Number(candle.high),
      low: Number(candle.low),
      supertrend: Number(candle.supertrend),
    }))
    .filter((candle) => Number.isFinite(candle.timestamp)
      && Number.isFinite(candle.high)
      && Number.isFinite(candle.low)
      && candle.low > 0
      && candle.high >= candle.low)
  const plotSamples = samples.length ? samples : [{
    time: tracker.quoteTime,
    timestamp: Date.parse(tracker.quoteTime),
    priceValue: Number(tracker.currentPrice),
    supertrendValue: tracker.currentSupertrend
      ? Number(tracker.currentSupertrend)
      : Number.NaN,
  }].filter((sample) => Number.isFinite(sample.priceValue)
    && sample.priceValue > 0
    && Number.isFinite(sample.timestamp))
  if (!plotSamples.length) {
    return <p className="entry-tracking-chart-empty">Valid quote samples are not available.</p>
  }

  const left = 54
  const right = 506
  const top = 14
  const bottom = 128
  const prices = plotSamples.flatMap((sample) => [
    sample.priceValue,
    ...(Number.isFinite(sample.supertrendValue) && sample.supertrendValue > 0
      ? [sample.supertrendValue]
      : []),
  ]).concat(minuteRanges.flatMap((candle) => [
    candle.high,
    candle.low,
    ...(Number.isFinite(candle.supertrend) && candle.supertrend > 0
      ? [candle.supertrend]
      : []),
  ]))
  const low = Math.min(...prices)
  const high = Math.max(...prices)
  const padding = Math.max((high - low) * 0.12, Math.abs(high) * 0.000001)
  const lowBound = low - padding
  const highBound = high + padding
  const firstTime = Math.min(
    plotSamples[0].timestamp,
    ...minuteRanges.map((candle) => candle.timestamp),
  )
  const lastTime = Math.max(
    plotSamples[plotSamples.length - 1].timestamp,
    ...minuteRanges.map((candle) => candle.timestamp),
  )
  const hasTimeRange = Number.isFinite(firstTime)
    && Number.isFinite(lastTime)
    && lastTime > firstTime
  const xForTime = (timestamp: number) => left + (
    hasTimeRange
      ? ((timestamp - firstTime) / (lastTime - firstTime)) * (right - left)
      : (right - left) / 2
  )
  const x = (index: number) => left + (
    hasTimeRange
      ? ((plotSamples[index].timestamp - firstTime) / (lastTime - firstTime)) * (right - left)
      : (plotSamples.length < 2 ? (right - left) / 2 : (index / (plotSamples.length - 1)) * (right - left))
  )
  const y = (value: number) => top + ((highBound - value) / (highBound - lowBound)) * (bottom - top)
  const path = (key: 'priceValue' | 'supertrendValue') => plotSamples
    .map((sample, index) => ({ sample, index }))
    .filter(({ sample }) => Number.isFinite(sample[key]) && sample[key] > 0)
    .map(({ sample, index }, pathIndex) => `${pathIndex === 0 ? 'M' : 'L'} ${x(index)} ${y(sample[key])}`)
    .join(' ')
  const trackerStatus = tracker.status === 'tracking'
    ? 'Waiting'
    : tracker.status === 'triggered'
      ? 'Completed'
      : tracker.status === 'expired'
        ? 'Wait ended'
        : 'Rejected'
  const statusEmoji = tracker.status === 'tracking'
    ? '👀'
    : tracker.status === 'triggered'
      ? '✅'
      : tracker.status === 'expired'
        ? '⏱️'
        : '❌'
  const requiredCandles = tracker.supertrendCandlesRequired ?? 10
  const historicalConfirmedCandles = (() => {
    let confirmed = 0
    for (const candle of [...(tracker.minuteHistory ?? [])].reverse()) {
      if (
        candle.side !== tracker.side
        || !candle.supertrend
        || !Number.isFinite(Number(candle.supertrend))
      ) {
        break
      }
      confirmed += 1
      if (confirmed >= requiredCandles) break
    }
    return confirmed
  })()
  const confirmedCandles = Math.max(
    0,
    Math.min(
      requiredCandles,
      tracker.supertrendCandlesConfirmed ?? historicalConfirmedCandles,
    ),
  )
  const remainingCandles = Math.max(
    0,
    tracker.supertrendCandlesRemaining ?? requiredCandles - confirmedCandles,
  )
  const formatPrice = (value: number) => value.toFixed(precision)
  const formatTime = (value: string) => {
    const timestamp = Date.parse(value)
    return Number.isFinite(timestamp)
      ? new Date(timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
      : '—'
  }
  const formatTimestamp = (value: number) => Number.isFinite(value)
    ? formatTime(new Date(value).toISOString())
    : '—'
  const midpointTime = firstTime + (lastTime - firstTime) / 2
  const remainingSeconds = tracker.expiresAt
    ? Math.max(0, Math.ceil((Date.parse(tracker.expiresAt) - now) / 1000))
    : null
  const remainingLabel = remainingSeconds === null
    ? '—'
    : `${Math.floor(remainingSeconds / 60)}:${String(remainingSeconds % 60).padStart(2, '0')}`
  const signalAge = formatSignalAge(tracker.signalTime, now)
  const orderStatus = tracker.entryOrderStatus === 'filled'
    ? 'Order filled'
    : tracker.entryOrderStatus === 'entry_pending'
      ? 'Limit order pending'
      : tracker.entryOrderStatus === 'queued'
        ? 'Order queued'
      : tracker.entryOrderStatus
        ? tracker.entryOrderStatus.replaceAll('_', ' ')
        : null
  const trendLabel = tracker.supertrendSide ?? 'NEUTRAL'
  const rejectionReason = tracker.cancelReason
    ? tracker.cancelReason.replaceAll('_', ' ')
    : 'Entry conditions or account risk rules were not met.'

  return (
    <article
      className={`entry-tracking-card entry-tracking-card--${tracker.side.toLowerCase()} entry-tracking-card--${tracker.status}`}
      aria-label={`${tracker.pair} ${tracker.side} entry: ${trackerStatus}`}
    >
      <header className="entry-tracking-heading">
        <div>
          <strong>{tracker.pair}</strong>
          <span className={`entry-tracking-side entry-tracking-side--${tracker.side.toLowerCase()}`}>
            <span
              className={`entry-tracking-status-emoji${tracker.status === 'tracking' ? ' entry-tracking-status-emoji--blinking' : ''}`}
              aria-hidden="true"
            >
              {statusEmoji}
            </span>
            {tracker.side} entry · {trackerStatus}
          </span>
        </div>
        <small>Signal {formatTime(tracker.signalTime)}{signalAge ? ` · ${signalAge}` : ''}</small>
      </header>
      <div className="entry-tracking-chart-heading">
        <span>1-minute close and Supertrend</span>
        <strong>
          🕯️ {confirmedCandles}/{requiredCandles} valid
          {remainingCandles > 0 ? ` · ${remainingCandles} left` : ''}
        </strong>
      </div>
      <div
        className={`entry-tracking-candle-progress entry-tracking-candle-progress--${tracker.status}`}
        role="meter"
        aria-valuemin={0}
        aria-valuemax={requiredCandles}
        aria-valuenow={confirmedCandles}
        aria-valuetext={`${confirmedCandles} of ${requiredCandles} valid one-minute candles; ${remainingCandles} remaining`}
        aria-label="One-minute Supertrend confirmation"
      >
        <div aria-hidden="true">
          {Array.from({ length: requiredCandles }, (_, index) => (
            <i key={index} className={index < confirmedCandles ? 'is-confirmed' : ''} />
          ))}
        </div>
        <strong>
          {remainingCandles > 0
            ? `${remainingCandles} candle${remainingCandles === 1 ? '' : 's'} remaining`
            : `${requiredCandles}/${requiredCandles} confirmed`}
        </strong>
      </div>
      <svg
        className="entry-tracking-chart"
        viewBox="0 0 520 156"
        role="img"
        aria-label={`${tracker.pair} ${tracker.side} entry ${trackerStatus}. ${confirmedCandles} of ${requiredCandles} valid one-minute Supertrend candles confirmed; ${remainingCandles} remaining. Current quote ${formatPrice(Number(tracker.currentPrice))}; one-minute Supertrend ${tracker.currentSupertrend ? formatPrice(Number(tracker.currentSupertrend)) : 'unavailable'}; direction ${trendLabel}.`}
      >
        <title>{`${tracker.pair} ${tracker.side} one-minute Supertrend entry confirmation`}</title>
        {[top, (top + bottom) / 2, bottom].map((lineY) => (
          <line key={lineY} className="entry-tracking-gridline" x1={left} x2={right} y1={lineY} y2={lineY} />
        ))}
        {minuteRanges.map((candle) => (
          <line
            key={candle.timestamp}
            className="entry-tracking-minute-range"
            x1={xForTime(candle.timestamp)}
            x2={xForTime(candle.timestamp)}
            y1={y(candle.high)}
            y2={y(candle.low)}
          >
            <title>{`One-minute range ${formatPrice(candle.low)}–${formatPrice(candle.high)}`}</title>
          </line>
        ))}
        <path className="entry-tracking-line entry-tracking-line--supertrend" d={path('supertrendValue')} />
        <path className="entry-tracking-line entry-tracking-line--current" d={path('priceValue')} />
        {[highBound, (highBound + lowBound) / 2, lowBound].map((value) => (
          <text key={value} className="entry-tracking-axis" x={left - 7} y={y(value) + 3} textAnchor="end">
            {formatPrice(value)}
          </text>
        ))}
        <text className="entry-tracking-axis" x={left} y="151" textAnchor="start">{formatTimestamp(firstTime)}</text>
        <text className="entry-tracking-axis" x={(left + right) / 2} y="151" textAnchor="middle">{formatTimestamp(midpointTime)}</text>
        <text className="entry-tracking-axis" x={right} y="151" textAnchor="end">{formatTimestamp(lastTime)}</text>
      </svg>
      <div className="entry-tracking-legend" aria-hidden="true">
        <span><i className="current" />1-minute close</span>
        <span><i className="supertrend" />1-minute Supertrend</span>
        <span><i className="minute-range" />1-minute range</span>
        <span>ATR {tracker.supertrendAtrPeriod ?? 10} · ×{tracker.supertrendMultiplier ?? 3.2}</span>
      </div>
      <div className="entry-tracking-metrics">
        <div><small>Current quote</small><strong>{formatPrice(Number(tracker.currentPrice))}</strong></div>
        <div><small>Supertrend value</small><strong>
          {tracker.currentSupertrend ? formatPrice(Number(tracker.currentSupertrend)) : 'Warming up'}
        </strong></div>
        <div><small>1-minute direction</small><strong>{trendLabel}</strong></div>
      </div>
      <div
        className="entry-tracking-elapsed"
        role="timer"
        aria-label={tracker.status === 'tracking' ? 'Entry confirmation time remaining' : 'Entry confirmation result'}
      >
        <span>{tracker.status === 'tracking' ? 'Time remaining' : 'Result'}</span>
        <strong>{tracker.status === 'tracking' ? remainingLabel : trackerStatus}</strong>
      </div>
      <p className="entry-tracking-caption">
        {tracker.status === 'tracking'
          ? `👀 Waiting for ${remainingCandles} more consecutive, valid 1-minute Supertrend candle${remainingCandles === 1 ? '' : 's'} to agree with ${tracker.side}.`
          : tracker.status === 'triggered'
            ? `✅ Ten consecutive 1-minute Supertrend candles confirmed the signal. ${orderStatus ?? 'Entry order submitted'}.`
            : tracker.status === 'expired'
              ? `⏱️ The confirmation window ended with ${remainingCandles} candle${remainingCandles === 1 ? '' : 's'} still needed. No order was placed.`
              : `❌ Rejected: ${rejectionReason}`}
      </p>
    </article>
  )
}

function getOrderBookDistance(price: string, marketPrice: number, pipSize: number) {
  const levelPrice = Number(price)
  if (!Number.isFinite(levelPrice) || !Number.isFinite(marketPrice) || marketPrice <= 0 || !Number.isFinite(pipSize) || pipSize <= 0) {
    return null
  }
  const difference = levelPrice - marketPrice
  const signed = (value: number, digits: number) => `${value > 0 ? '+' : ''}${value.toFixed(digits)}`
  return {
    pips: signed(difference / pipSize, 2),
    percent: `${signed((difference / marketPrice) * 100, 4)}%`,
  }
}

function formatExecutionResultStatus(status: string): { label: string; icon: string; tone: string } {
  const normalized = status.toLowerCase()
  const knownStatuses: Record<string, { label: string; icon: string; tone: string }> = {
    filled: { label: 'Order filled', icon: '✅', tone: 'success' },
    closed: { label: 'Position closed', icon: '✅', tone: 'success' },
    trailing_activated: { label: 'Trailing stop active', icon: '🛡️', tone: 'success' },
    trailing_updated: { label: 'Trailing stop tightened', icon: '🔄', tone: 'success' },
    blocked: { label: 'Entry blocked', icon: '⛔', tone: 'warning' },
    not_filled: { label: 'Order not filled', icon: '⏳', tone: 'warning' },
    entry_pending: { label: 'Limit entry pending', icon: '⏳', tone: 'warning' },
    entry_repriced: { label: 'Limit moved toward market', icon: '🔄', tone: 'warning' },
    entry_cancelled: { label: 'Limit entry cancelled', icon: '⏹️', tone: 'neutral' },
    entry_tracking: { label: 'Tracking entry price', icon: '📈', tone: 'warning' },
    entry_tracking_expired: { label: 'Entry wait ended', icon: '⏱️', tone: 'neutral' },
    entry_tracking_cancelled: { label: 'Entry rejected', icon: '⛔', tone: 'error' },
    close_not_filled: { label: 'Close not filled', icon: '⏳', tone: 'warning' },
    trailing_update_failed: { label: 'Trailing stop update failed', icon: '⚠️', tone: 'error' },
    pre_close_protection: { label: 'Pre-close protection active', icon: '🛡️', tone: 'warning' },
    market_open_cooldown: { label: 'Market-open pause active', icon: '🌅', tone: 'warning' },
    market_closed: { label: 'Market closed (holiday or weekly break)', icon: '🌙', tone: 'neutral' },
    already_processed: { label: 'Already processed', icon: '🔁', tone: 'neutral' },
    no_entry: { label: 'No entry signal', icon: '⏸️', tone: 'neutral' },
  }
  return knownStatuses[normalized] ?? {
    label: status.replace(/_/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase()),
    icon: 'ℹ️',
    tone: 'neutral',
  }
}

function formatTrailingRecoveryStatus(
  position: BrokerTrade,
  cycleMinutes: number | null,
): string | null {
  const recovery = position.trailingRecovery
  if (!recovery) return null
  if (recovery.status === 'monitoring') {
    if (cycleMinutes === null) {
      return 'Automatic trailing profile is unavailable; cycle timing cannot be shown.'
    }
    const remainingSeconds = Math.max(0, cycleMinutes * 60 - recovery.elapsedSeconds)
    const minutes = Math.floor(remainingSeconds / 60)
    const seconds = remainingSeconds % 60
    return `⏱️ Account trailing cycle · ${minutes}:${String(seconds).padStart(2, '0')} to cycle end`
  }
  if (recovery.status === 'extended') return '⏳ Cycle elapsed · waiting for the configured close condition'
  if (recovery.status === 'starting') return '🔄 Connecting to account-wide trailing management…'
  if (recovery.status === 'closed') return `🔒 ${recovery.message}`
  if (recovery.status === 'completed') return '✅ Cycle complete · broker trailing remains active'
  if (recovery.status === 'interrupted') return '⚠️ Request monitor stopped · broker trailing remains active'
  return `⚠️ Trailing management failed: ${recovery.message}`
}

function formatTrailingManagementReason(position: BrokerTrade): string {
  const management = position.trailingManagement
  if (!management) return '🔄 Waiting for the broker trailing monitor to report its decision.'

  const profitPips = Number(management.profitPips)
  const profit = Number.isFinite(profitPips)
    ? `${profitPips > 0 ? '+' : ''}${profitPips.toFixed(1)} pips`
    : 'unavailable'
  const activationOffset = management.activationOffsetPips
    ? `${management.activationOffsetPips} pips`
    : 'the configured profit buffer'
  const gapPips = Number(management.brokerGapPips ?? management.gapPips)
  const gap = Number.isFinite(gapPips) ? `${gapPips.toFixed(1)} pips` : 'the current adaptive gap'
  const stop = management.stopLossPrice ?? position.stopLoss
  const stopText = stop ? ` Stop: ${stop}.` : ''
  const lastObservedStopText = stop ? ` Last-observed stop: ${stop}.` : ''
  const tradeSide = management.tradeSide ?? (position.side === 'BUY' ? 'LONG' : 'SHORT')
  const oppositeSide = tradeSide === 'LONG' ? 'SHORT' : 'LONG'
  const approvedSide = management.approvedSide

  switch (management.reasonCode) {
    case 'virtual_stop_waiting':
      return `Bot stop trigger is waiting at ${management.virtualStopPrice ?? position.virtualStopPrice ?? 'its configured price'}; the emergency broker stop remains in place.${management.emergencyStopPrice ? ` Emergency stop: ${management.emergencyStopPrice}.` : ''}`
    case 'virtual_stop_trailing_pending':
      return `Bot stop trigger was reached at ${management.virtualStopPrice ?? position.virtualStopPrice ?? 'its configured price'}; account-wide broker trailing is not active yet, so the emergency stop remains.${management.emergencyStopPrice ? ` Emergency stop: ${management.emergencyStopPrice}.` : ''}`
    case 'virtual_stop_trailing_active':
      return `Bot stop trigger was reached at ${management.virtualStopPrice ?? position.virtualStopPrice ?? 'its configured price'}; account-wide broker trailing is active with a ${gap} gap.${stopText}`
    case 'ema_close_loss_trailing_active':
      return `EMA Close (${management.emaCloseTimeframe ?? 'configured timeframe'}) is on the loss-trailing side for this ${tradeSide} trade. Broker trailing is active with a ${gap} gap; it will pause if the EMA condition reverses.${stopText}`
    case 'ema_close_loss_trailing_pending':
      return `EMA Close (${management.emaCloseTimeframe ?? 'configured timeframe'}) activated loss-side trailing, but the broker cannot safely tighten the stop yet. Existing protection remains in place.${stopText}`
    case 'ema_close_loss_trailing_paused':
      return `EMA Close is not currently on the loss-trailing side. Loss trailing is paused and the existing broker stop remains frozen; the virtual trigger is still monitored.${stopText}`
    case 'profit_trailing_active':
      return `🛡️ Profit buffer reached (${profit} / ${activationOffset}). Broker trailing is active with a ${gap} gap; still open until price reaches its stop.${stopText}`
    case 'profit_trailing_pending':
      return `⏳ Profit buffer reached (${profit} / ${activationOffset}), but the tighter trailing stop is not active at the broker yet; existing protection is retained.${stopText}`
    case 'profit_waiting_offset':
      return management.peakHistoryAvailable === false
        ? `⏳ Waiting for the configured profit buffer (${activationOffset}); current favorable move: ${profit}. Historical peak data is unavailable, so the near-high rule has not been applied.`
        : `⏳ Waiting for the configured profit buffer (${activationOffset}); current favorable move: ${profit}.`
    case 'loss_trailing_active':
      return `🛡️ A confirmed ${approvedSide ?? oppositeSide} close extremum opposes this ${tradeSide} trade. Broker trailing is active (${gap}); still open until its stop is reached.${stopText}`
    case 'existing_trailing_active':
      return `🛡️ Broker trailing is active (${gap}); this trade remains open until price reaches its stop.${stopText}`
    case 'loss_filter_disabled':
      return `⚠️ Loss-side trailing requires Global Signal to be enabled for this pair. The broker stop remains in place.${stopText}`
    case 'loss_filter_unavailable':
      return `⚠️ Global Signal extrema are unavailable; the broker stop remains in place.${stopText}`
    case 'loss_waiting_approval':
      return `⏳ No confirmed close extremum is available yet; waiting for a confirmed ${oppositeSide} pivot before trailing this losing trade.`
    case 'loss_waiting_reversal':
      return `⏳ The latest confirmed ${approvedSide ?? tradeSide} pivot still matches this trade; waiting for a confirmed ${oppositeSide} pivot before trailing.`
    case 'loss_limit_exceeded':
      return `🚫 An opposite confirmed pivot exists, but the loss is at or beyond the ${management.maximumLossPips ?? '50'}-pip activation limit; trailing was not started.${stopText}`
    case 'loss_reversal_pending':
      return `🔄 An opposite confirmed pivot exists, but the proposed trail cannot tighten protection yet; the existing stop remains in place.${stopText}`
    case 'peak_profit_trailing_active':
      return `🏁 Price is within ${management.distanceToBestPricePips ?? 'the broker minimum'} pips of its best favorable level (${management.bestFavorablePrice ?? 'recorded peak'}). Minimum broker trailing distance (${management.minimumTrailingDistancePips ?? gapPips} pips) is active to lock profit.${stopText}`
    case 'peak_profit_already_protected':
      return `🛡️ Near the best favorable price (${management.bestFavorablePrice ?? 'recorded peak'}); the existing stop already locks profit.${stopText}`
    case 'peak_profit_closed':
      return `🔒 At the end of the configured trailing cycle, price was near its best favorable level, but the minimum broker trailing distance could not lock profit. A market close was sent while OANDA reported positive P/L.`
    case 'peak_profit_waiting_cycle':
      return `⏳ Near a profitable peak, but the minimum broker trailing distance cannot lock profit. The position remains open until the configured trailing cycle ends.`
    case 'global_signal_reversal_trailing_active':
      return `🔄 Global Signal reversal activated account-wide trailing protection (${gap}); the position remains open until its stop is reached.${stopText}`
    case 'global_signal_reversal_trailing_pending':
      return `⏳ Global Signal reversal was detected, but trailing protection is waiting to activate safely; existing protection remains in place.${stopText}`
    case 'global_signal_loss_trailing_pending':
      if (management.globalSignalLossTrailingStatus === 'request_pending_readback') {
        return [
          '⏳ Global Signal loss trailing modification was accepted, but readback has not',
          `confirmed the order (attempt ${management.globalSignalLossTrailingAttemptCount ?? 0}/3).`,
          'Broker protection state is unconfirmed; verify broker orders. Do not assume the',
          'fixed stop remains. Trailing is not confirmed active.',
        ].join(' ')
      }
      if (management.globalSignalLossTrailingStatus === 'retry_wait') {
        if (
          management.globalSignalLossTrailingProtectionState
          !== 'last_observed_retained'
        ) {
          return [
            '⚠️ The broker rejected a retry, but protection state may still be unconfirmed.',
            'Verify broker orders; another bounded retry is delayed.',
          ].join(' ')
        }
        return [
          '⚠️ The broker rejected the update; last-observed protection is retained.',
          `A bounded retry is delayed.${lastObservedStopText}`,
        ].join(' ')
      }
      return [
        '⏳ A confirmed adverse Global Signal is latched for this losing trade.',
        'No safe candidate was sent to the broker; last-observed protection is unchanged',
        `and will be rechecked.${lastObservedStopText}`,
      ].join(' ')
    case 'global_signal_loss_trailing_error':
      if (
        management.globalSignalLossTrailingProtectionState
        !== 'last_observed_retained'
      ) {
        return [
          `⚠️ Global Signal loss trailing was not confirmed after ${management.globalSignalLossTrailingAttemptCount ?? 0}`,
          'bounded attempts. Broker protection state is unconfirmed; verify broker orders',
          'and do not assume the fixed stop remains.',
        ].join(' ')
      }
      return [
        `⚠️ Global Signal loss trailing was not confirmed after ${management.globalSignalLossTrailingAttemptCount ?? 0}`,
        `bounded attempts (${management.globalSignalLossTrailingStatus ?? 'broker update unresolved'}).`,
        'Updates were rejected; last-observed protection is retained.',
        lastObservedStopText,
      ].join(' ')
    case 'global_signal_loss_trailing_active':
      return `🛡️ Broker readback confirmed Global Signal loss trailing for this losing trade. The position remains open until its stop is reached.${stopText}`
    case 'market_unavailable':
      return '🌙 The broker reports that this market is not currently tradeable; stop management is waiting.'
    case 'market_data_unavailable':
      return `⚠️ Trailing protection was not evaluated: ${management.error ?? 'broker quote or instrument details are unavailable'}.`
    case 'monitor_pending':
      return '⏳ The server has not reported a broker trailing decision for this position yet. Confirm the updated API service is running; check its logs if this persists.'
    case 'monitor_paused':
      return `⏸️ The broker trailing monitor is paused: ${management.error ?? 'check the OANDA configuration'}.`
    case 'monitor_error':
      return `⚠️ The broker trailing monitor encountered an error: ${management.error ?? 'see the server log'}.`
    case 'monitor_stopped':
      return `🛑 The broker trailing monitor has stopped: ${management.error ?? 'restart the API service and check its logs'}.`
    case 'management_error':
      return `⚠️ The trailing monitor could not update this trade: ${management.error ?? 'see the server log'}.`
    default:
      return '🔄 Waiting for the broker trailing monitor to report its decision.'
  }
}

function formatTrailingRecoveryOutcome(
  position: BrokerTrade,
  accountCurrency: string | undefined,
): string | null {
  const recovery = position.trailingRecovery
  if (!recovery) return null
  if (recovery.priceChange == null || recovery.priceImproved == null) {
    return `Selected reference: ${recovery.selectionPrice} · waiting for a current broker price`
  }
  const priceChange = Number(recovery.priceChange)
  const pnlChange = Number(recovery.pnlChange ?? 0)
  const signedPriceChange = priceChange > 0 ? `+${recovery.priceChange}` : recovery.priceChange
  const formattedPnlChange = Number.isFinite(pnlChange) ? pnlChange.toFixed(2) : recovery.pnlChange
  const signedPnlChange = pnlChange > 0 ? `+${formattedPnlChange}` : formattedPnlChange
  const comparison = recovery.priceImproved === null
    ? 'unchanged exit price'
    : recovery.priceImproved ? 'better exit price' : 'worse exit price'
  const quoteAt = new Date(recovery.selectionQuoteTime).toLocaleString()
  return `Since ${recovery.selectionPrice} (broker quote ${quoteAt}): ${signedPriceChange} (${comparison}) · P/L ${signedPnlChange}${accountCurrency ? ` ${accountCurrency}` : ''}`
}

function getSignalPresentation(signal: string | undefined): { label: string; icon: string; tone: string } {
  switch (signal?.toLowerCase()) {
    case 'long':
      return { label: 'BUY / Long', icon: '🟢', tone: 'success' }
    case 'short':
      return { label: 'SELL / Short', icon: '🔴', tone: 'error' }
    case 'flat':
      return { label: 'FLAT', icon: '⚪', tone: 'neutral' }
    default:
      return { label: signal ?? 'No signal', icon: '⚪', tone: 'neutral' }
  }
}

export function DashboardPage() {
  useForexSocket()
  const queryClient = useQueryClient()
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [closeTarget, setCloseTarget] = useState<BrokerTrade | null>(null)
  const [isClosing, setIsClosing] = useState(false)
  const [closeError, setCloseError] = useState<string | null>(null)
  const [modifyPositionTarget, setModifyPositionTarget] = useState<BrokerTrade | null>(null)
  const [modifyPendingTarget, setModifyPendingTarget] = useState<BrokerPendingOrder | null>(null)
  const [cancelPendingTarget, setCancelPendingTarget] = useState<BrokerPendingOrder | null>(null)
  const [isCancellingPending, setIsCancellingPending] = useState(false)
  const [cancelPendingError, setCancelPendingError] = useState<string | null>(null)
  const [modifyStopLoss, setModifyStopLoss] = useState('')
  const [modifyTakeProfit, setModifyTakeProfit] = useState('')
  const [modifyPendingPrice, setModifyPendingPrice] = useState('')
  const [modifyPendingUnits, setModifyPendingUnits] = useState('')
  const [isModifying, setIsModifying] = useState(false)
  const [modifyError, setModifyError] = useState<string | null>(null)
  const [positionView, setPositionView] = useState<'open' | 'closed'>('open')
  const [expandedTradeId, setExpandedTradeId] = useState<string | null>(null)
  const [performanceRange, setPerformanceRange] = useState<PerformanceRange>('week')
  const selectedInstruments = useUiStore((state) => state.selectedInstruments)
  const [instrument, setInstrument] = useState(selectedInstruments[0] ?? 'EUR/USD')
  const [side, setSide] = useState<'BUY' | 'SELL'>('BUY')
  const [units, setUnits] = useState(1200)
  const [orderType, setOrderType] = useState<'market' | 'limit'>('market')
  const [limitPrice, setLimitPrice] = useState('')
  const [riskPercent, setRiskPercent] = useState(0.75)
  const [protectionMode, setProtectionMode] = useState<'pips' | 'percent' | 'price'>('pips')
  const [stopLossDistance, setStopLossDistance] = useState(15)
  const [takeProfitDistance, setTakeProfitDistance] = useState(25)
  const [orderStatus, setOrderStatus] = useState<{ status: string; orderId?: string; transactionId?: string; fillPrice?: string | null; environment?: string; reason?: string | null; cancelReason?: string | null } | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [preCloseProtectionSelected, setPreCloseProtectionSelected] = useState<boolean | null>(null)
  const [marketOpenProtectionSelected, setMarketOpenProtectionSelected] = useState<boolean | null>(null)
  const [fastTradeSelected, setFastTradeSelected] = useState<boolean | null>(null)
  const [clockNow, setClockNow] = useState(() => Date.now())
  const [globalEntryHistoryPage, setGlobalEntryHistoryPage] = useState(1)
  const [signalQuoteChecks, setSignalQuoteChecks] = useState<Record<string, {
    signal?: string
    referencePrice?: string
    currentPrice?: string
    quoteTime?: string
    candlesBack?: number
    error?: string
    loading: boolean
  }>>({})

  useEffect(() => {
    const interval = window.setInterval(() => setClockNow(Date.now()), 1000)
    return () => window.clearInterval(interval)
  }, [])

  const accountQuery = useQuery({ queryKey: ['dashboard-live-account'], queryFn: getAccountSummary, refetchInterval: 10000, retry: false })
  const portfolioRiskQuery = useQuery({ queryKey: ['dashboard-portfolio-risk'], queryFn: getPortfolioRiskSummary, refetchInterval: 5000, retry: false })
  const marketStatusQuery = useQuery({ queryKey: ['market-status'], queryFn: getMarketStatus, refetchInterval: 30000, retry: 1 })
  const quoteQuery = useQuery({ queryKey: ['market-quote', instrument], queryFn: () => getMarketQuote(instrument), refetchInterval: 2500, retry: false })
  const modifyPositionQuoteQuery = useQuery({
    queryKey: ['manual-modify-quote', modifyPositionTarget?.symbol],
    queryFn: () => getMarketQuote(modifyPositionTarget!.symbol),
    enabled: Boolean(modifyPositionTarget),
    retry: false,
  })
  const positionsQuery = useQuery({ queryKey: ['broker-positions'], queryFn: getBrokerPositions, refetchInterval: 3000 })
  const pendingOrdersQuery = useQuery({ queryKey: ['broker-pending-orders'], queryFn: getBrokerPendingOrders, refetchInterval: 3000, retry: false })
  const autoExecutionQuery = useQuery({
    queryKey: ['strategy-auto-execution'],
    queryFn: getAutoExecutionStatus,
    refetchInterval: 5000,
    retry: false,
  })
  const portfolioQuery = useQuery({ queryKey: ['dashboard-live-portfolio'], queryFn: getPortfolioSummary, refetchInterval: 10000, retry: false })
  const performanceHistoryQuery = useQuery({
    queryKey: ['dashboard-account-performance-history'],
    queryFn: getAccountPerformanceHistory,
    refetchInterval: 300000,
    retry: false,
  })
  const setupQuery = useQuery({ queryKey: ['setup-status'], queryFn: getSetupStatus })
  const connectionState = useUiStore((state) => state.connectionState)
  const userRole = useUiStore((state) => state.userRole)
  const setOrdersFeed = useUiStore((state) => state.setOrdersFeed)
  const autoExecutionMutation = useMutation({
    mutationFn: (change: { enabled: boolean; preCloseProtectionEnabled: boolean; marketOpenProtectionEnabled: boolean }) => (
      setAutoExecution(change.enabled, false, change.preCloseProtectionEnabled, change.marketOpenProtectionEnabled)
    ),
    onSuccess: async (status) => {
      setPreCloseProtectionSelected(status.preCloseProtectionEnabled)
      setMarketOpenProtectionSelected(status.marketOpenProtectionEnabled)
      await queryClient.invalidateQueries({ queryKey: ['strategy-auto-execution'] })
    },
    onError: () => {
      setPreCloseProtectionSelected(null)
      setMarketOpenProtectionSelected(null)
      void queryClient.invalidateQueries({ queryKey: ['strategy-auto-execution'] })
    },
  })
  const autoExecution = autoExecutionQuery.data
  const activeGlobalEntryTrackers = useMemo(() => {
    const records = [
      ...(autoExecution?.globalSignalEntryTrackingHistory ?? []),
      ...Object.values(autoExecution?.globalSignalEntryTracking ?? {}),
    ]
    const unique = new Map<string, GlobalSignalEntryTracking>()
    for (const tracker of records) {
      unique.set(`${tracker.instrument}:${tracker.signalTime}`, tracker)
    }
    return [...unique.values()]
      .sort((left, right) => {
        const activeDifference = Number(right.status === 'tracking')
          - Number(left.status === 'tracking')
        if (activeDifference !== 0) return activeDifference
        return Date.parse(right.startedAt) - Date.parse(left.startedAt)
      })
  }, [autoExecution?.globalSignalEntryTracking, autoExecution?.globalSignalEntryTrackingHistory])
  const globalEntryHistoryPageCount = Math.max(
    1,
    Math.ceil(activeGlobalEntryTrackers.length / 3),
  )
  const currentGlobalEntryHistoryPage = Math.min(
    globalEntryHistoryPage,
    globalEntryHistoryPageCount,
  )
  const globalEntryHistoryStart = currentGlobalEntryHistoryPage <= 4
    ? 1
    : Math.min(currentGlobalEntryHistoryPage - 1, globalEntryHistoryPageCount - 3)
  const globalEntryHistoryPages = Array.from(
    { length: Math.min(4, globalEntryHistoryPageCount - globalEntryHistoryStart + 1) },
    (_, index) => globalEntryHistoryStart + index,
  )
  const visibleGlobalEntryTrackers = activeGlobalEntryTrackers.slice(
    (currentGlobalEntryHistoryPage - 1) * 3,
    currentGlobalEntryHistoryPage * 3,
  )
  const fastTradeMutation = useMutation({
    mutationFn: setFastTrade,
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['strategy-auto-execution'] }),
        queryClient.invalidateQueries({ queryKey: ['broker-positions'] }),
      ])
      setFastTradeSelected(null)
    },
    onError: () => setFastTradeSelected(null),
  })
  const fastTradeEnabled = fastTradeSelected ?? autoExecution?.fastTradeEnabled ?? false
  const pairStatuses = autoExecution?.pairStatuses ?? []
  const runningPairCount = pairStatuses.filter((pair) => pair.status === 'running').length
  const stoppedPairCount = pairStatuses.length - runningPairCount
  const autoExecutionMutationError = autoExecutionMutation.error instanceof Error
    ? autoExecutionMutation.error.message
    : 'Automatic execution update rejected'

  const toggleAutoExecution = () => {
    const enable = !autoExecution?.enabled
    if (
      enable &&
      autoExecution?.environment === 'live' &&
      !window.confirm(
        'Enable automated execution for the confirmed OANDA Live account? Approved strategy signals can submit real market orders.',
      )
    ) {
      return
    }
    autoExecutionMutation.mutate({
      enabled: enable,
      preCloseProtectionEnabled: autoExecution?.enabled
        ? autoExecution.preCloseProtectionEnabled
        : preCloseProtectionSelected ?? autoExecution?.preCloseProtectionEnabled ?? false,
      marketOpenProtectionEnabled: autoExecution?.enabled
        ? autoExecution.marketOpenProtectionEnabled
        : marketOpenProtectionSelected ?? autoExecution?.marketOpenProtectionEnabled ?? false,
    })
  }

  const changePreCloseProtection = (enabled: boolean) => {
    setPreCloseProtectionSelected(enabled)
    autoExecutionMutation.mutate({
      enabled: autoExecution?.enabled === true,
      preCloseProtectionEnabled: enabled,
      marketOpenProtectionEnabled: marketOpenProtectionSelected ?? autoExecution?.marketOpenProtectionEnabled ?? false,
    })
  }

  const account = accountQuery.data
  const marketStatus = marketStatusQuery.data
  const portfolioSummary = portfolioQuery.data
  const performanceHistory = performanceHistoryQuery.data
  const brokerQuote = quoteQuery.data
  const displayQuote = brokerQuote

  const instrumentOptions = selectedInstruments
  const activeInstrument = instrumentOptions.includes(instrument) ? instrument : instrumentOptions[0] ?? 'EUR/USD'

  useEffect(() => {
    if (instrument !== activeInstrument) {
      setInstrument(activeInstrument)
    }
  }, [activeInstrument, instrument])

  const recommendedUnits = useMemo(() => {
    if (!Number.isFinite(units) || units <= 0) return 0
    return Math.max(100, Math.round(units))
  }, [units])

  const entryPrice = brokerQuote ? Number(side === 'BUY' ? brokerQuote.ask : brokerQuote.bid) : Number.NaN
  const pricePrecision = brokerQuote?.displayPrecision ?? (instrument.endsWith('/JPY') ? 3 : 5)
  const orderBookMarketPrice = brokerQuote
    ? (Number(brokerQuote.bid) + Number(brokerQuote.ask)) / 2
    : Number.NaN
  const activeEntryPrice = orderType === 'limit' ? Number(limitPrice) : entryPrice
  const pipSize = Number(brokerQuote?.pipSize ?? (instrument.endsWith('/JPY') ? 0.01 : 0.0001))
  const modifyPricePrecision = modifyPositionQuoteQuery.data?.displayPrecision ?? pricePrecision
  const modifyProtectionValidation = modifyPositionTarget
    && [modifyStopLoss, modifyTakeProfit].some((value) => (
      value.trim() !== ''
      && (!Number.isFinite(Number(value)) || Number(value) <= 0)
    ))
    ? 'Enter a positive price for the bot trigger and take profit.'
    : null
  const protectionPrice = (distance: number, kind: 'stop' | 'target') => {
    if (protectionMode === 'price') {
      return Number.isFinite(distance) && distance > 0 ? distance.toFixed(pricePrecision) : ''
    }
    if (!Number.isFinite(activeEntryPrice) || activeEntryPrice <= 0 || !Number.isFinite(distance) || distance <= 0) return ''
    const movesWithPosition = (kind === 'target') === (side === 'BUY')
    const offset = protectionMode === 'pips'
      ? distance * pipSize
      : activeEntryPrice * distance / 100
    return (activeEntryPrice + (movesWithPosition ? offset : -offset)).toFixed(pricePrecision)
  }
  const stopLossPrice = protectionPrice(stopLossDistance, 'stop')
  const takeProfitPrice = protectionPrice(takeProfitDistance, 'target')
  const orderUnitsAvailable = Number(brokerQuote?.unitsAvailable?.default?.[side === 'BUY' ? 'long' : 'short'])
  const quoteToAccountRate = Number(brokerQuote?.quoteToAccountRate)
  const accountCurrency = brokerQuote?.accountCurrency ?? brokerQuote?.quoteCurrency ?? '—'
  const conversionAvailable = Number.isFinite(quoteToAccountRate) && quoteToAccountRate > 0
  const tradeValue = Number.isFinite(activeEntryPrice)
    ? units * activeEntryPrice * (conversionAvailable ? quoteToAccountRate : 1)
    : Number.NaN
  const marginRate = Number(brokerQuote?.marginRate)
  const estimatedMargin = conversionAvailable && Number.isFinite(tradeValue) && Number.isFinite(marginRate)
    ? tradeValue * marginRate
    : Number.NaN
  const estimatedTakeProfit = Number.isFinite(activeEntryPrice) && takeProfitPrice && conversionAvailable
    ? Math.abs(Number(takeProfitPrice) - activeEntryPrice) * units * quoteToAccountRate
    : Number.NaN
  const pipValue = Number.isFinite(pipSize) && conversionAvailable
    ? pipSize * units * quoteToAccountRate
    : Number.NaN
  const tradeValueCurrency = conversionAvailable
    ? accountCurrency
    : brokerQuote?.quoteCurrency ?? '—'
  const minimumTradeSize = Number(brokerQuote?.minimumTradeSize ?? '1')
  const validUnits = Number.isInteger(units) && units >= minimumTradeSize
  const validLimitPrice = orderType !== 'limit' || (Number.isFinite(activeEntryPrice) && activeEntryPrice > 0)
  const validProtectionPrices = Boolean(stopLossPrice && takeProfitPrice)
    && (side === 'BUY'
      ? Number(stopLossPrice) < activeEntryPrice && Number(takeProfitPrice) > activeEntryPrice
      : Number(stopLossPrice) > activeEntryPrice && Number(takeProfitPrice) < activeEntryPrice)
  const orderValidationMessage = brokerQuote && !validUnits
    ? `Units must be a whole number of at least ${minimumTradeSize}.`
    : brokerQuote && Number.isFinite(orderUnitsAvailable) && units > orderUnitsAvailable
      ? `Units exceed the broker's live available amount (${orderUnitsAvailable.toLocaleString()}).`
      : brokerQuote && !validLimitPrice
        ? 'Enter a valid limit price.'
        : brokerQuote && !validProtectionPrices
      ? 'Stop loss and take profit must be valid prices on opposite sides of the entry.'
      : null
  const canSubmitOrder = userRole !== 'viewer' && !isSubmitting && brokerQuote?.tradeable === true && Number.isFinite(activeEntryPrice) && activeEntryPrice > 0 && validUnits && validLimitPrice && validProtectionPrices

  const handleOrderSubmit = async () => {
    if (!canSubmitOrder) {
      return
    }

    setIsSubmitting(true)
    try {
      const order = {
        symbol: instrument,
        side,
        volume: units,
        units,
        stopLoss: stopLossPrice,
        takeProfit: takeProfitPrice,
        riskPercent,
        clientOrderId: createManualClientOrderId(),
      }
      const result = orderType === 'limit'
        ? await submitLimitOrder({ ...order, price: limitPrice || activeEntryPrice.toFixed(pricePrecision) })
        : await submitMarketOrder(order)
      const fillPrice = 'fillPrice' in result ? result.fillPrice : null
      const reason = 'reason' in result ? result.reason ?? result.cancelReason ?? null : null
      const nextOrder = {
        id: result.orderId ?? `ui-order-${Date.now()}`,
        symbol: result.symbol,
        side: result.side === 'SELL' ? 'SELL' : 'BUY',
        volume: result.volume ?? String(units),
        status: result.status === 'filled' ? 'Filled' : result.status === 'cancelled' ? 'Cancelled' : ['queued', 'accepted', 'pending'].includes(result.status) ? 'Pending' : 'Rejected',
        createdAt: new Date().toISOString(),
        risk: `${riskPercent}%`,
      } as const
      setOrderStatus({
        status: result.status,
        orderId: result.orderId,
        transactionId: result.transactionId,
        fillPrice,
        environment: result.environment,
        reason,
        cancelReason: reason,
      })
      const feed = useUiStore.getState().ordersFeed ?? []
      setOrdersFeed([nextOrder, ...feed].slice(0, 10))
      await queryClient.invalidateQueries({ queryKey: ['broker-positions'] })
      await queryClient.invalidateQueries({ queryKey: ['broker-pending-orders'] })
      await queryClient.invalidateQueries({ queryKey: ['orders'] })
      setConfirmOpen(false)
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Order submission rejected by backend'
      setOrderStatus({
        status: 'rejected',
        orderId: undefined,
        transactionId: undefined,
        fillPrice: null,
        environment: undefined,
        reason: message,
        cancelReason: message,
      })
      console.error(error)
    } finally {
      setIsSubmitting(false)
    }
  }

  const handlePositionClose = async () => {
    if (!closeTarget || userRole === 'viewer') return
    setIsClosing(true)
    setCloseError(null)
    try {
      await closeManualPosition(closeTarget.id)
      await queryClient.invalidateQueries({ queryKey: ['broker-positions'] })
      setCloseTarget(null)
    } catch (error) {
      setCloseError(error instanceof Error ? error.message : 'Position close rejected by broker')
    } finally {
      setIsClosing(false)
    }
  }

  const handlePendingOrderCancel = async () => {
    if (!cancelPendingTarget || userRole === 'viewer') return
    setIsCancellingPending(true)
    setCancelPendingError(null)
    try {
      await cancelPendingOrder(cancelPendingTarget.id)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['broker-pending-orders'] }),
        queryClient.invalidateQueries({ queryKey: ['orders'] }),
      ])
      setCancelPendingTarget(null)
    } catch (error) {
      setCancelPendingError(error instanceof Error ? error.message : 'Pending order cancellation rejected by broker')
    } finally {
      setIsCancellingPending(false)
    }
  }

  const handleModificationSubmit = async () => {
    if (userRole === 'viewer') return
    if (modifyProtectionValidation) {
      setModifyError(modifyProtectionValidation)
      return
    }
    setIsModifying(true)
    setModifyError(null)
    try {
      if (modifyPositionTarget) {
        await modifyManualPosition(
          modifyPositionTarget.id,
          {
            stopLoss: modifyStopLoss,
            takeProfit: modifyTakeProfit,
          },
        )
        await queryClient.invalidateQueries({ queryKey: ['broker-positions'] })
        setModifyPositionTarget(null)
      } else if (modifyPendingTarget) {
        await modifyPendingOrder(
          modifyPendingTarget.id,
          { price: modifyPendingPrice, units: modifyPendingUnits },
        )
        await queryClient.invalidateQueries({ queryKey: ['broker-pending-orders'] })
        setModifyPendingTarget(null)
      }
    } catch (error) {
      setModifyError(error instanceof Error ? error.message : 'Broker modification rejected')
    } finally {
      setIsModifying(false)
    }
  }

  const parseAmountValue = (value: string | undefined) => {
    if (!value) return 0
    const cleaned = value.replace(/,/g, '').replace(/[$,%\s]/g, '')
    const parsed = Number.parseFloat(cleaned)
    if (!Number.isFinite(parsed)) return 0
    if (/m/i.test(cleaned)) return parsed * 1_000_000
    if (/k/i.test(cleaned)) return parsed * 1_000
    return parsed
  }

  const checkExecutionPrice = async (result: AutoExecutionResult, resultKey: string) => {
    setSignalQuoteChecks((current) => ({
      ...current,
      [resultKey]: { loading: true },
    }))
    try {
      const resultSignal = result.signal?.toLowerCase()
      const hasSignalReference = (
        (resultSignal === 'long' || resultSignal === 'short')
        && Boolean(result.signalPrice ?? result.fillPrice)
      )
      let signal = hasSignalReference ? resultSignal : undefined
      let referencePrice = hasSignalReference ? result.signalPrice ?? result.fillPrice : undefined
      let currentPrice: string
      let quoteTime: string | undefined
      let candlesBack: number | undefined

      if (signal && referencePrice) {
        const quote = await getMarketQuote(result.pair)
        currentPrice = signal === 'short'
          ? Number(quote.ask).toFixed(quote.displayPrecision)
          : Number(quote.bid).toFixed(quote.displayPrecision)
        quoteTime = quote.time
      } else {
        const recentSignal = await findRecentStrategySignal(result.pair)
        if (recentSignal.signal !== 'long' && recentSignal.signal !== 'short') {
          throw new Error(`No LONG or SHORT signal found in the last ${recentSignal.searchedCandles ?? 200} completed candles.`)
        }
        if (!recentSignal.signalPrice || !recentSignal.currentPrice) {
          throw new Error('A recent signal was found, but its reference or current price is unavailable.')
        }
        signal = recentSignal.signal
        referencePrice = recentSignal.signalPrice
        currentPrice = recentSignal.currentPrice
        quoteTime = recentSignal.quoteTime
        candlesBack = recentSignal.candlesBack
      }

      setSignalQuoteChecks((current) => ({
        ...current,
        [resultKey]: {
          signal,
          referencePrice,
          currentPrice,
          quoteTime,
          candlesBack,
          loading: false,
        },
      }))
    } catch (error) {
      setSignalQuoteChecks((current) => ({
        ...current,
        [resultKey]: {
          ...current[resultKey],
          loading: false,
          error: error instanceof Error ? error.message : 'Live broker quote unavailable',
        },
      }))
    }
  }

  const totalExposureValue = (portfolioSummary?.exposureByPair ?? []).reduce((sum, item) => sum + parseAmountValue(item.value), 0)
  const marginBreakdown = (portfolioSummary?.exposureByPair ?? []).map((item, index) => {
    const colors = ['#22d3ee', '#a78bfa', '#34d399', '#fbbf24', '#fb7185', '#60a5fa']
    const portion = totalExposureValue > 0 ? (parseAmountValue(item.value) / totalExposureValue) * 100 : 0
    return {
      pair: item.pair,
      value: item.value,
      share: Math.round(portion),
      portion,
      color: colors[index % colors.length],
      unrealizedPL: item.unrealizedPL,
      units: item.units,
    }
  })

  const totalExposure = portfolioSummary
    ? `${totalExposureValue.toLocaleString(undefined, { maximumFractionDigits: 2 })} ${portfolioSummary.accountCurrency}`
    : '—'
  const equityValue = parseAmountValue(account?.equity)
  const balanceValue = parseAmountValue(account?.balance)
  const netPnlValue = parseAmountValue(account?.netPnl)
  const marginUsedValue = parseAmountValue(account?.marginUsed)
  const freeMarginValue = parseAmountValue(account?.marginAvailable)
  const accountValueMaximum = Math.max(equityValue, balanceValue, 0)
  const equityBarWidth = accountValueMaximum > 0 ? (equityValue / accountValueMaximum) * 100 : 0
  const balanceBarWidth = accountValueMaximum > 0 ? (balanceValue / accountValueMaximum) * 100 : 0
  const netPnlPercent = balanceValue > 0 ? (netPnlValue / balanceValue) * 100 : 0
  const netPnlBarWidth = accountValueMaximum > 0
    ? Math.min(50, (Math.abs(netPnlValue) / accountValueMaximum / 0.05) * 50)
    : 0
  const marginCapacity = marginUsedValue + freeMarginValue
  const marginCapacityUsedPercent = account && marginCapacity > 0
    ? Math.min(100, Math.max(0, (marginUsedValue / marginCapacity) * 100))
    : 0
  const marginLevelValue = parseAmountValue(portfolioSummary?.marginLevel ?? undefined)
  const marginLevelBarWidth = Math.min(100, (marginLevelValue / 2000) * 100)
  const marginCapacityStyle = {
    background: `conic-gradient(#38bdf8 0% ${marginCapacityUsedPercent}%, rgba(148, 163, 184, 0.16) ${marginCapacityUsedPercent}% 100%)`,
  }
  const openPositionCount = positionsQuery.data?.open.length ?? 0
  const pendingOrderCount = pendingOrdersQuery.data?.length ?? 0
  const totalOrderActivity = openPositionCount + pendingOrderCount
  const openPositionShare = totalOrderActivity > 0 ? (openPositionCount / totalOrderActivity) * 100 : 0
  const pendingOrderShare = totalOrderActivity > 0 ? (pendingOrderCount / totalOrderActivity) * 100 : 0
  const openFloatingPnl = (positionsQuery.data?.open ?? [])
    .reduce((sum, position) => sum + parseAmountValue(position.pnl), 0)
  const openFloatingPnlBarWidth = accountValueMaximum > 0
    ? Math.min(50, (Math.abs(openFloatingPnl) / accountValueMaximum / 0.05) * 50)
    : 0
  const activityDataReady = Boolean(positionsQuery.data && pendingOrdersQuery.data)
  const usedPercent = account?.marginUsedPercent
    ? Number.parseFloat(account.marginUsedPercent.replace('%', '')) || 0
    : null
  const donutStyle = {
    background: totalExposureValue > 0
      ? `conic-gradient(${marginBreakdown.map((item, index) => {
          const start = marginBreakdown.slice(0, index).reduce((sum, current) => sum + current.portion, 0)
          return `${item.color} ${start}% ${start + item.portion}%`
        }).join(', ')})`
      : 'conic-gradient(#334155 0 100%)',
  }
  const profitPeriodLength = performanceRange === 'week'
    ? 7
    : performanceRange === 'month'
      ? 30
      : performanceHistory?.daily.length ?? 0
  const visibleProfitData = performanceRange === 'day'
    ? performanceHistory?.hourly ?? []
    : performanceHistory?.daily.slice(-profitPeriodLength) ?? []
  const profitTotals = visibleProfitData.reduce(
    (totals, point) => ({
      realizedPnl: totals.realizedPnl + Number(point.realizedPnl),
      finance: totals.finance + Number(point.finance),
      netProfit: totals.netProfit + Number(point.netProfit),
    }),
    { realizedPnl: 0, finance: 0, netProfit: 0 },
  )
  const profitChartPoints: MiniChartPoint[] = visibleProfitData.map((point) => {
    const hourly = 'time' in point
    const label = formatPerformanceDate(hourly ? point.time : point.date, hourly)
    return {
      label,
      value: Number(point.netProfit),
      title: `${label} · Net P/L ${formatPerformanceMoney(Number(point.netProfit), performanceHistory?.accountCurrency ?? '—')} (realized ${formatPerformanceMoney(Number(point.realizedPnl), performanceHistory?.accountCurrency ?? '—')}, finance ${formatPerformanceMoney(Number(point.finance), performanceHistory?.accountCurrency ?? '—')})`,
    }
  })
  const financeChartPoints: MiniChartPoint[] = performanceHistory
    ? [
        {
          label: 'Start',
          value: 0,
          title: `Starting finance balance on ${performanceHistory.startDate}: ${formatPerformanceMoney(0, performanceHistory.accountCurrency)}`,
        },
        ...performanceHistory.daily.map((point) => {
          const label = formatPerformanceDate(point.date)
          return {
            label,
            value: Number(point.cumulativeFinance ?? '0'),
            title: `${label} · Cumulative finance ${formatPerformanceMoney(Number(point.cumulativeFinance ?? '0'), performanceHistory.accountCurrency)}`,
          }
        }),
      ]
    : []
  const financeBalance = Number(performanceHistory?.daily.at(-1)?.cumulativeFinance ?? '0')
  const performanceCurrency = performanceHistory?.accountCurrency ?? account?.accountCurrency ?? '—'

  const visiblePositions = positionsQuery.data?.[positionView] ?? []
  const isLiveFeedConnected = connectionState === 'online' && Boolean(accountQuery.data || positionsQuery.data)
  const marketCountdown = formatMarketCountdown(marketStatus?.nextTransitionAt, clockNow)
  const londonTransition = formatLondonTransition(marketStatus?.nextTransitionAt)
  const marketTransitionMs = marketStatus?.nextTransitionAt ? Date.parse(marketStatus.nextTransitionAt) - clockNow : null
  const isClosingSoon = marketStatus?.state === 'open'
    && marketStatus.nextTransition === 'close'
    && marketTransitionMs !== null
    && marketTransitionMs >= 0
    && marketTransitionMs <= 60 * 60 * 1000
  const showPortfolioCockpit = setupQuery.data?.showPortfolioCockpit === true
  const marketOpenCooldown = autoExecution?.marketOpenCooldown
  const marketOpenCountdown = marketOpenCooldown?.active && marketOpenCooldown.cooldownUntil
    ? formatMarketCountdown(marketOpenCooldown.cooldownUntil, clockNow)
    : null
  const strategyStatus = autoExecutionQuery.isError
    ? { label: 'Status unavailable', tone: 'error' }
    : autoExecutionQuery.isLoading && !autoExecution
      ? { label: 'Checking status…', tone: 'pending' }
      : autoExecution?.enabled
        ? autoExecution.workerRunning
          ? { label: `Worker active · ${autoExecution.environment.toUpperCase()}`, tone: 'success' }
          : { label: `Worker stopped · ${autoExecution.environment.toUpperCase()}`, tone: 'error' }
        : { label: 'Automation off', tone: 'neutral' }

  return (
    <>
      <header className="topbar">
        <div>
          <p className="eyebrow">Dashboard</p>
          <h2>Trading overview</h2>
        </div>

        <div className="topbar-actions">
          <div className={`status-pill ${connectionState === 'offline' ? 'offline' : isLiveFeedConnected ? 'online' : 'neutral'}`}>
            {connectionState === 'offline' ? 'Feed offline' : isLiveFeedConnected ? 'Broker feed live' : 'Connecting to broker'}
          </div>
          <div
            className={`status-pill market-status-pill ${
              marketStatus?.state === 'open'
                ? isClosingSoon ? 'market-closing' : 'market-open'
                : marketStatus?.state === 'closed_weekly'
                  ? 'market-closed'
                  : marketStatus?.state === 'broker_closed'
                    ? 'market-holiday'
                    : 'neutral'
            }`}
            title={marketStatusQuery.isError
              ? marketStatusQuery.error instanceof Error ? marketStatusQuery.error.message : 'Market status unavailable'
              : `${marketStatus?.schedule ?? 'FX market session'} · London time · ${marketStatus?.source ?? ''}`}
            aria-live="polite"
          >
            {marketStatusQuery.isError
              ? 'Market status unavailable'
              : marketStatus?.state === 'open'
                ? isClosingSoon
                  ? `FX closing soon · ${marketCountdown ?? 'under 1m'} · London ${londonTransition ?? '—'}`
                  : `FX market open · closes in ${marketCountdown ?? '—'} · London ${londonTransition ?? '—'}`
                : marketStatus?.state === 'closed_weekly'
                  ? `${marketStatus.closureReason === 'holiday' ? `FX holiday closure${marketStatus.holidayName ? ` · ${marketStatus.holidayName}` : ''}` : 'FX market closed'} · opens in ${marketCountdown ?? '—'} · London ${londonTransition ?? '—'}`
                  : marketStatus?.state === 'broker_closed'
                    ? 'Broker closed · holiday or halt possible'
                    : marketStatus?.scheduledOpen
                      ? `Broker status unknown · scheduled close in ${marketCountdown ?? '—'} · London ${londonTransition ?? '—'}`
                      : `FX market closed · opens in ${marketCountdown ?? '—'} · London ${londonTransition ?? '—'}`}
          </div>
        </div>
      </header>

      {portfolioRiskQuery.data && <div className={`dashboard-risk-stop-banner ${portfolioRiskQuery.data.stopped || portfolioRiskQuery.data.killSwitch ? 'stopped' : 'armed'}`} role="status">
        <span><Icon name="shield" />{portfolioRiskQuery.data.stopped || portfolioRiskQuery.data.killSwitch ? 'PORTFOLIO TRADING STOPPED' : 'PORTFOLIO RISK ARMED'}</span>
        <strong>{portfolioRiskQuery.data.stopReason ?? `${portfolioRiskQuery.data.openTrades ?? 0}/${portfolioRiskQuery.data.maxOpenTrades ?? '—'} open trades · drawdown ${portfolioRiskQuery.data.drawdownPercent?.toFixed(2) ?? '—'}%`}</strong>
      </div>}

      <section className="dashboard-kpi-strip" aria-label="Account key figures">
        <article className="dashboard-kpi">
          <span className="dashboard-kpi-icon"><Icon name="wallet" /></span>
          <div><span>Equity / NAV</span><strong>{account?.equity ?? '—'}</strong><small>{account?.accountCurrency ?? '—'}</small></div>
        </article>
        <article className="dashboard-kpi">
          <span className="dashboard-kpi-icon"><Icon name="layers" /></span>
          <div><span>Balance</span><strong>{account?.balance ?? '—'}</strong><small>{account?.accountCurrency ?? '—'}</small></div>
        </article>
        <article className="dashboard-kpi">
          <span className="dashboard-kpi-icon"><Icon name="pulse" /></span>
          <div>
            <span>Net P/L</span>
            <strong className={!account ? 'muted-cell' : netPnlValue < 0 ? 'negative' : 'positive'}>{account?.netPnl ?? '—'}</strong>
            <small>{account ? `${netPnlValue < 0 ? '▼' : '▲'} ${netPnlPercent >= 0 ? '+' : ''}${netPnlPercent.toFixed(2)}% vs balance` : 'Unavailable'}</small>
          </div>
        </article>
        <article className="dashboard-kpi">
          <span className="dashboard-kpi-icon"><Icon name="monitor" /></span>
          <div><span>Open trades</span><strong>{positionsQuery.data?.open.length ?? '—'}</strong><small>{pendingOrdersQuery.data ? `${pendingOrdersQuery.data.length} pending orders` : 'Pending —'}</small></div>
        </article>
        <article className="dashboard-kpi">
          <span className="dashboard-kpi-icon"><Icon name="shield" /></span>
          <div>
            <span>Margin used</span>
            <strong>{usedPercent === null ? '—' : `${usedPercent}%`}</strong>
            <span className="dashboard-kpi-meter" aria-hidden="true"><span style={{ width: `${Math.min(100, usedPercent ?? 0)}%` }} /></span>
          </div>
        </article>
      </section>

      <section className={`dashboard-parent-grid ${showPortfolioCockpit ? '' : 'dashboard-parent-grid--portfolio-hidden'}`}>
        <div className="panel dashboard-parent dashboard-parent--market">
          <div className="dashboard-parent-heading">
            <div><p className="eyebrow">Market & execution</p><h3><Icon name="desk" />Trading desk</h3></div>
            <span className="dashboard-parent-count">{positionsQuery.data?.open.length ?? '—'} open trades</span>
          </div>
          <section className="content-grid">
            <div className="panel chart-panel portfolio-allocation-panel">
              <div className="panel-header compact">
                <div>
                  <p className="eyebrow">Exposure mix</p>
                  <h3><Icon name="allocation" />Portfolio allocation</h3>
                </div>
                <span className="pill neutral">{usedPercent === null ? 'Live account data' : `${usedPercent}% margin used`}</span>
              </div>

              {portfolioQuery.isError && <p className="inline-error">Live portfolio allocation is unavailable. No sample exposure is shown.</p>}
              {accountQuery.isError && <p className="inline-error">Live account metrics are unavailable. No sample account values are shown.</p>}
              {portfolioQuery.isLoading && <p className="chart-empty-state">Loading live portfolio allocation…</p>}
              {!portfolioQuery.isError && !portfolioQuery.isLoading && (
                <>
                  <div className="portfolio-allocation-layout">
                    <div className="margin-donut-shell">
                      <div className="margin-donut" style={donutStyle} role="img" aria-label="Live margin allocation by currency pair">
                        <div className="margin-donut-center">
                          <span>Margin allocated</span>
                          <strong>{totalExposure}</strong>
                          <small>{portfolioSummary?.accountCurrency ?? ''} · Live OANDA</small>
                        </div>
                      </div>
                    </div>

                    <div className="portfolio-exposure-list">
                      <div className="portfolio-list-heading">
                        <strong>Allocation by pair</strong>
                        <span>Share of used margin</span>
                      </div>
                      {marginBreakdown.map((item) => (
                        <div className="portfolio-allocation-row" key={item.pair}>
                          <div className="portfolio-allocation-row-heading">
                            <span className="portfolio-pair-label">
                              <span className="margin-swatch" style={{ background: item.color }} />
                              <strong>{item.pair}</strong>
                            </span>
                            <strong>{item.share}%</strong>
                          </div>
                          <div className="portfolio-share-track" aria-hidden="true">
                            <span style={{ width: `${item.portion}%`, background: item.color }} />
                          </div>
                          <div className="portfolio-allocation-row-details">
                            <span>{item.value} {portfolioSummary?.accountCurrency}</span>
                            <span>{Number(item.units).toLocaleString()} units</span>
                            <span className={parseAmountValue(item.unrealizedPL) < 0 ? 'negative' : 'positive'}>
                              P/L {item.unrealizedPL} {portfolioSummary?.accountCurrency}
                            </span>
                          </div>
                        </div>
                      ))}
                      {marginBreakdown.length === 0 && (
                        <p className="empty-cell">No open positions with live margin allocation.</p>
                      )}
                    </div>
                  </div>

                  <div className="account-visualization-grid" aria-label="Live account charts">
                    <section className="account-visual-card portfolio-profit-chart" aria-label="Realized profit including finance">
                      <div className="account-visual-heading">
                        <div><span>REALIZED PERFORMANCE</span><strong>Profit + finance</strong></div>
                        <span className="account-currency-tag">{performanceCurrency}</span>
                      </div>
                      <div className="performance-range-tabs" role="group" aria-label="Profit chart period">
                        {PERFORMANCE_RANGES.map((range) => (
                          <button
                            key={range.id}
                            type="button"
                            aria-pressed={performanceRange === range.id}
                            onClick={() => setPerformanceRange(range.id)}
                          >
                            {range.label}
                          </button>
                        ))}
                      </div>
                      {performanceHistoryQuery.isError && (
                        <p className="inline-error">
                          {performanceHistoryQuery.error instanceof Error
                            ? performanceHistoryQuery.error.message
                            : 'Live account performance history unavailable.'}
                        </p>
                      )}
                      {performanceHistoryQuery.isLoading && <p className="chart-empty-state">Loading live performance…</p>}
                      {!performanceHistoryQuery.isError && !performanceHistoryQuery.isLoading && performanceHistory && (
                        <>
                          <div className="performance-chart-summary">
                            <span>Net P/L for selected period</span>
                            <strong className={profitTotals.netProfit < 0 ? 'negative' : 'positive'}>
                              {formatPerformanceMoney(profitTotals.netProfit, performanceCurrency)}
                            </strong>
                          </div>
                          <MiniLineChart
                            points={profitChartPoints}
                            label={`Net realized profit including financing for ${performanceRange} period`}
                          />
                          <div className="performance-chart-legend">
                            <span>Realized P/L <strong>{formatPerformanceMoney(profitTotals.realizedPnl, performanceCurrency)}</strong></span>
                            <span>Finance <strong>{formatPerformanceMoney(profitTotals.finance, performanceCurrency)}</strong></span>
                          </div>
                          <p className="performance-chart-note">Net P/L includes OANDA realized profit and daily financing.</p>
                          <PerformanceDataTable
                            rows={visibleProfitData.map((point) => {
                              const hourly = 'time' in point
                              return {
                                ...point,
                                label: formatPerformanceDate(hourly ? point.time : point.date, hourly),
                              }
                            })}
                          />
                        </>
                      )}
                    </section>

                    <section className="account-visual-card finance-balance-chart" aria-label="Cumulative financing balance over six months">
                      <div className="account-visual-heading">
                        <div><span>FINANCE BALANCE · 6 MONTHS</span><strong>Cumulative finance</strong></div>
                        <span className="account-currency-tag">{performanceCurrency}</span>
                      </div>
                      {performanceHistoryQuery.isError && (
                        <p className="inline-error">
                          {performanceHistoryQuery.error instanceof Error
                            ? performanceHistoryQuery.error.message
                            : 'Live finance history unavailable.'}
                        </p>
                      )}
                      {performanceHistoryQuery.isLoading && <p className="chart-empty-state">Loading live finance history…</p>}
                      {!performanceHistoryQuery.isError && !performanceHistoryQuery.isLoading && performanceHistory && (
                        <>
                          <div className="performance-chart-summary">
                            <span>Net finance since {formatPerformanceDate(performanceHistory.startDate)}</span>
                            <strong className={financeBalance < 0 ? 'negative' : 'positive'}>
                              {formatPerformanceMoney(financeBalance, performanceCurrency)}
                            </strong>
                          </div>
                          <MiniLineChart
                            points={financeChartPoints}
                            label={`Cumulative positive and negative OANDA financing from ${performanceHistory.startDate} through today`}
                          />
                          <p className="performance-chart-note">Daily OANDA financing, accumulated from zero; credits and charges are both included.</p>
                          <PerformanceDataTable
                            financeBalance
                            rows={[
                              {
                                date: performanceHistory.startDate,
                                realizedPnl: '0',
                                finance: '0',
                                netProfit: '0',
                                cumulativeFinance: '0',
                                label: `Start · ${formatPerformanceDate(performanceHistory.startDate)}`,
                              },
                              ...performanceHistory.daily.map((point) => ({
                                ...point,
                                label: formatPerformanceDate(point.date),
                              })),
                            ]}
                          />
                        </>
                      )}
                    </section>

                    <section className="account-visual-card account-value-chart" aria-label="Equity and balance comparison">
                      <div className="account-visual-heading">
                        <div><span>ACCOUNT VALUE</span><strong>Equity & balance</strong></div>
                        <span className="account-currency-tag">{account?.accountCurrency ?? portfolioSummary?.accountCurrency ?? '—'}</span>
                      </div>
                      <div className="account-value-rows">
                        <div className="account-value-row">
                          <div className="account-value-label"><span className="account-chart-dot equity-dot" />Equity / NAV<strong>{account?.equity ?? '—'}</strong></div>
                          <div className="account-value-track"><span className="equity-fill" style={{ width: `${equityBarWidth}%` }} /></div>
                        </div>
                        <div className="account-value-row">
                          <div className="account-value-label"><span className="account-chart-dot balance-dot" />Balance<strong>{account?.balance ?? '—'}</strong></div>
                          <div className="account-value-track"><span className="balance-fill" style={{ width: `${balanceBarWidth}%` }} /></div>
                        </div>
                      </div>
                      <div className="account-net-pnl">
                        <div className="account-net-pnl-heading">
                          <span>Net P/L</span>
                          <strong className={!account ? 'muted-cell' : netPnlValue < 0 ? 'negative' : 'positive'}>{account?.netPnl ?? '—'}</strong>
                        </div>
                        <div className="account-pnl-track" aria-hidden="true">
                          <span className={netPnlValue < 0 ? 'account-pnl-fill negative' : 'account-pnl-fill positive'} style={{ width: `${netPnlBarWidth}%` }} />
                        </div>
                        <small>{account ? `${netPnlPercent >= 0 ? '+' : ''}${netPnlPercent.toFixed(2)}% vs balance · centered zero line` : 'Live account comparison unavailable'}</small>
                        <div className="account-net-pnl-heading">
                          <span>Realized P/L</span>
                          <strong className={!account || account.realizedPnl == null ? 'muted-cell' : parseAmountValue(account.realizedPnl) < 0 ? 'negative' : 'positive'}>
                            {account?.realizedPnl ?? '—'}
                          </strong>
                        </div>
                      </div>
                    </section>

                    <section className="account-visual-card margin-capacity-chart" aria-label="Used and free margin">
                      <div className="account-visual-heading">
                        <div><span>MARGIN CAPACITY</span><strong>Used vs free</strong></div>
                      </div>
                      <div className="margin-capacity-content">
                        <div className="margin-capacity-donut" style={marginCapacityStyle} role="img" aria-label={account ? `${marginCapacityUsedPercent.toFixed(1)} percent of margin capacity used` : 'Margin capacity unavailable'}>
                          <div><strong>{account ? `${marginCapacityUsedPercent.toFixed(1)}%` : '—'}</strong><span>used</span></div>
                        </div>
                        <div className="margin-capacity-legend">
                          <div><span><i className="account-chart-dot equity-dot" />Margin used</span><strong>{account?.marginUsed ?? '—'}</strong></div>
                          <div><span><i className="account-chart-dot free-margin-dot" />Free margin</span><strong>{account?.marginAvailable ?? '—'}</strong></div>
                          <small>Live OANDA account values</small>
                        </div>
                      </div>
                      <div className="margin-level-chart">
                        <div><span>Margin level</span><strong>{portfolioSummary?.marginLevel ?? '—'}</strong></div>
                        <div className="margin-level-track"><span style={{ width: `${marginLevelBarWidth}%` }} /></div>
                        <small>0–2,000% visual scale</small>
                      </div>
                    </section>

                    <section className="account-visual-card account-activity-chart" aria-label="Open positions and pending orders">
                      <div className="account-visual-heading">
                        <div><span>TRADING ACTIVITY</span><strong>Positions & orders</strong></div>
                        <span className="activity-total">{activityDataReady ? `${totalOrderActivity} total` : '— total'}</span>
                      </div>
                      <div className="activity-bars">
                        <div className="activity-bar-row">
                          <span className="activity-icon position-icon" aria-hidden="true">↗</span>
                          <div className="activity-bar-copy"><span>Open positions</span><div className="activity-track"><i className="position-fill" style={{ width: `${openPositionShare}%` }} /></div></div>
                          <strong>{positionsQuery.data ? openPositionCount : '—'}</strong>
                        </div>
                        <div className="activity-bar-row">
                          <span className="activity-icon pending-icon" aria-hidden="true">◷</span>
                          <div className="activity-bar-copy"><span>Pending orders</span><div className="activity-track"><i className="pending-fill" style={{ width: `${pendingOrderShare}%` }} /></div></div>
                          <strong>{pendingOrdersQuery.data ? pendingOrderCount : '—'}</strong>
                        </div>
                      </div>
                      <div className="floating-pnl-row">
                        <span>Floating P/L</span>
                        <div className="floating-pnl-value">
                          <strong className={openFloatingPnl < 0 ? 'negative' : 'positive'}>
                            {positionsQuery.data
                              ? `${openFloatingPnl > 0 ? '+' : ''}${openFloatingPnl.toLocaleString(undefined, { maximumFractionDigits: 2 })} ${positionsQuery.data.accountCurrency ?? account?.accountCurrency ?? ''}`
                              : '—'}
                          </strong>
                          <div className="account-pnl-track" aria-hidden="true">
                            <span className={openFloatingPnl < 0 ? 'account-pnl-fill negative' : 'account-pnl-fill positive'} style={{ width: `${openFloatingPnlBarWidth}%` }} />
                          </div>
                        </div>
                      </div>
                    </section>
                  </div>
                  <p className="portfolio-data-note">Allocation uses OANDA-reported margin per open pair. Historical daily risk and drawdown are not estimated.</p>
                </>
              )}
            </div>
        <div className="main-column">
          <div className="panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">Broker positions</p>
                <h3><Icon name="monitor" />Trade monitor</h3>
              </div>
              <span className="positions-sync-status" aria-live="polite">
                {positionsQuery.dataUpdatedAt
                  ? `Live · Updated ${new Date(positionsQuery.dataUpdatedAt).toLocaleTimeString()}`
                  : 'Connecting to broker…'}
              </span>
              <div className="segmented" role="tablist" aria-label="Trade status">
                <button type="button" role="tab" aria-selected={positionView === 'open'} className={positionView === 'open' ? 'segment active' : 'segment'} onClick={() => setPositionView('open')}>Open</button>
                <button type="button" role="tab" aria-selected={positionView === 'closed'} className={positionView === 'closed' ? 'segment active' : 'segment'} onClick={() => setPositionView('closed')}>Closed</button>
              </div>
            </div>

            {positionsQuery.isError && <p className="inline-error">Broker trade data unavailable. Check the Practice account connection.</p>}
            <div className="position-table-scroll broker-position-scroll">
              <table className="positions-table broker-positions-table">
                <thead>
                  <tr>
                    <th>Source</th><th>Symbol</th><th>Side</th><th>Units</th><th>Entry</th>
                    <th>{positionView === 'open' ? 'Current' : 'Exit'}</th><th>Protection</th><th>TP</th><th>P/L {positionsQuery.data?.accountCurrency ? `(${positionsQuery.data.accountCurrency})` : ''}</th><th>Financing {positionsQuery.data?.accountCurrency ? `(${positionsQuery.data.accountCurrency})` : ''}</th><th>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {visiblePositions.map((position) => (
                    <Fragment key={position.id}>
                    <tr className={[
                      position.manual ? 'manual-position-row' : '',
                      Number(position.pnl) > 0 ? 'row-profit' : Number(position.pnl) < 0 ? 'row-loss' : '',
                    ].filter(Boolean).join(' ') || undefined}>
                      <td data-label="Source">
                        <span className={position.manual ? 'manual-trade-tag' : 'strategy-trade-tag'}>{position.manual ? 'Manual' : position.source === 'auto' ? 'Auto strategy' : 'Strategy'}</span>
                        {positionView === 'open' && position.fastTradeActive && (
                          <span className="fast-trade-badge" title="Fast Trade is closing this trade at a profit or near breakeven">
                            <span className="fast-trade-blink" aria-hidden="true">⚡</span>Fast Trade
                          </span>
                        )}
                        {positionView === 'open' && position.stopLossType === 'trailing' && (
                          <span className="fast-trade-badge trailing-profit-badge" title="OANDA reports an active trailing stop for this trade">
                            <span className="fast-trade-blink" aria-hidden="true">⚡</span>Trailing Active
                          </span>
                        )}
                        {positionView === 'open' && fastTradeEnabled && !position.fastTradeActive && position.fastTradeDueAt && (
                          <span className="fast-trade-badge is-waiting">
                            ⚡ in {formatFastTradeCountdown(Date.parse(position.fastTradeDueAt) - clockNow)}
                          </span>
                        )}
                      </td>
                      <td data-label="Symbol">{position.symbol}</td>
                      <td data-label="Side">
                        <span className={`position-side-badge ${position.side === 'BUY' ? 'long' : 'short'}`}>
                          {position.side === 'BUY' ? '▲ LONG' : '▼ SHORT'}
                        </span>
                      </td>
                      <td data-label="Units">{Number(position.units).toLocaleString()}</td>
                      <td data-label="Entry">{position.entryPrice || '—'}</td>
                      <td data-label={positionView === 'open' ? 'Current' : 'Exit'}>{positionView === 'open' ? position.currentPrice ?? '—' : position.exitPrice ?? '—'}</td>
                      <td data-label="Protection">
                        <div className="position-protection">
                          <span className={`position-stop-badge ${position.stopLossType === 'trailing' ? 'trailing' : position.stopLossType === 'none' || (!position.stopLossType && !position.stopLoss) ? 'unprotected' : 'fixed'}`}>
                            {position.stopLossType === 'trailing'
                              ? 'Broker trailing · Active'
                              : position.stopLossType === 'none' || (!position.stopLossType && !position.stopLoss)
                                ? 'No stop'
                                : position.stopLossExtended
                                  ? 'Fixed SL · Updated (+15 pips)'
                                  : position.emergencyStopPrice
                                    ? 'Emergency broker stop'
                                    : 'Broker fixed stop'}
                          </span>
                          <strong>{position.stopLoss ?? '—'}</strong>
                          {position.virtualStopPrice && (
                            <small className={`trailing-management-note ${position.virtualStopActivated ? 'positive' : ''}`}>
                              {position.virtualStopActivated
                                ? position.stopLossType === 'trailing'
                                  ? `Virtual loss trigger reached at ${position.virtualStopPrice} · broker trailing active`
                                  : `Virtual loss trigger reached at ${position.virtualStopPrice} · broker trailing activation pending`
                                : `Virtual loss trigger waiting at ${position.virtualStopPrice}`}
                              {position.trailingManagement?.emaCloseTimeframe
                                ? ` · EMA Close ${position.trailingManagement.emaCloseConditionActive ? 'active' : 'paused'} (${position.trailingManagement.emaCloseTimeframe})`
                                : ''}
                              {position.emergencyStopPrice
                                ? ` · emergency stop ${position.emergencyStopPrice}`
                                : ''}
                            </small>
                          )}
                          {position.stopLossType === 'trailing' && position.trailingStopDistance && (
                            <small>Gap {position.trailingStopDistance}</small>
                          )}
                          {position.trailingProfile?.mode === 'automatic' && (
                            <small className="trailing-management-note">
                              {position.trailingProfile.status === 'ready'
                                && position.trailingProfile.cycleMinutes !== null
                                && position.trailingProfile.activationOffsetPips !== null
                                && position.trailingProfile.initialGapPips !== null
                                ? `Automatic · ${formatCycleDuration(position.trailingProfile.cycleMinutes ?? 0)} cycle · ${position.trailingProfile.activationOffsetPips} pip offset · ${position.trailingProfile.initialGapPips} pip initial gap`
                                : position.trailingProfile.status === 'pending'
                                  ? 'Automatic profile is being calculated'
                                  : 'Automatic profile unavailable'}
                            </small>
                          )}
                          {positionView === 'open' && (
                            <small className="trailing-management-note">
                              {formatTrailingManagementReason(position)}
                            </small>
                          )}
                          {position.trailingRecovery && (
                            <small className={position.trailingRecovery.status === 'failed' || position.trailingRecovery.status === 'interrupted' ? 'negative' : 'trailing-recovery-status'}>
                              {formatTrailingRecoveryStatus(
                                position,
                                trailingCycleForPosition(
                                  position,
                                  portfolioRiskQuery.data?.config.trailingTimeCycleMinutes ?? 1440,
                                ),
                              )}
                            </small>
                          )}
                          {position.trailingRecovery && (
                            <small className={position.trailingRecovery.priceImproved === false ? 'negative' : position.trailingRecovery.priceImproved === true ? 'positive' : 'trailing-recovery-status'}>
                              {formatTrailingRecoveryOutcome(position, positionsQuery.data?.accountCurrency)}
                            </small>
                          )}
                        </div>
                      </td>
                      <td data-label="TP">{position.takeProfit ?? '—'}</td>
                      <td data-label="P/L" className={Number(position.pnl) < 0 ? 'negative' : Number(position.pnl) > 0 ? 'positive' : 'muted-cell'}>{Number(position.pnl) > 0 ? '+' : ''}{position.pnl}</td>
                      <td data-label="Financing" className={Number(position.financing) < 0 ? 'negative' : Number(position.financing) > 0 ? 'positive' : 'muted-cell'}>
                        {Number(position.financing) < 0 ? '▼ ' : Number(position.financing) > 0 ? '▲ +' : ''}
                        {position.financing && Number(position.financing) !== 0 ? position.financing : '—'}
                      </td>
                      <td data-label="Action">
                        <div className="trade-actions">
                          <button
                            className="trade-detail-toggle"
                            type="button"
                            aria-expanded={expandedTradeId === position.id}
                            aria-controls={expandedTradeId === position.id ? `trade-details-${position.id}` : undefined}
                            aria-label={`${expandedTradeId === position.id ? 'Hide' : 'Show'} ${position.symbol} trade details`}
                            onClick={() => setExpandedTradeId((current) => current === position.id ? null : position.id)}
                          >
                            {expandedTradeId === position.id ? 'Hide details' : 'Details'}
                          </button>
                        {positionView === 'open' && (position.manual || position.source === 'auto') && userRole !== 'viewer' ? (
                          <>
                            {position.manual && <button className="modify-position-button" type="button" onClick={() => { setModifyError(null); setModifyStopLoss(position.virtualStopPrice ?? ''); setModifyTakeProfit(position.takeProfit ?? ''); setModifyPositionTarget(position) }}>Modify</button>}
                            <button className="close-position-button" type="button" onClick={() => { setCloseError(null); setCloseTarget(position) }}>Close</button>
                          </>
                        ) : positionView === 'closed' ? <span className="muted-cell">Closed</span> : '—'}
                        </div>
                        {position.trailingRecovery && (
                          <div className="trade-close-recovery">
                            <small className={position.trailingRecovery.status === 'failed' || position.trailingRecovery.status === 'interrupted' ? 'negative' : 'trailing-recovery-status'}>
                              {formatTrailingRecoveryStatus(
                                position,
                                trailingCycleForPosition(
                                  position,
                                  portfolioRiskQuery.data?.config.trailingTimeCycleMinutes ?? 1440,
                                ),
                              )}
                            </small>
                            <small className={position.trailingRecovery.priceImproved === false ? 'negative' : position.trailingRecovery.priceImproved === true ? 'positive' : 'trailing-recovery-status'}>
                              {formatTrailingRecoveryOutcome(position, positionsQuery.data?.accountCurrency)}
                            </small>
                          </div>
                        )}
                      </td>
                    </tr>
                    {expandedTradeId === position.id && (
                      <tr className="trade-details-row">
                        <td colSpan={11}>
                          <TradeDetailsPanel
                            trade={position}
                            accountCurrency={positionsQuery.data?.accountCurrency ?? account?.accountCurrency ?? ''}
                            now={clockNow}
                            cycleMinutes={portfolioRiskQuery.data?.config.trailingTimeCycleMinutes ?? 1440}
                            initialActivationOffsetPips={portfolioRiskQuery.data?.config.trailingActivationOffsetPips ?? null}
                          />
                        </td>
                      </tr>
                    )}
                    </Fragment>
                  ))}
                  {!positionsQuery.isLoading && visiblePositions.length === 0 && <tr><td className="empty-cell" colSpan={11}>{positionsQuery.isError ? 'Broker positions could not be loaded.' : `No ${positionView} broker trades.`}</td></tr>}
                </tbody>
              </table>
            </div>
            {autoExecution && (
              <section className="entry-tracking-section" aria-label="Global Signal entry tracking history">
                <div className="entry-tracking-section-heading">
                  <div>
                    <p className="eyebrow">Global Signal</p>
                    <h4>Inverse trailing entry history</h4>
                  </div>
                  <span
                    className="entry-tracking-summary"
                    role="status"
                    aria-live="polite"
                    aria-atomic="true"
                  >
                    <span><i aria-hidden="true">👀</i> {activeGlobalEntryTrackers.filter((tracker) => tracker.status === 'tracking').length} waiting</span>
                    <span><i aria-hidden="true">⏱️</i> {activeGlobalEntryTrackers.filter((tracker) => tracker.status === 'expired').length} wait ended</span>
                    <span><i aria-hidden="true">✅</i> {activeGlobalEntryTrackers.filter((tracker) => tracker.status === 'triggered').length} completed</span>
                    <span><i aria-hidden="true">❌</i> {activeGlobalEntryTrackers.filter((tracker) => tracker.status === 'cancelled').length} rejected</span>
                    <span
                      className="entry-tracking-average"
                      aria-label="Average observed time to estimated breakeven"
                      title="Uses the recorded spread plus a one-pip cost buffer over the 24 hours after each trailing entry. Histories that do not reach breakeven are excluded."
                    >
                      📊 Avg. time to breakeven: {autoExecution?.globalSignalEntryBreakeven?.sampleCount
                        ? formatCycleDuration(
                          autoExecution.globalSignalEntryBreakeven.averageElapsedSeconds / 60,
                        )
                        : '—'}
                      {autoExecution?.globalSignalEntryBreakeven?.sampleCount
                        ? ` · ${autoExecution.globalSignalEntryBreakeven.sampleCount} histories`
                        : ''}
                    </span>
                  </span>
                </div>
                {activeGlobalEntryTrackers.length > 0
                  ? <div className="entry-tracking-grid" aria-live="polite">
                    {visibleGlobalEntryTrackers.map((tracker) => (
                      <GlobalSignalEntryChart
                        key={`${tracker.instrument}:${tracker.signalTime}`}
                        tracker={tracker}
                        now={clockNow}
                      />
                    ))}
                  </div>
                  : <p className="entry-tracking-chart-empty">
                    No entry checks yet. History appears when a Global Signal qualifies for an entry.
                  </p>}
                {globalEntryHistoryPageCount > 1 && (
                  <nav className="entry-tracking-pagination" aria-label="Inverse trailing history pages">
                    <button
                      type="button"
                      onClick={() => setGlobalEntryHistoryPage(
                        Math.max(1, currentGlobalEntryHistoryPage - 1),
                      )}
                      disabled={currentGlobalEntryHistoryPage === 1}
                    >
                      Previous
                    </button>
                    {globalEntryHistoryStart > 1 && (
                      <>
                        <button
                          type="button"
                          aria-label="Page 1"
                          onClick={() => setGlobalEntryHistoryPage(1)}
                        >
                          1
                        </button>
                        {globalEntryHistoryStart > 2 && <span aria-hidden="true">…</span>}
                      </>
                    )}
                    {globalEntryHistoryPages.map((page) => (
                      <button
                        key={page}
                        type="button"
                        aria-label={`Page ${page}`}
                        aria-current={page === currentGlobalEntryHistoryPage ? 'page' : undefined}
                        onClick={() => setGlobalEntryHistoryPage(page)}
                      >
                        {page}
                      </button>
                    ))}
                    {globalEntryHistoryPages[globalEntryHistoryPages.length - 1]
                      < globalEntryHistoryPageCount && (
                      <>
                        <span aria-hidden="true">…</span>
                        <button
                          type="button"
                          aria-label={`Page ${globalEntryHistoryPageCount}`}
                          onClick={() => setGlobalEntryHistoryPage(globalEntryHistoryPageCount)}
                        >
                          {globalEntryHistoryPageCount}
                        </button>
                      </>
                    )}
                    <button
                      type="button"
                      onClick={() => setGlobalEntryHistoryPage(
                        Math.min(
                          globalEntryHistoryPageCount,
                          currentGlobalEntryHistoryPage + 1,
                        ),
                      )}
                      disabled={currentGlobalEntryHistoryPage === globalEntryHistoryPageCount}
                    >
                      Next
                    </button>
                  </nav>
                )}
              </section>
            )}
          </div>

          <div className="panel">
            <div className="panel-header compact">
              <div><p className="eyebrow">Broker orders</p><h3><Icon name="orders" />Pending orders</h3></div>
              <span className="muted-cell">Live OANDA data</span>
            </div>
            {pendingOrdersQuery.isError && <p className="inline-error">Broker pending orders could not be loaded.</p>}
            <div className="position-table-scroll">
              <table className="positions-table">
                <thead><tr><th>ID</th><th>Symbol</th><th>Side</th><th>Units</th><th>Price</th><th>Action</th></tr></thead>
                <tbody>
                  {(pendingOrdersQuery.data ?? []).map((order) => (
                    <tr key={order.id}>
                      <td>{order.id}</td><td>{order.symbol}</td><td className={order.side === 'BUY' ? 'long' : 'short'}>{order.side}</td>
                      <td>{Number(order.volume).toLocaleString()}</td><td>{order.price}</td>
                      <td>                      {userRole === 'viewer'
                        ? <span className="muted-cell">Read only</span>
                        : (
                          <div className="trade-actions">
                            {order.manual && <button className="modify-position-button" type="button" onClick={() => { setModifyError(null); setModifyPendingPrice(order.price); setModifyPendingUnits(order.volume); setModifyPendingTarget(order) }}>✏️ Modify</button>}
                            <button className="cancel-pending-order-button" type="button" onClick={() => { setCancelPendingError(null); setCancelPendingTarget(order) }}>✖️ Cancel</button>
                            {!order.manual && <span className="muted-cell">Broker-managed</span>}
                          </div>
                        )}</td>
                    </tr>
                  ))}
                  {!pendingOrdersQuery.isLoading && !pendingOrdersQuery.isError && (pendingOrdersQuery.data?.length ?? 0) === 0 && <tr><td className="empty-cell" colSpan={6}>No broker pending orders.</td></tr>}
                </tbody>
              </table>
            </div>
          </div>

        </div>

        <div className="side-column">
          <div className="panel strategy-engine-panel">
            <div className="panel-header compact">
              <div>
                <p className="eyebrow">Strategy engine</p>
                <h3>🤖 Signals & automation</h3>
              </div>
              <span className={`strategy-status-badge ${strategyStatus.tone}`} aria-live="polite">
                {strategyStatus.label}
              </span>
            </div>

            <div className="strategy-auto-controls">
              <div className="strategy-control-copy">
                <strong>Automated execution</strong>
                <p>
                  Only approved strategies can place orders. Risk limits, stop loss, allowed side,
                  broker tradeability, and available depth are checked before entry.
                </p>
              </div>
              {(marketOpenProtectionSelected
                ?? autoExecution?.marketOpenProtectionEnabled
                ?? false) && (
                <div className="pre-close-protection-banner" role="status" aria-live="polite">
                  <strong>MARKET-OPEN PAUSE ON</strong>
                  <span>
                    Automatic entries pause for the first hour after the FX market opens, including
                    reopenings after holiday closures, to reduce reopening volatility and avoid stale candles.
                    {marketOpenCountdown ? ` Entries resume in approximately ${marketOpenCountdown}.` : ' The timer starts at the next market open from the OANDA calendar.'}
                  </span>
                </div>
              )}
              {(preCloseProtectionSelected
                ?? autoExecution?.preCloseProtectionEnabled
                ?? false) && (
                <div className="pre-close-protection-banner" role="status" aria-live="polite">
                  <strong>
                    {autoExecution?.enabled
                      ? 'PRE-CLOSE PROTECTION ON'
                      : 'PRE-CLOSE PROTECTION SELECTED'}
                  </strong>
                  <span>
                    {autoExecution?.enabled
                      ? 'No new strategy entries in the final 3 hours before the weekly close or a holiday/early close; pending orders are cancelled and profitable open trades get a close trailing stop.'
                      : 'This safeguard will run while automation is enabled: pause entries, cancel pending orders, and tighten profitable trades during the final 3 hours before a weekly or holiday close.'}
                  </span>
                </div>
              )}
              {autoExecutionQuery.isError && (
                <small className="inline-error strategy-error" role="alert">
                  {autoExecutionQuery.error instanceof Error
                    ? autoExecutionQuery.error.message
                    : 'Automatic execution status unavailable'}
                </small>
              )}
              {autoExecutionMutation.isError && (
                <small className="inline-error strategy-error" role="alert">
                  {autoExecutionMutationError}
                </small>
              )}
            </div>

            <div className="strategy-live-summary" aria-label="Live automation status">
              <div className="strategy-live-stat">
                <span>Automation</span>
                <strong className={autoExecution?.enabled ? 'success-text' : 'neutral-text'}>
                  {autoExecutionQuery.isError ? 'Unavailable' : autoExecution?.enabled ? 'Enabled' : autoExecutionQuery.isLoading ? 'Checking…' : 'Off'}
                </strong>
              </div>
              <div className="strategy-live-stat">
                <span>Worker</span>
                <strong className={autoExecution?.workerRunning ? 'success-text' : autoExecution?.enabled ? 'error-text' : 'neutral-text'}>
                  {autoExecutionQuery.isError ? 'Unknown' : autoExecution?.workerRunning ? 'Running' : autoExecution?.enabled ? 'Stopped' : 'Idle'}
                </strong>
              </div>
              <div className="strategy-live-stat">
                <span>Environment</span>
                <strong>{autoExecutionQuery.isError ? 'Unknown' : autoExecution?.environment?.toUpperCase() ?? '—'}</strong>
              </div>
              <div className="strategy-live-stat">
                <span>Last cycle</span>
                <strong>{autoExecution?.lastCycleAt ? new Date(autoExecution.lastCycleAt).toLocaleString() : 'No cycle yet'}</strong>
              </div>
            </div>

            {autoExecution?.lastError
              && !autoExecution.lastError.startsWith('Automatic execution was not started.') && (
              <div className="strategy-worker-notice" role="status">
                <strong>Automation notice</strong>
                <span>{autoExecution.lastError}</span>
              </div>
            )}

            <section className="strategy-pair-status" aria-labelledby="strategy-pair-status-title">
              <div className="strategy-section-heading">
                <div>
                  <strong id="strategy-pair-status-title"><Icon name="pairs" />Pair execution status</strong>
                  <small>Pairs with complete settings run independently; blocked pairs remain stopped.</small>
                </div>
                <span className="strategy-pair-counts">
                  <span className="strategy-pair-count-running">{runningPairCount} running</span>
                                    <span className="strategy-pair-count-stopped">{stoppedPairCount} stopped</span>
                </span>
              </div>
              <div className="strategy-pair-status-list" aria-live="polite">
                {pairStatuses.map((pair) => {
                  const openSides = [...new Set(
                    (positionsQuery.data?.open ?? [])
                      .filter((position) => (
                        position.symbol.replace(/_/g, '/').toUpperCase()
                        === pair.pair.replace(/_/g, '/').toUpperCase()
                      ))
                      .map((position) => position.side === 'BUY' ? 'LONG' : 'SHORT'),
                  )]
                  return (
                    <article
                      className={`strategy-pair-row ${pair.status}`}
                      key={pair.pair}
                    >
                      <div className="strategy-pair-heading">
                        <strong>{pair.pair}</strong>
                        <span className={`strategy-pair-badge ${pair.status}`}>
                          {pair.status === 'running' ? 'Running' : 'Stopped'}
                        </span>
                      </div>
                      {openSides.length > 0 && (
                        <div className="strategy-pair-live-details">
                          {openSides.length > 0 && (
                            <div className="strategy-pair-live-detail">
                              <span>Open trade{openSides.length > 1 ? 's' : ''}</span>
                              <strong className={`strategy-pair-direction ${openSides.length === 1 ? openSides[0].toLowerCase() : ''}`}>
                                {openSides.join(' / ')}
                              </strong>
                            </div>
                          )}
                        </div>
                      )}
                      {pair.reasons.length > 0 && (
                        <ul className="strategy-pair-reasons">
                          {pair.reasons.map((reason) => {
                            const normalizedReason = reason.toLowerCase()
                            const category = normalizedReason.includes('strategy')
                              ? 'strategy'
                              : normalizedReason.includes('risk')
                                || normalizedReason.includes('stop loss')
                                || normalizedReason.includes('exposure')
                                || normalizedReason.includes('entry side')
                                  ? 'risk'
                                  : 'setup'
                            const icon = category === 'strategy' ? '🧠' : category === 'risk' ? '🛡️' : '⚙️'
                            return (
                              <li className={`strategy-pair-reason ${category}`} key={reason}>
                                <span aria-hidden="true">{icon}</span>
                                <span>{reason}</span>
                              </li>
                            )
                          })}
                        </ul>
                      )}
                    </article>
                  )
                })}
                {!autoExecutionQuery.isLoading && !autoExecutionQuery.isError && pairStatuses.length === 0 && (
                  <p className="strategy-empty-state">No configured pairs are available for status reporting.</p>
                )}
                {autoExecutionQuery.isLoading && (
                  <p className="strategy-empty-state">Loading pair readiness…</p>
                )}
              </div>
            </section>

            <section className="strategy-results" aria-labelledby="strategy-results-title">
              <div className="strategy-section-heading">
                <div>
                  <strong id="strategy-results-title">📡 Latest execution results</strong>
                  <small>Automatically refreshes every 5 seconds</small>
                </div>
                <div className="strategy-refresh-state" aria-live="polite" aria-atomic="true">
                  <span className={`strategy-refresh-indicator ${autoExecutionQuery.isFetching ? 'is-refreshing' : ''}`} aria-hidden="true" />
                  <span>{autoExecutionQuery.isFetching ? 'Refreshing' : 'Live status'}</span>
                </div>
              </div>
              <div className="strategy-results-list">
                {autoExecutionQuery.isLoading && <p className="strategy-empty-state">Connecting to the strategy worker…</p>}
                {autoExecution?.results.slice(0, 5).map((result) => {
                  const status = formatExecutionResultStatus(result.status)
                  const resultKey = `${result.pair}-${result.candleTime}-${result.status}-${result.signal ?? ''}`
                  const resultTime = result.generatedAt ?? result.candleTime
                  const signalSourceLabel = result.signalSource === 'global'
                    ? 'Global Signal'
                    : result.signalSource === 'strategy'
                      ? 'Approved strategy'
                      : null
                  const priceCheck = signalQuoteChecks[resultKey]
                  const displayedSignal = getSignalPresentation(priceCheck?.signal ?? result.signal)
                  const resultSignal = result.signal?.toLowerCase()
                  const hasSignalReference = (
                    (resultSignal === 'long' || resultSignal === 'short')
                    && Boolean(result.signalPrice ?? result.fillPrice)
                  )
                  const displaySignal = priceCheck?.signal ?? (hasSignalReference ? resultSignal : undefined)
                  const displayReference = priceCheck?.referencePrice
                    ?? (hasSignalReference ? result.signalPrice ?? result.fillPrice : undefined)
                  const referencePriceValue = parseAmountValue(displayReference)
                  const currentPriceValue = parseAmountValue(priceCheck?.currentPrice)
                  const isShortSignal = displaySignal === 'short'
                  const changePercent = referencePriceValue > 0 && currentPriceValue > 0
                    ? ((isShortSignal ? referencePriceValue - currentPriceValue : currentPriceValue - referencePriceValue) / referencePriceValue) * 100
                    : null
                  return (
                    <article className="strategy-result-card" key={resultKey}>
                      <div className="strategy-result-heading">
                        <div>
                          <strong>{result.pair}</strong>
                          <small>{signalSourceLabel ? `${signalSourceLabel} · ` : ''}{result.signalTimeframe ?? result.timeframe}{resultTime ? ` · ${new Date(resultTime).toLocaleString()}` : ''}</small>
                        </div>
                        <span className={`strategy-result-status ${status.tone}`}>{status.icon} {status.label}</span>
                      </div>
                      <div className="strategy-result-details">
                        <span className={`strategy-signal ${displayedSignal.tone}`}>{displayedSignal.icon} {displayedSignal.label}</span>
                        {result.units !== undefined && <span>📦 {Number(result.units).toLocaleString()} units</span>}
                        {result.fillPrice && <span>💱 Fill {result.fillPrice}</span>}
                        {result.row !== undefined && <span>📚 Limit row {result.row}</span>}
                        {result.entryPrice && <span>Limit price {result.entryPrice}</span>}
                        {result.fallbackPrice && <span>Fallback: one pip better</span>}
                        {result.nextAttemptAt && (
                          <span>Next attempt {new Date(result.nextAttemptAt).toLocaleTimeString()}</span>
                        )}
                        {result.finalMarketOrder && <span>Final market order</span>}
                      </div>
                      <div className="strategy-price-check">
                        <button
                          type="button"
                          className="strategy-price-check-button"
                          disabled={priceCheck?.loading}
                          onClick={() => { void checkExecutionPrice(result, resultKey) }}
                        >
                          {priceCheck?.loading
                            ? hasSignalReference ? 'Checking live price…' : 'Searching up to 200 candles…'
                            : priceCheck?.currentPrice
                              ? 'Check again'
                              : hasSignalReference ? 'Check live price' : 'Find latest signal & price'}
                        </button>
                        {priceCheck?.currentPrice && (
                          <div className="strategy-price-check-result" aria-live="polite">
                            <span>{priceCheck.candlesBack === undefined
                              ? result.signalPrice ? 'Signal close' : 'Fill reference'
                              : `Signal close · ${priceCheck.candlesBack} candles back`}
                              <strong>{displayReference ?? '—'}</strong>
                            </span>
                            <span>Current price <strong>{priceCheck.currentPrice}</strong></span>
                            <strong className={changePercent === null ? 'muted-cell' : changePercent < 0 ? 'negative' : 'positive'}>
                              {changePercent === null ? '—' : `${changePercent > 0 ? '+' : ''}${changePercent.toFixed(2)}%`}
                            </strong>
                            <small>{priceCheck.quoteTime ? `Quote ${new Date(priceCheck.quoteTime).toLocaleTimeString()}` : 'Live broker quote'}</small>
                            <small>{isShortSignal || result.signal?.toLowerCase() === 'long'
                              ? 'Percentage is adjusted to the signal direction.'
                              : 'Percentage is the raw market price change.'}</small>
                          </div>
                        )}
                        {priceCheck?.error && <small className="strategy-price-check-error" role="status">{priceCheck.error}</small>}
                        {priceCheck?.currentPrice && referencePriceValue <= 0 && (
                          <small className="strategy-price-check-error">A reference price was not available to calculate a change.</small>
                        )}
                      </div>
                      {result.reason && <p>{result.reason}</p>}
                    </article>
                  )
                })}
                {!autoExecutionQuery.isLoading && !autoExecutionQuery.isError && (autoExecution?.results.length ?? 0) === 0 && (
                  <p className="strategy-empty-state">No strategy cycles have reported results yet.</p>
                )}
                {autoExecutionQuery.isError && (
                  <p className="strategy-empty-state" role="status">Live execution results are unavailable until the connection is restored.</p>
                )}
              </div>
            </section>

            <div className="strategy-control-actions strategy-panel-actions">
              <label className={`pre-close-protection-toggle ${
                (marketOpenProtectionSelected
                  ?? autoExecution?.marketOpenProtectionEnabled
                  ?? false) ? 'is-enabled' : ''
              }`}>
                <input
                  type="checkbox"
                  checked={marketOpenProtectionSelected
                    ?? autoExecution?.marketOpenProtectionEnabled
                    ?? false}
                  disabled={userRole === 'viewer' || autoExecutionMutation.isPending}
                  onChange={(event) => {
                    const enabled = event.currentTarget.checked
                    setMarketOpenProtectionSelected(enabled)
                    autoExecutionMutation.mutate({
                      enabled: autoExecution?.enabled === true,
                      preCloseProtectionEnabled: preCloseProtectionSelected ?? autoExecution?.preCloseProtectionEnabled ?? false,
                      marketOpenProtectionEnabled: enabled,
                    })
                  }}
                />
                <span>Pause first hour after open</span>
              </label>
              <label className={`pre-close-protection-toggle ${
                (preCloseProtectionSelected
                  ?? autoExecution?.preCloseProtectionEnabled
                  ?? false) ? 'is-enabled' : ''
              }`}>
                <input
                  type="checkbox"
                  checked={preCloseProtectionSelected
                    ?? autoExecution?.preCloseProtectionEnabled
                    ?? false}
                  disabled={userRole === 'viewer' || autoExecutionMutation.isPending}
                  onChange={(event) => changePreCloseProtection(event.currentTarget.checked)}
                />
                <span>Protect final 3 hours</span>
              </label>
              <button
                type="button"
                className={`fast-trade-toggle ${fastTradeEnabled ? 'is-enabled' : ''}`}
                aria-pressed={fastTradeEnabled}
                title="After one hour, close profitable trades and park a near-breakeven limit on the rest"
                disabled={userRole === 'viewer' || fastTradeMutation.isPending}
                onClick={() => {
                  setFastTradeSelected(!fastTradeEnabled)
                  fastTradeMutation.mutate(!fastTradeEnabled)
                }}
              >
                <span className="fast-trade-bolt" aria-hidden="true">⚡</span>
                <span>Fast Trade</span>
                <span className="fast-trade-state">{fastTradeEnabled ? 'On' : 'Off'}</span>
              </button>
              <button
                type="button"
                className={autoExecution?.enabled ? 'danger-action' : 'primary-action'}
                disabled={
                  userRole === 'viewer' ||
                  autoExecutionMutation.isPending ||
                  autoExecutionQuery.isLoading ||
                  autoExecutionQuery.isError
                }
                onClick={toggleAutoExecution}
              >
                {autoExecutionMutation.isPending
                  ? 'Updating…'
                  : autoExecution?.enabled
                    ? '⏹ Stop automation'
                    : '▶ Enable automation'}
              </button>
              <button
                type="button"
                className={`secondary-action strategy-refresh-button ${autoExecutionQuery.isFetching ? 'is-refreshing' : ''}`}
                aria-label={autoExecutionQuery.isFetching ? 'Refreshing strategy status' : 'Refresh strategy status'}
                onClick={() => void autoExecutionQuery.refetch()}
              >
                <span className="strategy-refresh-icon" aria-hidden="true">↻</span>
                <span>Refresh status</span>
              </button>
            </div>
          </div>
        </div>
      </section>

        </div>
        {showPortfolioCockpit && (
        <div className="panel dashboard-parent dashboard-parent--account">
          <div className="dashboard-parent-heading">
            <div><p className="eyebrow">Account & execution</p><h3><Icon name="cockpit" />Portfolio cockpit</h3></div>
            <span className="dashboard-parent-count">{usedPercent === null ? 'Margin —' : `Margin ${usedPercent}%`}</span>
          </div>
      <section className="lower-grid">
        <div className="panel order-panel">
          <div className="panel-header compact">
            <div>
              <p className="eyebrow">Execution controls</p>
              <h3><Icon name="ticket" />Order ticket</h3>
            </div>
          </div>

          <div className="order-form">
            <div className="quote-strip">
              <div className="quote-strip-heading"><strong>{activeInstrument}</strong>              <span className={brokerQuote?.tradeable ? 'quote-live' : 'quote-delayed'}>{brokerQuote?.tradeable ? `${brokerQuote.environment.toUpperCase()} CONNECTED` : quoteQuery.isError ? 'QUOTE UNAVAILABLE' : 'WAITING FOR BROKER'}</span></div>
              <div className="quote-values">
                <div><span>Bid</span><strong>{displayQuote ? Number(displayQuote.bid).toFixed(pricePrecision) : '—'}</strong></div>
                <div><span>Ask</span><strong>{displayQuote ? Number(displayQuote.ask).toFixed(pricePrecision) : '—'}</strong></div>
                <div><span>Spread</span><strong>{displayQuote ? Number(displayQuote.spread).toFixed(pricePrecision) : '—'}</strong></div>
              </div>
              <small>{brokerQuote ? `Updated ${new Date(brokerQuote.time).toLocaleTimeString()} · ${brokerQuote.environment}` : quoteQuery.isError ? 'No broker quote. Orders are disabled.' : 'Connecting to broker quote…'}</small>
            </div>

            <div className="field-row">
              <label>
                <span>Instrument</span>
                <select value={activeInstrument} onChange={(event) => { setInstrument(event.target.value); setLimitPrice('') }}>
                  {instrumentOptions.map((pair) => (
                    <option key={pair} value={pair}>{pair}</option>
                  ))}
                </select>
              </label>
              <label>
                <span>Side</span>
                <select value={side} onChange={(event) => setSide(event.target.value as 'BUY' | 'SELL')}>
                  <option value="BUY">BUY</option>
                  <option value="SELL">SELL</option>
                </select>
              </label>
              <label>
                <span>Order type</span>
                <select value={orderType} onChange={(event) => setOrderType(event.target.value as 'market' | 'limit')}>
                  <option value="market">Market</option>
                  <option value="limit">Limit</option>
                </select>
              </label>
            </div>

            <div className="field-row">
              <label>
                <span>Units</span>
                <input type="number" min={minimumTradeSize} step="1" value={units} onChange={(event) => setUnits(Number(event.target.value) || 0)} />
              </label>
              <label>
                <span>Risk %</span>
                <input type="number" step="0.01" value={riskPercent} onChange={(event) => setRiskPercent(Number(event.target.value) || 0)} />
              </label>
              {orderType === 'limit' && (
                <label>
                  <span>Limit price</span>
                  <input type="number" min="0" step={10 ** -pricePrecision} value={limitPrice || (Number.isFinite(entryPrice) ? entryPrice.toFixed(pricePrecision) : '')} onChange={(event) => setLimitPrice(event.target.value)} />
                </label>
              )}
            </div>

            <div className="field-row">
              <label>
                <span>Protection input</span>
                <select value={protectionMode} onChange={(event) => setProtectionMode(event.target.value as 'pips' | 'percent' | 'price')}>
                  <option value="pips">Pips</option>
                  <option value="price">Price</option>
                  <option value="percent">Percent</option>
                </select>
                <small className="calculated-price">1 pip = {pipSize.toFixed(pricePrecision)} {instrument.split('/')[1] ?? ''}</small>
              </label>
              <label>
                <span>Bot stop trigger {protectionMode === 'pips' ? '(pips)' : protectionMode === 'percent' ? '(%)' : '(price)'}</span>
                <input type="number" min="0" step={protectionMode === 'price' ? 10 ** -pricePrecision : protectionMode === 'pips' ? '1' : '0.01'} value={stopLossDistance} onChange={(event) => setStopLossDistance(Number(event.target.value) || 0)} />
                <small className="calculated-price">Bot trigger: {stopLossPrice || '—'} · Emergency broker stop is placed 3× farther away</small>
              </label>
              <label>
                <span>Take profit {protectionMode === 'pips' ? '(pips)' : protectionMode === 'percent' ? '(%)' : '(price)'}</span>
                <input type="number" min="0" step={protectionMode === 'price' ? 10 ** -pricePrecision : protectionMode === 'pips' ? '1' : '0.01'} value={takeProfitDistance} onChange={(event) => setTakeProfitDistance(Number(event.target.value) || 0)} />
                <small className="calculated-price">Broker target: {takeProfitPrice || '—'}</small>
              </label>
            </div>

            <div className="dom-panel">
              <div className="dom-heading">
                <strong>Depth of Market</strong>
                <span>{brokerQuote?.bids?.length || brokerQuote?.asks?.length ? 'OANDA liquidity levels' : 'Top quote only'}</span>
              </div>
              <p className="dom-note">{brokerQuote?.bids?.length || brokerQuote?.asks?.length ? 'Broker-provided price/liquidity levels; not a centralized FX order book. Select a row to create a limit order at that price.' : 'No depth was returned by the broker. Suggested fallback: selectable top Bid/Ask only; volume is unavailable.'}</p>
              <div className="position-table-scroll">
                <table className="positions-table dom-table">
                  <thead><tr><th>Buy units</th><th>Price</th><th>Distance from mid</th><th>Sell units</th></tr></thead>
                  <tbody>
                    {(brokerQuote?.asks?.length
                      ? [...brokerQuote.asks].sort((a, b) => Number(b.price) - Number(a.price)).slice(0, 5)
                      : brokerQuote ? [{ price: brokerQuote.ask, units: '—' }] : []
                    ).map((level, index) => (
                      <tr key={`ask-${index}`} className="dom-ask-row">
                        <td>{Number.isFinite(Number(level.units)) ? Number(level.units).toLocaleString() : level.units}</td>
                        <td><button type="button" onClick={() => { setSide('BUY'); setOrderType('limit'); setLimitPrice(level.price) }}>{Number(level.price).toFixed(pricePrecision)}</button></td>
                        <td>{(() => {
                          const distance = getOrderBookDistance(level.price, orderBookMarketPrice, pipSize)
                          return distance ? <span className="dom-distance"><strong>{distance.pips} pips</strong><small>{distance.percent}</small></span> : '—'
                        })()}</td>
                        <td>—</td>
                      </tr>
                    ))}
                    <tr className="dom-spread-row"><td colSpan={4}>Mid-market {Number.isFinite(orderBookMarketPrice) ? orderBookMarketPrice.toFixed(pricePrecision) : '—'} · Spread {displayQuote ? Number(displayQuote.spread).toFixed(pricePrecision) : '—'}</td></tr>
                    {(brokerQuote?.bids?.length
                      ? [...brokerQuote.bids].sort((a, b) => Number(b.price) - Number(a.price)).slice(0, 5)
                      : brokerQuote ? [{ price: brokerQuote.bid, units: '—' }] : []
                    ).map((level, index) => (
                      <tr key={`bid-${index}`} className="dom-bid-row">
                        <td>—</td>
                        <td><button type="button" onClick={() => { setSide('SELL'); setOrderType('limit'); setLimitPrice(level.price) }}>{Number(level.price).toFixed(pricePrecision)}</button></td>
                        <td>{(() => {
                          const distance = getOrderBookDistance(level.price, orderBookMarketPrice, pipSize)
                          return distance ? <span className="dom-distance"><strong>{distance.pips} pips</strong><small>{distance.percent}</small></span> : '—'
                        })()}</td>
                        <td>{Number.isFinite(Number(level.units)) ? Number(level.units).toLocaleString() : level.units}</td>
                      </tr>
                    ))}
                    {!brokerQuote && <tr><td colSpan={4} className="empty-cell">Waiting for live broker levels…</td></tr>}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="live-order-metrics">
              <div><span>Units available</span><strong>{Number.isFinite(orderUnitsAvailable) ? orderUnitsAvailable.toLocaleString() : '—'}</strong></div>
              <div><span>Value / pip</span><strong>{Number.isFinite(pipValue) ? `${pipValue.toFixed(2)} ${accountCurrency}` : '—'}</strong></div>
              <div><span>Take profit estimate</span><strong>{Number.isFinite(estimatedTakeProfit) ? `${estimatedTakeProfit.toFixed(2)} ${accountCurrency}` : '—'}</strong><small>At selected target</small></div>
              <div><span>Trade value</span><strong>{Number.isFinite(tradeValue) ? `${tradeValue.toFixed(2)} ${tradeValueCurrency}` : '—'}</strong></div>
              <div><span>Margin required (est.)</span><strong>{Number.isFinite(estimatedMargin) ? `${estimatedMargin.toFixed(2)} ${accountCurrency}` : '—'}</strong><small>{brokerQuote?.marginRate ? `Margin rate ${Number(brokerQuote.marginRate) * 100}%` : 'Broker margin rate unavailable'}</small></div>
              <div><span>Margin available</span><strong>{brokerQuote?.marginAvailable ? `${Number(brokerQuote.marginAvailable).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${accountCurrency}` : '—'}</strong><small>{brokerQuote?.conversionError ? 'Conversion quote unavailable' : 'Live broker account'}</small></div>
            </div>

            <div className="field-row compact-row">
              <div className="recommendation-box">
                <span>Suggested size</span>
                <strong>{recommendedUnits.toLocaleString()} units</strong>
              </div>
              <div className="status-box">
                <span>Order status</span>
                <strong>{orderStatus ? orderStatus.status : 'Idle'}</strong>
              </div>
            </div>

            {orderValidationMessage && <small className="calculated-price" role="alert">{orderValidationMessage}</small>}

            <div className="actions-row">
              <button
                className="primary-action"
                disabled={!canSubmitOrder}
                onClick={() => setConfirmOpen(true)}
                style={{ opacity: canSubmitOrder ? 1 : 0.5 }}
              >
                {isSubmitting ? 'Submitting...' : orderType === 'limit' ? 'Submit limit order' : 'Submit market order'}
              </button>
              <button className="secondary-action" type="button" onClick={() => setOrderStatus(null)}>Reset</button>
            </div>

            {orderStatus && (
              <div className="status-rail">
                <div><span>Environment</span><strong>{orderStatus.environment ?? 'practice'}</strong></div>
                <div><span>Order ID</span><strong>{orderStatus.orderId ?? '—'}</strong></div>
                <div><span>Transaction</span><strong>{orderStatus.transactionId ?? '—'}</strong></div>
                <div><span>Fill price</span><strong>{orderStatus.fillPrice ?? '—'}</strong></div>
                <div><span>Reason</span><strong>{orderStatus.reason ?? orderStatus.cancelReason ?? '—'}</strong></div>
              </div>
            )}
            {quoteQuery.isError && <p className="inline-error">Live broker pricing is required before an order can be submitted.</p>}
          </div>
        </div>

      </section>
        </div>
        )}
      </section>

      {confirmOpen && (
        <div className="modal-backdrop" onClick={() => setConfirmOpen(false)}>
          <div className="confirm-modal" onClick={(event) => event.stopPropagation()}>
            <p className="eyebrow">Write action requires confirmation</p>
            <h3>Confirm Practice order</h3>
            <p>
              Submit a {side} {orderType} order for <strong>{activeInstrument}</strong> at {activeEntryPrice.toFixed(pricePrecision)}, stop {stopLossPrice}, target {takeProfitPrice}.
            </p>
            <div className="modal-actions">
              <button className="secondary-action" onClick={() => setConfirmOpen(false)}>
                Cancel
              </button>
              <button className="primary-action" disabled={!canSubmitOrder} onClick={handleOrderSubmit}>
                Confirm Practice {orderType} order
              </button>
            </div>
          </div>
        </div>
      )}

      {closeTarget && (
        <div className="modal-backdrop" onClick={() => { if (!isClosing) setCloseTarget(null) }}>
          <div className="confirm-modal" onClick={(event) => event.stopPropagation()}>
            <p className="eyebrow">{closeTarget.source === 'auto' ? 'Automatic strategy position' : 'Manual position'}</p>
            <h3>Close {closeTarget.symbol} {closeTarget.side}?</h3>
            {Number(closeTarget.pnl) < 0 && (
              <p>This position is currently losing ({closeTarget.pnl}). The configured virtual stop and EMA Close trailing policy remain active while it stays open. Confirming below is an explicit manual market close.</p>
            )}
            {Number(closeTarget.pnl) >= 0 && (
              <p>Close all {Number(closeTarget.units).toLocaleString()} units at the broker’s current market price. This cannot be undone.</p>
            )}
            {closeError && <p className="inline-error">{closeError}</p>}
            <div className="modal-actions">
              <button className="secondary-action" disabled={isClosing} onClick={() => setCloseTarget(null)}>Cancel</button>
              <button className="danger-action" disabled={isClosing} onClick={handlePositionClose}>{isClosing ? 'Closing…' : 'Confirm manual close'}</button>
            </div>
          </div>
        </div>
      )}

      {cancelPendingTarget && (
        <div className="modal-backdrop" onClick={() => { if (!isCancellingPending) setCancelPendingTarget(null) }}>
          <div className="confirm-modal cancel-order-modal" onClick={(event) => event.stopPropagation()}>
            <p className="eyebrow">Broker order · Pending</p>
            <h3>Cancel {cancelPendingTarget.symbol} {cancelPendingTarget.side}?</h3>
            <div className="cancel-order-summary">
              <span>Order ID<strong>{cancelPendingTarget.id}</strong></span>
              <span>Units<strong>{Number(cancelPendingTarget.volume).toLocaleString()}</strong></span>
              <span>Limit price<strong>{cancelPendingTarget.price}</strong></span>
            </div>
            <p>🚫 This will send a cancellation request to OANDA. If the order has already filled, it cannot be cancelled.</p>
            {cancelPendingError && <p className="inline-error" role="alert">{cancelPendingError}</p>}
            <div className="modal-actions">
              <button className="secondary-action" disabled={isCancellingPending} onClick={() => setCancelPendingTarget(null)}>Keep order</button>
              <button className="danger-action" disabled={isCancellingPending} onClick={handlePendingOrderCancel}>{isCancellingPending ? 'Cancelling…' : '✖️ Confirm cancellation'}</button>
            </div>
          </div>
        </div>
      )}

      {(modifyPositionTarget || modifyPendingTarget) && (
        <div className="modal-backdrop" onClick={() => { if (!isModifying) { setModifyPositionTarget(null); setModifyPendingTarget(null) } }}>
          <div className="confirm-modal" onClick={(event) => event.stopPropagation()}>
            <p className="eyebrow">Broker modification</p>
            {modifyPositionTarget ? (
              <>
                <h3>Modify {modifyPositionTarget.symbol} protection</h3>
                <label className="modal-field"><span>Bot stop trigger price</span><input type="number" min="0" step={10 ** -modifyPricePrecision} value={modifyStopLoss} onChange={(event) => setModifyStopLoss(event.target.value)} /></label>
                <label className="modal-field"><span>Take profit price</span><input type="number" min="0" step={10 ** -modifyPricePrecision} value={modifyTakeProfit} onChange={(event) => setModifyTakeProfit(event.target.value)} /></label>
                <p>The bot monitors this trigger; reaching it starts the account-wide broker trailing profile. Existing broker stops are left unchanged. Take-profit changes are sent to OANDA.</p>
              </>
            ) : modifyPendingTarget ? (
              <>
                <h3>Modify pending {modifyPendingTarget.symbol} order</h3>
                <label className="modal-field"><span>Limit price</span><input type="number" min="0" step={10 ** -pricePrecision} value={modifyPendingPrice} onChange={(event) => setModifyPendingPrice(event.target.value)} /></label>
                <label className="modal-field"><span>Units</span><input type="number" min="1" step="1" value={modifyPendingUnits} onChange={(event) => setModifyPendingUnits(event.target.value)} /></label>
                <p>This updates the broker's pending order price and signed units.</p>
              </>
            ) : null}
            {(modifyError || modifyProtectionValidation) && <p className="inline-error">{modifyError ?? modifyProtectionValidation}</p>}
            <div className="modal-actions">
              <button className="secondary-action" disabled={isModifying} onClick={() => { setModifyPositionTarget(null); setModifyPendingTarget(null) }}>Cancel</button>
              <button className="primary-action" disabled={isModifying || Boolean(modifyProtectionValidation)} onClick={handleModificationSubmit}>{isModifying ? 'Saving…' : 'Save trigger and target'}</button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
