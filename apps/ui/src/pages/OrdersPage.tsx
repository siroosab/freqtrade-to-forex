import { useQuery } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { getOrders, getOrdersChart, getSetupStatus, type OrderHistoryStatus } from '../api/mockApi'
import { ForexChart } from '../components/ForexChart'
import { ChartDataControls } from '../components/ChartDataControls'
import { chartCandleCount, chartTimeframeFromStrategy } from '../components/chartOptions'
import { useUiStore } from '../store/useUiStore'
import type { Order } from '../types'

function orderStatusDescription(order: Order) {
  if (order.reason) {
    const readableReason = order.reason
      .toLowerCase()
      .split('_')
      .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
      .join(' ')
    return `Reason: ${readableReason}`
  }

  switch (order.status) {
    case 'Open':
      return 'Trade is active; P/L is unrealized.'
    case 'Closed':
      return 'Trade is closed; P/L is realized.'
    case 'Rejected':
      return 'The broker declined this order; no fill was confirmed.'
    case 'Cancelled':
      return 'The order was cancelled before it could be filled.'
    case 'Pending':
      return 'The order is waiting to be filled.'
    case 'Filled':
      return 'The broker confirmed that this order was filled.'
  }
}

function pairConfigKey(symbol: string) {
  return symbol.trim().toUpperCase().replace(/\//g, '_')
}

function displayPairTimeframe(timeframe: string | undefined) {
  return timeframe ? chartTimeframeFromStrategy(timeframe, timeframe) : 'Not configured'
}

export function OrdersPage() {
  const [status, setStatus] = useState<OrderHistoryStatus>('all')
  const [limit, setLimit] = useState(50)
  const chartDetailsRef = useRef<HTMLDetailsElement>(null)
  const chartSectionRef = useRef<HTMLElement>(null)
  const ordersQuery = useQuery({
    queryKey: ['orders', status, limit],
    queryFn: () => getOrders(status, limit),
    refetchInterval: 15_000,
    retry: false,
  })
  const availablePairs = useUiStore((state) => state.selectedInstruments)
  const [selectedPair, setSelectedPair] = useState(availablePairs[0] ?? '')
  const pair = selectedPair || availablePairs[0] || ''
  const setupQuery = useQuery({ queryKey: ['setup-status'], queryFn: getSetupStatus })
  const [timeframeOverride, setTimeframeOverride] = useState<string | null>(null)
  const pairKey = pairConfigKey(pair)
  const pairStrategies = setupQuery.data?.pairStrategies ?? {}
  const pairTimeframes = setupQuery.data?.pairTimeframes ?? {}
  const configuredPairKeys = [...new Set([...Object.keys(pairStrategies), ...Object.keys(pairTimeframes)])]
    .filter((key) => pairStrategies[key] || pairTimeframes[key])
  const configuredStrategyNames = [...new Set(configuredPairKeys
    .map((key) => pairStrategies[key])
    .filter((strategy): strategy is string => Boolean(strategy)))]
  const configuredTimeframes = [...new Set(configuredPairKeys
    .map((key) => pairTimeframes[key])
    .filter((value): value is string => Boolean(value))
    .map((value) => chartTimeframeFromStrategy(value, value)))]
  const timeframe = timeframeOverride
    ?? chartTimeframeFromStrategy(setupQuery.data?.pairTimeframes[pairKey], 'M15')
  const [countMultiplier, setCountMultiplier] = useState(1)
  const chartQuery = useQuery({
    queryKey: ['orders-chart', pair, timeframe, countMultiplier],
    queryFn: () => getOrdersChart(pair, timeframe, chartCandleCount(countMultiplier)),
    refetchInterval: 30000,
    enabled: !setupQuery.isLoading && Boolean(pair),
  })
  const orders = ordersQuery.data?.orders ?? []
  const selectOrderSymbol = (symbol: string) => {
    const normalizedPair = symbol.trim().toUpperCase().replace(/_/g, '/')
    if (!normalizedPair) return
    setSelectedPair(normalizedPair)
    if (chartDetailsRef.current) chartDetailsRef.current.open = true
    chartSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const formatPnl = (value: string | null, currency: string) => {
    if (value === null) return '—'
    const amount = Number(value)
    if (!Number.isFinite(amount)) return '—'
    return new Intl.NumberFormat(undefined, {
      style: 'currency',
      currency,
      currencyDisplay: 'code',
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(amount)
  }

  return (
    <>
      <header className="topbar">
        <div>
          <p className="eyebrow">Orders</p>
          <h2>Execution log</h2>
          <p className="orders-source-note">Live OANDA account data · refreshed every 15 seconds · transaction history up to {ordersQuery.data?.historyDays ?? 365} days</p>
        </div>
      </header>

      <section className="panel page-panel orders-chart-panel" ref={chartSectionRef}>
        <details className="market-context-details" open ref={chartDetailsRef}>
          <summary className="panel-header compact market-context-summary">
            <div><p className="eyebrow">Market context</p><h3>Signals and trade map</h3></div>
          </summary>
          <div className="market-context-content">
            <div className="chart-controls">
              <select aria-label="Chart pair" value={pair} onChange={(event) => setSelectedPair(event.target.value)}>
                {pair && !availablePairs.includes(pair) && <option value={pair}>{pair}</option>}
                {availablePairs.length
                  ? availablePairs.map((item) => <option key={item} value={item}>{item}</option>)
                  : !pair && <option value="" disabled>No configured pairs</option>}
              </select>
              <ChartDataControls timeframe={timeframe} countMultiplier={countMultiplier} onTimeframeChange={setTimeframeOverride} onCountMultiplierChange={setCountMultiplier} />
            </div>
            {!pair && <p className="orders-source-note">No trading pairs are configured. Add at least one pair in Setup to view market data.</p>}
            {chartQuery.isLoading && <p>Loading broker candles and approved strategy signals…</p>}
            {chartQuery.isError && <p role="alert">{chartQuery.error instanceof Error ? chartQuery.error.message : 'Chart data unavailable from the broker API.'}</p>}
            {chartQuery.data && <ForexChart data={chartQuery.data} />}
          </div>
        </details>
      </section>

      <section className="panel page-panel">
        <div className="orders-panel-header">
          <div className="orders-heading-copy">
            <p className="eyebrow">Broker history</p>
            <h3>Orders and trades</h3>
            <div className="orders-strategy-summary" aria-label="Current strategy and timeframe setup">
              {setupQuery.isLoading ? (
                <span>Loading current pair setup…</span>
              ) : setupQuery.isError ? (
                <span role="alert">
                  {setupQuery.error instanceof Error
                    ? setupQuery.error.message
                    : 'Current strategy and timeframe setup could not be loaded.'}
                </span>
              ) : (
                <>
                  <span><strong>Configured pairs</strong> {configuredPairKeys.length}</span>
                  <span><strong>Strategies</strong> {configuredStrategyNames.join(', ') || 'None configured'}</span>
                  <span><strong>Timeframes</strong> {configuredTimeframes.join(', ') || 'None configured'}</span>
                  <span className="orders-strategy-note">Values show the current setup, not a trade-time snapshot.</span>
                </>
              )}
            </div>
          </div>
          <div className="orders-filters">
            <label>
              <span>Status</span>
              <select value={status} onChange={(event) => setStatus(event.target.value as OrderHistoryStatus)}>
                <option value="all">All statuses</option>
                <option value="open">Open trades</option>
                <option value="closed">Closed trades</option>
                <option value="profitable">Profitable trades</option>
                <option value="losing">Losing trades</option>
                <option value="filled">Filled orders</option>
                <option value="pending">Pending orders</option>
                <option value="cancelled">Cancelled</option>
                <option value="rejected">Rejected</option>
              </select>
            </label>
            <label>
              <span>Show</span>
              <select value={limit} onChange={(event) => setLimit(Number(event.target.value))}>
                <option value={25}>25 rows</option>
                <option value={50}>50 rows</option>
                <option value={100}>100 rows</option>
                <option value={250}>250 rows</option>
              </select>
            </label>
          </div>
        </div>

        {ordersQuery.isLoading && <p className="orders-message">Loading live OANDA order history…</p>}
        {ordersQuery.isError && (
          <p className="orders-message orders-error" role="alert">
            {ordersQuery.error instanceof Error ? ordersQuery.error.message : 'Unable to load live OANDA order history.'}
          </p>
        )}
        {!ordersQuery.isLoading && !ordersQuery.isError && orders.length === 0 && (
          <p className="orders-message">No OANDA orders or trades match this filter.</p>
        )}
        {orders.length > 0 && (
          <>
            <p className="orders-result-count">Showing {orders.length} of {ordersQuery.data?.total ?? orders.length} matching records fetched from OANDA</p>
            <div className="position-table-scroll">
              <table className="positions-table orders-history-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Symbol</th>
                    <th>Strategy</th>
                    <th>Timeframe</th>
                    <th>Side</th>
                    <th>Volume</th>
                    <th>Status</th>
                    <th>Created</th>
                    <th>P/L</th>
                    <th>Risk</th>
                  </tr>
                </thead>
                <tbody>
                  {orders.map((order) => (
                    <tr key={order.transactionId ?? `${order.source}-${order.id}`}>
                      <td className="orders-id-cell" title={order.reason ?? undefined}>{order.id || '—'}</td>
                      <td>
                        {order.symbol
                          ? <button className="orders-symbol-link" type="button" onClick={() => selectOrderSymbol(order.symbol)} aria-label={`Show ${order.symbol} on chart`}>{order.symbol}</button>
                          : '—'}
                      </td>
                      <td className="orders-strategy-cell">
                        {setupQuery.isLoading
                          ? 'Loading…'
                          : setupQuery.isError
                            ? 'Unavailable'
                            : pairStrategies[pairConfigKey(order.symbol)] || 'Not configured'}
                      </td>
                      <td className="orders-timeframe-cell">
                        {setupQuery.isLoading
                          ? 'Loading…'
                          : setupQuery.isError
                            ? 'Unavailable'
                            : displayPairTimeframe(pairTimeframes[pairConfigKey(order.symbol)])}
                      </td>
                      <td className={order.side === 'BUY' ? 'order-side-buy' : 'order-side-sell'}>{order.side}</td>
                      <td>{Number(order.volume).toLocaleString()}</td>
                      <td>
                        <span className={`order-status-badge status-${order.status.toLowerCase()}`}>{order.status}</span>
                        <span className="orders-status-reason">{orderStatusDescription(order)}</span>
                      </td>
                      <td>{order.createdAt ? new Date(order.createdAt).toLocaleString() : '—'}</td>
                      <td className={`order-pnl ${order.pnl === null ? 'neutral' : Number(order.pnl) > 0 ? 'positive' : Number(order.pnl) < 0 ? 'negative' : 'neutral'}`}>
                        {formatPnl(order.pnl, order.pnlCurrency)}
                      </td>
                      <td>{order.risk}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
    </>
  )
}
