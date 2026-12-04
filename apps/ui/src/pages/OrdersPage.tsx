import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { getBrokerPositions, getOrders, getOrdersChart, getRiskConfig, getSetupStatus, type OrderHistoryStatus } from '../api/mockApi'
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

function formatCurrency(value: number, currency: string) {
  return new Intl.NumberFormat(undefined, {
    style: 'currency',
    currency,
    currencyDisplay: 'code',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value)
}

function formatTradeDuration(milliseconds: number | null) {
  if (milliseconds === null) return '—'
  const totalMinutes = Math.round(milliseconds / 60_000)
  const hours = Math.floor(totalMinutes / 60)
  const minutes = totalMinutes % 60
  return `${hours}h ${minutes}m`
}

function tradeDurationMs(openedAt: string | null, closedAt: string | null, now?: number) {
  const opened = openedAt ? Date.parse(openedAt) : Number.NaN
  const ended = closedAt ? Date.parse(closedAt) : (now ?? Number.NaN)
  return Number.isFinite(opened) && Number.isFinite(ended) && ended >= opened ? ended - opened : null
}

export function OrdersPage() {
  const [status, setStatus] = useState<OrderHistoryStatus>('all')
  const [limit, setLimit] = useState(50)
  const [chartOpen, setChartOpen] = useState(false)
  const [now, setNow] = useState(() => Date.now())
  const chartDetailsRef = useRef<HTMLDetailsElement>(null)
  const chartSectionRef = useRef<HTMLElement>(null)
  const ordersQuery = useQuery({
    queryKey: ['orders', status, limit],
    queryFn: () => getOrders(status, limit),
    refetchInterval: 15_000,
    retry: false,
  })
  const positionsQuery = useQuery({
    queryKey: ['orders-trade-performance'],
    queryFn: getBrokerPositions,
    refetchInterval: 15_000,
    retry: false,
  })
  const openTrades = positionsQuery.data?.open ?? []
  useEffect(() => {
    if (openTrades.length === 0) return
    const interval = window.setInterval(() => setNow(Date.now()), 30_000)
    return () => window.clearInterval(interval)
  }, [openTrades.length])
  const availablePairs = useUiStore((state) => state.selectedInstruments)
  const [selectedPair, setSelectedPair] = useState(availablePairs[0] ?? '')
  const pair = selectedPair || availablePairs[0] || ''
  const setupQuery = useQuery({ queryKey: ['setup-status'], queryFn: getSetupStatus })
  const riskConfigQuery = useQuery({
    queryKey: ['orders-chart-risk-config', pair],
    queryFn: () => getRiskConfig(pair),
    enabled: Boolean(pair),
    retry: false,
  })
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
    ?? (riskConfigQuery.data?.globalSignalEnabled
      ? riskConfigQuery.data.globalSignalPrimaryTimeframe
      : chartTimeframeFromStrategy(setupQuery.data?.pairTimeframes[pairKey], 'M15'))
  const [countMultiplier, setCountMultiplier] = useState(1)
  const chartQuery = useQuery({
    queryKey: ['orders-chart', pair, timeframe, countMultiplier],
    queryFn: () => getOrdersChart(pair, timeframe, chartCandleCount(countMultiplier)),
    refetchInterval: 30000,
    enabled: chartOpen
      && !setupQuery.isLoading
      && !riskConfigQuery.isLoading
      && !riskConfigQuery.isError
      && Boolean(pair),
  })
  const orders = ordersQuery.data?.orders ?? []
  const closedTrades = positionsQuery.data?.closed ?? []
  const tradeById = new Map([...openTrades, ...closedTrades].map((trade) => [trade.id, trade]))
  const accountCurrency = positionsQuery.data?.accountCurrency ?? 'USD'
  const tradeStats = (() => {
    const pairTotals = new Map<string, {
      pnl: number
      pnlCount: number
      units: number
      durationTotal: number
      durationCount: number
    }>()
    let realizedPnl = 0
    let financing = 0
    let wins = 0
    let losses = 0
    let breakeven = 0
    let scoredTrades = 0
    let durationTotal = 0
    let durationCount = 0

    for (const trade of closedTrades) {
      const symbol = trade.symbol || 'Unknown'
      const pair = pairTotals.get(symbol) ?? { pnl: 0, pnlCount: 0, units: 0, durationTotal: 0, durationCount: 0 }
      pairTotals.set(symbol, pair)
      const pnl = trade.pnl.trim() ? Number(trade.pnl) : Number.NaN
      if (Number.isFinite(pnl)) {
        realizedPnl += pnl
        scoredTrades += 1
        pair.pnl += pnl
        pair.pnlCount += 1
        if (pnl > 0) wins += 1
        else if (pnl < 0) losses += 1
        else breakeven += 1
      }

      const units = trade.units.trim() ? Number(trade.units) : Number.NaN
      if (Number.isFinite(units)) pair.units += Math.abs(units)

      const tradeFinancing = trade.financing?.trim() ? Number(trade.financing) : Number.NaN
      if (Number.isFinite(tradeFinancing)) financing += tradeFinancing

      const duration = tradeDurationMs(trade.openedAt, trade.closedAt, now)
      if (duration !== null && duration > 0) {
        durationTotal += duration
        durationCount += 1
        pair.durationTotal += duration
        pair.durationCount += 1
      }
    }

    return {
      realizedPnl,
      financing,
      wins,
      losses,
      breakeven,
      scoredTrades,
      winRate: scoredTrades ? (wins / scoredTrades) * 100 : 0,
      averageDuration: durationCount ? durationTotal / durationCount : null,
      pairs: [...pairTotals.entries()]
        .filter(([, pair]) => pair.pnlCount > 0)
        .map(([symbol, pair]) => ({ symbol, pnl: pair.pnl, units: pair.units }))
        .sort((left, right) => Math.abs(right.pnl) - Math.abs(left.pnl)),
      durationPairs: [...pairTotals.entries()]
        .filter(([, pair]) => pair.durationCount > 0)
        .map(([symbol, pair]) => ({ symbol, averageDuration: pair.durationTotal / pair.durationCount }))
        .sort((left, right) => right.averageDuration - left.averageDuration),
    }
  })()
  const maxPairPnl = Math.max(1, ...tradeStats.pairs.map((item) => Math.abs(item.pnl)))
  const maxPairDuration = Math.max(1, ...tradeStats.durationPairs.map((item) => item.averageDuration))
  const scoredTradeCount = tradeStats.scoredTrades
  const winShare = scoredTradeCount ? (tradeStats.wins / scoredTradeCount) * 100 : 0
  const lossShare = scoredTradeCount ? (tradeStats.losses / scoredTradeCount) * 100 : 0
  const breakEvenShare = scoredTradeCount ? (tradeStats.breakeven / scoredTradeCount) * 100 : 0
  const selectOrderSymbol = (symbol: string) => {
    const normalizedPair = symbol.trim().toUpperCase().replace(/_/g, '/')
    if (!normalizedPair) return
    setSelectedPair(normalizedPair)
    setTimeframeOverride(null)
    if (chartDetailsRef.current) chartDetailsRef.current.open = true
    chartSectionRef.current?.scrollIntoView({
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
      block: 'start',
    })
  }

  const formatPnl = (value: string | null, currency: string) => {
    if (value === null) return '—'
    const amount = Number(value)
    if (!Number.isFinite(amount)) return '—'
    return formatCurrency(amount, currency)
  }

  return (
    <>
      <header className="topbar">
        <div>
          <p className="eyebrow">Trading record</p>
          <h2>Trade performance</h2>
          <p className="orders-source-note">Closed-trade results and live broker history · refreshed every 15 seconds</p>
        </div>
      </header>

      <section className="trade-analytics" aria-labelledby="trade-analytics-title">
        <div className="trade-analytics-heading">
          <div>
            <p className="eyebrow">Flight data</p>
            <h3 id="trade-analytics-title">Closed-trade overview</h3>
          </div>
          {positionsQuery.data && (
            <span className="trade-data-note">
              Latest {closedTrades.length} of up to 500 closed trades
            </span>
          )}
        </div>

        {positionsQuery.isLoading && <p className="orders-message">Loading closed-trade performance…</p>}
        {positionsQuery.isError && (
          <p className="orders-message orders-error" role="alert">
            {positionsQuery.error instanceof Error
              ? positionsQuery.error.message
              : 'Unable to load closed-trade performance from the broker.'}
          </p>
        )}
        {!positionsQuery.isLoading && !positionsQuery.isError && closedTrades.length === 0 && (
          <p className="orders-message">No closed trades are available yet. Performance charts will appear after a trade closes.</p>
        )}
        {!positionsQuery.isLoading && !positionsQuery.isError && closedTrades.length > 0 && (
          <>
            <div className="trade-stat-strip" aria-label="Closed-trade statistics">
              <div className="trade-stat">
                <span>Realized P/L</span>
                <strong className={tradeStats.realizedPnl > 0 ? 'positive' : tradeStats.realizedPnl < 0 ? 'negative' : ''}>
                  {scoredTradeCount ? formatCurrency(tradeStats.realizedPnl, accountCurrency) : '—'}
                </strong>
              </div>
              <div className="trade-stat">
                <span>Closed trades</span>
                <strong>{closedTrades.length}</strong>
              </div>
              <div className="trade-stat">
                <span>Win rate</span>
                <strong>{scoredTradeCount ? `${tradeStats.winRate.toFixed(1)}%` : '—'}</strong>
              </div>
              <div className="trade-stat">
                <span>Average duration</span>
                <strong>{formatTradeDuration(tradeStats.averageDuration)}</strong>
              </div>
              <div className="trade-stat">
                <span>Financing</span>
                <strong className={tradeStats.financing > 0 ? 'positive' : tradeStats.financing < 0 ? 'negative' : ''}>
                  {formatCurrency(tradeStats.financing, accountCurrency)}
                </strong>
              </div>
            </div>

            <div className="trade-analysis-grid">
              <div className="trade-primary-analysis">
                <section className="trade-pair-analysis" aria-labelledby="trade-pair-title">
                  <div className="trade-chart-heading">
                    <div>
                      <h4 id="trade-pair-title">Realized P/L by pair</h4>
                      <p>Closed positions · strongest net results first</p>
                    </div>
                    <span className="trade-chart-unit">{accountCurrency}</span>
                  </div>
                  {tradeStats.pairs.length ? (
                    <div
                      className="trade-pair-chart"
                      role="img"
                      aria-label={`Realized profit and loss by pair: ${tradeStats.pairs.map(({ symbol, pnl, units }) => `${symbol}, ${formatCurrency(pnl, accountCurrency)}, ${units.toLocaleString()} units`).join('; ')}`}
                    >
                      {tradeStats.pairs.map(({ symbol, pnl, units }) => (
                        <div className="trade-pair-row" key={symbol}>
                          <span className="trade-pair-name">
                            <span className="trade-pair-symbol">{symbol}</span>
                            <span className="trade-pair-volume" title={`${units.toLocaleString(undefined, { maximumFractionDigits: 2 })} total units traded`}>
                              {units.toLocaleString(undefined, { maximumFractionDigits: 2 })} units
                            </span>
                          </span>
                          <div className="trade-pair-track" aria-hidden="true">
                            {pnl !== 0 && (
                              <span className={`trade-pair-bar ${pnl > 0 ? 'positive' : 'negative'}`} style={{ width: `${(Math.abs(pnl) / maxPairPnl) * 50}%` }} />
                            )}
                          </div>
                          <span className={`trade-pair-value ${pnl > 0 ? 'positive' : pnl < 0 ? 'negative' : ''}`}>
                            {formatCurrency(pnl, accountCurrency)}
                          </span>
                        </div>
                      ))}
                      <div className="trade-pair-axis" aria-hidden="true">
                        <span />
                        <div><span>Loss</span><span>0</span><span>Profit</span></div>
                        <span />
                      </div>
                    </div>
                  ) : (
                    <p className="trade-chart-empty">No valid realized P/L values are available.</p>
                  )}
                </section>

                <section className="trade-duration-analysis" aria-labelledby="trade-duration-title">
                  <div className="trade-chart-heading">
                    <div>
                      <h4 id="trade-duration-title">Average duration by pair</h4>
                      <p>Closed positions · longest average hold first</p>
                    </div>
                  </div>
                  {tradeStats.durationPairs.length ? (
                    <div className="trade-duration-chart" role="img" aria-label={`Average trade duration by pair: ${tradeStats.durationPairs.map(({ symbol, averageDuration }) => `${symbol}, ${formatTradeDuration(averageDuration)}`).join('; ')}`}>
                      {tradeStats.durationPairs.map(({ symbol, averageDuration }) => (
                        <div className="trade-duration-row" key={symbol}>
                          <span className="trade-duration-pair">{symbol}</span>
                          <div className="trade-duration-track" aria-hidden="true">
                            <span style={{ width: `${(averageDuration / maxPairDuration) * 100}%` }} />
                          </div>
                          <span className="trade-duration-value">{formatTradeDuration(averageDuration)}</span>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="trade-chart-empty">Trade open and close times are not available for comparison.</p>
                  )}
                </section>
              </div>

              <section className="trade-outcome-analysis" aria-labelledby="trade-outcome-title">
                <div className="trade-chart-heading">
                  <div>
                    <h4 id="trade-outcome-title">Trade outcomes</h4>
                    <p>Win rate across scored closed trades</p>
                  </div>
                </div>
                <div className="trade-outcome-content">
                  <div
                    className="trade-outcome-ring"
                    role="img"
                    aria-label={`${tradeStats.wins} wins, ${tradeStats.losses} losses, ${tradeStats.breakeven} breakeven`}
                    style={{
                      background: scoredTradeCount
                        ? `conic-gradient(var(--terminal-positive) 0 ${winShare}%, var(--terminal-negative) ${winShare}% ${winShare + lossShare}%, var(--terminal-line) ${winShare + lossShare}% 100%)`
                        : 'var(--terminal-line)',
                    }}
                  >
                    <span><strong>{scoredTradeCount ? `${tradeStats.winRate.toFixed(0)}%` : '—'}</strong><small>win rate</small></span>
                  </div>
                  <ul className="trade-outcome-legend">
                    <li><i className="win" /><span>Wins</span><strong>{tradeStats.wins}</strong></li>
                    <li><i className="loss" /><span>Losses</span><strong>{tradeStats.losses}</strong></li>
                    <li><i className="flat" /><span>Breakeven</span><strong>{tradeStats.breakeven}</strong></li>
                  </ul>
                </div>
                {breakEvenShare > 0 && <span className="trade-outcome-note">{breakEvenShare.toFixed(1)}% of trades closed flat</span>}
              </section>
            </div>
          </>
        )}
      </section>

      <section className="panel page-panel orders-chart-panel" ref={chartSectionRef}>
        <details className="market-context-details" ref={chartDetailsRef} onToggle={(event) => setChartOpen(event.currentTarget.open)}>
          <summary className="panel-header compact market-context-summary">
            <div><p className="eyebrow">Chart</p><h3>Signals and trade map</h3></div>
          </summary>
          <div className="market-context-content">
            <div className="chart-controls">
              <select aria-label="Chart pair" value={pair} onChange={(event) => {
                setSelectedPair(event.target.value)
                setTimeframeOverride(null)
              }}>
                {pair && !availablePairs.includes(pair) && <option value={pair}>{pair}</option>}
                {availablePairs.length
                  ? availablePairs.map((item) => <option key={item} value={item}>{item}</option>)
                  : !pair && <option value="" disabled>No configured pairs</option>}
              </select>
              <ChartDataControls timeframe={timeframe} countMultiplier={countMultiplier} onTimeframeChange={setTimeframeOverride} onCountMultiplierChange={setCountMultiplier} />
            </div>
            {!pair && <p className="orders-source-note">No trading pairs are configured. Add at least one pair in Setup to view market data.</p>}
            {riskConfigQuery.isError && <p role="alert">Global Signal settings are unavailable, so the chart timeframe cannot be selected reliably.</p>}
            {chartQuery.isLoading && !riskConfigQuery.isError && <p>Loading broker candles and signal markers…</p>}
            {chartQuery.isError && <p role="alert">{chartQuery.error instanceof Error ? chartQuery.error.message : 'Chart data unavailable from the broker API.'}</p>}
            {chartQuery.data && <ForexChart data={chartQuery.data} />}
          </div>
        </details>
      </section>

      <section className="panel page-panel">
        <details className="orders-history-details">
          <summary className="panel-header compact orders-history-summary">
            <div><p className="eyebrow">Broker history</p><h3>Orders and trades</h3></div>
            <span className="orders-summary-count">
              {ordersQuery.data ? `${ordersQuery.data.total} matching records` : 'Live OANDA records'}
            </span>
          </summary>
          <div className="orders-history-content">
            <div className="orders-panel-header">
              <div className="orders-heading-copy">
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
                      <span className="orders-strategy-note">The setup summary is current; each order’s entry signal and timeframe below are recorded at trade time when available.</span>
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
                        <th>Entry signal</th>
                        <th>Signal timeframe</th>
                        <th>Side</th>
                        <th>Volume</th>
                        <th>Status</th>
                        <th>Created</th>
                        <th>Duration</th>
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
                          <td className="orders-strategy-cell">{order.entrySignalSource ?? 'Not recorded'}</td>
                          <td className="orders-timeframe-cell">
                            {order.entrySignalTimeframe
                              ? chartTimeframeFromStrategy(order.entrySignalTimeframe, order.entrySignalTimeframe)
                              : 'Not recorded'}
                          </td>
                          <td className={order.side === 'BUY' ? 'order-side-buy' : 'order-side-sell'}>{order.side}</td>
                          <td>{Number(order.volume).toLocaleString()}</td>
                          <td>
                            <span className={`order-status-badge status-${order.status.toLowerCase()}`}>{order.status}</span>
                            <span className="orders-status-reason">{orderStatusDescription(order)}</span>
                          </td>
                          <td>{order.createdAt ? new Date(order.createdAt).toLocaleString() : '—'}</td>
                          <td className="orders-duration-cell">
                            {order.source !== 'trade'
                              ? '—'
                              : positionsQuery.isError
                                ? 'Unavailable'
                                : (() => {
                                  const trade = tradeById.get(order.id)
                                  return trade
                                    ? formatTradeDuration(tradeDurationMs(trade.openedAt, trade.closedAt, trade.status === 'open' ? now : undefined))
                                    : '—'
                                })()}
                          </td>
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
          </div>
        </details>
      </section>
    </>
  )
}
