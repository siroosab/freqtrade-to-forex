import { useQueries, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { getBrokerPositions, getMarketQuote, getMarketStatus, getOrdersChart } from '../api/mockApi'
import type { LiveQuote, MarketStatus } from '../api/mockApi'
import { ForexChart } from '../components/ForexChart'
import { useUiStore } from '../store/useUiStore'
import type { ForexChartData } from '../components/ForexChart'

const MAX_NORMAL_SPREAD_PIPS = 3
const STALE_QUOTE_AFTER_MS = 5 * 60_000

function getSpreadPips(quote: LiveQuote | undefined, pair: string): number | null {
  if (!quote) return null
  const bid = Number(quote.bid)
  const ask = Number(quote.ask)
  const pipSize = Number(quote.pipSize) || (pair.endsWith('JPY') ? 0.01 : 0.0001)
  if (!Number.isFinite(bid) || !Number.isFinite(ask) || ask < bid || pipSize <= 0) return null
  return (ask - bid) / pipSize
}

function getDailyChange(chart: ForexChartData | undefined): number | null {
  const candles = chart?.candles
  if (!candles || candles.length < 2) return null
  const previousClose = candles[candles.length - 2].close
  const latestClose = candles[candles.length - 1].close
  if (!Number.isFinite(previousClose) || previousClose <= 0 || !Number.isFinite(latestClose)) return null
  return ((latestClose - previousClose) / previousClose) * 100
}

function formatPrice(quote: LiveQuote, pair: string) {
  const bid = Number(quote.bid)
  const ask = Number(quote.ask)
  if (!Number.isFinite(bid) || !Number.isFinite(ask)) return '—'
  return ((bid + ask) / 2).toFixed(quote.displayPrecision ?? (pair.endsWith('JPY') ? 3 : 5))
}

function formatQuoteTime(value: string | undefined) {
  if (!value) return 'Time unavailable'
  const timestamp = Date.parse(value)
  if (!Number.isFinite(timestamp)) return 'Time unavailable'
  return new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(timestamp)
}

function formatVolume(volume: number | null) {
  if (volume === null || !Number.isFinite(volume)) return '—'
  if (volume >= 1_000_000) return `${(volume / 1_000_000).toFixed(volume >= 10_000_000 ? 0 : 1)}M`
  if (volume >= 1_000) return `${(volume / 1_000).toFixed(volume >= 100_000 ? 0 : 1)}K`
  return String(Math.round(volume))
}

function getLatestVolume(chart: ForexChartData | undefined): number | null {
  const volumes = chart?.candles.map((candle) => candle.volume).filter((volume): volume is number => typeof volume === 'number' && Number.isFinite(volume) && volume > 0) ?? []
  return volumes.length ? volumes[volumes.length - 1] : null
}

function getQuoteIsStale(quote: LiveQuote | undefined) {
  if (!quote) return false
  const timestamp = Date.parse(quote.time)
  return !Number.isFinite(timestamp) || Date.now() - timestamp > STALE_QUOTE_AFTER_MS
}

function MiniTrend({ chart, pair }: { chart: ForexChartData | undefined; pair: string }) {
  const closes = chart?.candles.map((candle) => candle.close).filter(Number.isFinite) ?? []
  if (closes.length < 2) {
    return <span className="market-mini-empty" aria-label={`No daily chart data for ${pair}`}>—</span>
  }

  const min = Math.min(...closes)
  const max = Math.max(...closes)
  const range = Math.max(max - min, Number.EPSILON)
  const points = closes
    .map((close, index) => `${(index / (closes.length - 1)) * 100},${28 - ((close - min) / range) * 24}`)
    .join(' ')
  const tone = closes[closes.length - 1] >= closes[0] ? 'positive' : 'negative'

  return (
    <svg className={`market-mini-chart ${tone}`} viewBox="0 0 100 32" role="img" aria-label={`${pair} daily price trend`}>
      <polyline points={points} />
    </svg>
  )
}

function MarketVolatilityTrack({ chart, quote, pair }: {
  chart: ForexChartData | undefined
  quote: LiveQuote | undefined
  pair: string
}) {
  const candles = chart?.candles.slice(-7) ?? []
  const high = candles.length ? Math.max(...candles.map((candle) => candle.high)) : Number.NaN
  const low = candles.length ? Math.min(...candles.map((candle) => candle.low)) : Number.NaN
  const currentPrice = quote ? (Number(quote.bid) + Number(quote.ask)) / 2 : Number.NaN
  const range = high - low
  const positionPercent = Number.isFinite(currentPrice) && Number.isFinite(low) && Number.isFinite(high) && range > 0
    ? ((currentPrice - low) / range) * 100
    : Number.NaN
  const markerPosition = Number.isFinite(positionPercent) ? Math.min(100, Math.max(0, positionPercent)) : 0
  const precision = quote?.displayPrecision ?? (pair.endsWith('/JPY') ? 3 : 5)
  const hasRange = candles.length > 0 && Number.isFinite(high) && Number.isFinite(low) && low > 0
  const pricePosition = Number.isFinite(positionPercent)
    ? positionPercent < 0
      ? 'Below 7-day low'
      : positionPercent > 100
        ? 'Above 7-day high'
        : 'Inside 7-day range'
    : 'Price/range unavailable'

  if (!hasRange) {
    return <span className="market-mini-empty">7-day range unavailable</span>
  }

  return (
    <div
      className="volatility-range-visual market-volatility-range"
      role="meter"
      aria-label={`${pair} current price relative to its seven-day high and low`}
      aria-valuemin={low}
      aria-valuemax={high}
      aria-valuenow={Number.isFinite(currentPrice) ? Math.min(high, Math.max(low, currentPrice)) : undefined}
      aria-valuetext={`${Number.isFinite(currentPrice) ? currentPrice.toFixed(precision) : 'Price unavailable'}; ${pricePosition}`}
    >
      <strong className="volatility-range-price" style={{ left: `${Math.min(92, Math.max(8, markerPosition))}%` }}>
        {Number.isFinite(currentPrice) ? currentPrice.toFixed(precision) : 'Price unavailable'}
      </strong>
      <div className="volatility-range-track">
        <span className="volatility-range-midpoint" />
        {Number.isFinite(currentPrice) && <span className="volatility-range-marker" style={{ left: `${markerPosition}%` }} />}
      </div>
      <div className="volatility-range-labels">
        <span>7-day low · {low.toFixed(precision)}</span>
        <span>7-day high · {high.toFixed(precision)}</span>
      </div>
      <small className={`volatility-range-status ${positionPercent < 0 || positionPercent > 100 ? 'outside' : ''}`}>
        {pricePosition}
      </small>
    </div>
  )
}

function marketStatusLabel(status: MarketStatus | undefined) {
  if (status?.isOpen === true) return { label: 'Market open', tone: 'positive' }
  if (status?.isOpen === false) return { label: 'Market closed', tone: 'neutral' }
  return { label: 'Status unavailable', tone: 'neutral' }
}

export function MarketPage() {
  const navigate = useNavigate()
  const selectedInstruments = useUiStore((state) => state.selectedInstruments)
  const [expandedPair, setExpandedPair] = useState<string | null>(null)
  const [watchlistExpanded, setWatchlistExpanded] = useState(true)

  const quoteQueries = useQueries({
    queries: selectedInstruments.map((pair) => ({
      queryKey: ['market-live-quote', pair],
      queryFn: () => getMarketQuote(pair),
      refetchInterval: 10_000,
      retry: false,
    })),
  })
  const miniChartQueries = useQueries({
    queries: selectedInstruments.map((pair) => ({
      queryKey: ['market-mini-chart', pair],
      queryFn: () => getOrdersChart(pair, 'D', 10),
      staleTime: 300_000,
      refetchInterval: 300_000,
      retry: false,
    })),
  })
  const statusQuery = useQuery({
    queryKey: ['market-status'],
    queryFn: getMarketStatus,
    refetchInterval: 60_000,
    retry: false,
  })
  const positionsQuery = useQuery({
    queryKey: ['broker-positions'],
    queryFn: getBrokerPositions,
    refetchInterval: 15_000,
    retry: false,
  })
  const selectedChartQuery = useQuery({
    queryKey: ['market-expanded-chart', expandedPair],
    queryFn: () => getOrdersChart(expandedPair ?? '', 'D', 30),
    enabled: Boolean(expandedPair),
    refetchInterval: 300_000,
    retry: false,
  })

  const quotes = quoteQueries.map((query) => query.data)
  const spreads = selectedInstruments.map((pair, index) => getSpreadPips(quotes[index], pair))
  const validSpreads = spreads.filter((spread): spread is number => spread !== null)
  const activePairs = quotes.filter((quote) => quote?.tradeable).length
  const watchlistRows = selectedInstruments
    .map((pair, index) => ({ pair, index, volume: getLatestVolume(miniChartQueries[index]?.data) }))
    .sort((left, right) => (right.volume ?? -1) - (left.volume ?? -1) || left.pair.localeCompare(right.pair))
  const lowestSpread = validSpreads.length ? Math.min(...validSpreads) : null
  const dailyChanges = miniChartQueries.map((query) => getDailyChange(query.data))
  const largestMoveIndex = dailyChanges.reduce<number | null>((bestIndex, change, index, values) => (
    change !== null && (bestIndex === null || Math.abs(change) > Math.abs(values[bestIndex] ?? 0))
      ? index
      : bestIndex
  ), null)
  const largestMove = largestMoveIndex === null ? null : dailyChanges[largestMoveIndex]
  const warningCount = quoteQueries.filter((query, index) => (
    query.isError
    || getQuoteIsStale(query.data)
    || (spreads[index] !== null && spreads[index] > MAX_NORMAL_SPREAD_PIPS)
  )).length
  const marketStatus = marketStatusLabel(statusQuery.data)
  const openPositions = positionsQuery.data?.open ?? []
  const accountCurrency = positionsQuery.data?.accountCurrency ?? 'USD'

  return (
    <>
      <header className="topbar">
        <div>
          <p className="eyebrow">🌍 FX MARKET · LIVE DATA</p>
          <h2>Market overview</h2>
          <p className="market-source-note">Broker quotes and timestamps · daily candle trends · automatically refreshed</p>
        </div>
        <span className={`pill ${marketStatus.tone}`}>{marketStatus.label}</span>
      </header>

      <section className="market-summary-grid" aria-label="Market summary">
        <article className="market-summary-card market-summary-card--cyan">
          <span>🌐 Active pairs</span>
          <strong>{quoteQueries.some((query) => query.data || query.isError) ? `${activePairs} / ${selectedInstruments.length}` : '—'}</strong>
          <small>Based on broker tradeability</small>
        </article>
        <article className="market-summary-card market-summary-card--green">
          <span>💧 Lowest spread</span>
          <strong>{lowestSpread === null ? '—' : `${lowestSpread.toFixed(1)} pip`}</strong>
          <small>Across pairs with live quotes</small>
        </article>
        <article className="market-summary-card market-summary-card--violet">
          <span>📈 Largest daily move</span>
          <strong className={largestMove === null ? '' : largestMove >= 0 ? 'positive' : 'negative'}>
            {largestMove === null || largestMoveIndex === null
              ? '—'
              : `${selectedInstruments[largestMoveIndex]} · ${largestMove >= 0 ? '+' : ''}${largestMove.toFixed(2)}%`}
          </strong>
          <small>Calculated from the latest two daily candles</small>
        </article>
        <article className="market-summary-card market-summary-card--amber">
          <span>⚠️ Pairs needing attention</span>
          <strong>{selectedInstruments.length ? warningCount : '—'}</strong>
          <small>Spread above 3 pips, stale quote, or unavailable data</small>
        </article>
      </section>

      <section className="panel page-panel market-watch-panel">
        <div className="panel-header compact market-panel-heading">
          <div>
            <p className="eyebrow">⭐ YOUR WATCHLIST</p>
            <h3>Pairs selected in Setup</h3>
            <p className="market-section-note">Mid-price, volume, daily change, and trend · Watchlist sorted by latest volume</p>
          </div>
          <button
            className="secondary-action market-expand-button"
            type="button"
            aria-expanded={watchlistExpanded}
            onClick={() => setWatchlistExpanded((expanded) => !expanded)}
          >
            {watchlistExpanded ? 'Collapse watchlist' : `Show ${selectedInstruments.length} pairs`}
          </button>
        </div>

        {watchlistExpanded && (
          <div className="market-table-wrap">
            {selectedInstruments.length === 0 ? (
              <div className="market-empty-state">
                <span>🧭</span>
                <strong>No pairs selected yet</strong>
                <p>Select currency pairs in Setup to see their live market data here.</p>
                <button className="secondary-action" type="button" onClick={() => navigate('/setup')}>Go to Setup</button>
              </div>
            ) : (
              <>
                <div className="market-table-heading" aria-hidden="true">
                  <span>Pair</span><span>Price</span><span>Daily change</span><span>Volume</span><span>Spread</span><span>Trend &amp; 7-day range</span><span>Status</span><span>Updated</span><span>Chart</span>
                </div>
                <div className="market-watchlist">
                  {watchlistRows.map(({ pair, index, volume }) => {
                    const quote = quotes[index]
                    const quoteQuery = quoteQueries[index]
                    const chartQuery = miniChartQueries[index]
                    const spread = spreads[index]
                    const dailyChange = dailyChanges[index]
                    const stale = getQuoteIsStale(quote)
                    const spreadWarning = spread !== null && spread > MAX_NORMAL_SPREAD_PIPS
                    const pairStatus = quote
                      ? quote.tradeable
                        ? { label: 'Tradeable', tone: 'positive' }
                        : { label: 'Not tradeable', tone: 'neutral' }
                      : { label: quoteQuery.isLoading ? 'Loading' : 'Unavailable', tone: 'neutral' }

                    return (
                      <article className="market-watch-row" key={pair}>
                        <div className="market-pair-cell">
                          <strong>{pair}</strong>
                          <span>{quote?.displayName ?? 'OANDA'}</span>
                        </div>
                        <div className="market-value-cell">
                          <span className="market-mobile-label">Price</span>
                          <strong>{quote ? formatPrice(quote, pair) : '—'}</strong>
                        </div>
                        <div className={`market-value-cell ${dailyChange === null ? '' : dailyChange >= 0 ? 'positive' : 'negative'}`}>
                          <span className="market-mobile-label">Daily change</span>
                          <strong>{dailyChange === null ? '—' : `${dailyChange >= 0 ? '+' : ''}${dailyChange.toFixed(2)}%`}</strong>
                        </div>
                        <div className="market-value-cell market-volume-cell">
                          <span className="market-mobile-label">Volume</span>
                          <strong>{chartQuery.isLoading ? '⏳ Loading' : volume === null ? '—' : `${volume >= 100_000 ? '🔥' : '📊'} ${formatVolume(volume)}`}</strong>
                          <small>Latest daily tick volume</small>
                        </div>
                        <div className={`market-value-cell ${spreadWarning ? 'negative' : ''}`}>
                          <span className="market-mobile-label">Spread</span>
                          <strong>{spread === null ? '—' : `${spread.toFixed(1)} pip`}</strong>
                        </div>
                        <div className="market-trend-cell">
                          <span className="market-mobile-label">10-day trend · 7-day range</span>
                          {chartQuery.isError
                            ? <span className="market-mini-empty" title="Daily chart data unavailable">Unavailable</span>
                            : <>
                              <MiniTrend chart={chartQuery.data} pair={pair} />
                              <MarketVolatilityTrack chart={chartQuery.data} quote={quote} pair={pair} />
                            </>}
                        </div>
                        <div className="market-value-cell">
                          <span className="market-mobile-label">Status</span>
                          <span className={`pill ${pairStatus.tone}`}>{pairStatus.label}</span>
                          {(stale || spreadWarning || quoteQuery.isError) && (
                            <span className="market-warning-badges">
                              {stale && <span title="Quote is more than five minutes old">⏱️ Stale quote</span>}
                              {spreadWarning && <span title="Spread exceeds three pips">⚠️ High spread</span>}
                              {quoteQuery.isError && <span title="Live broker quote unavailable">⚠️ Data unavailable</span>}
                            </span>
                          )}
                        </div>
                        <div className={`market-updated-cell ${stale ? 'negative' : ''}`}>
                          <span className="market-mobile-label">Last updated</span>
                          {quote ? formatQuoteTime(quote.time) : quoteQuery.isError ? 'Data unavailable' : '—'}
                        </div>
                        <button
                          className="market-chart-button"
                          type="button"
                          aria-expanded={expandedPair === pair}
                          onClick={() => setExpandedPair((current) => current === pair ? null : pair)}
                        >
                          {expandedPair === pair ? 'Close chart' : '📊 Chart'}
                        </button>
                      </article>
                    )
                  })}
                </div>
              </>
            )}
          </div>
        )}
      </section>

      {expandedPair && (
        <section className="panel page-panel market-expanded-chart">
          <div className="panel-header compact market-panel-heading">
            <div>
              <p className="eyebrow">📈 DAILY CHART · {expandedPair}</p>
              <h3>Price history</h3>
            </div>
            <span className="pill neutral">Broker candles · D1</span>
          </div>
          {selectedChartQuery.isLoading && <p className="market-chart-message">Loading daily candles…</p>}
          {selectedChartQuery.isError && (
            <p className="market-chart-message negative" role="alert">
              {selectedChartQuery.error instanceof Error ? selectedChartQuery.error.message : 'Price history is unavailable.'}
            </p>
          )}
          {selectedChartQuery.data?.candles.length
            ? <ForexChart data={selectedChartQuery.data} large />
            : null}
        </section>
      )}

      <section className="panel page-panel market-positions-panel">
        <div className="panel-header compact market-panel-heading">
          <div>
            <p className="eyebrow">🧾 OPEN POSITIONS</p>
            <h3>Current trades</h3>
          </div>
          <span className="pill neutral">{positionsQuery.data ? `${openPositions.length} positions` : 'Account data'}</span>
        </div>
        {positionsQuery.isLoading && <p className="market-chart-message">Loading broker positions…</p>}
        {positionsQuery.isError && (
          <p className="market-chart-message negative" role="alert">
            {positionsQuery.error instanceof Error ? positionsQuery.error.message : 'Open position data is unavailable.'}
          </p>
        )}
        {positionsQuery.data && openPositions.length === 0 && (
          <div className="market-no-positions">✅ There are no open positions.</div>
        )}
        {openPositions.length > 0 && (
          <div className="market-open-trades">
            {openPositions.slice(0, 4).map((position) => {
              const pnl = Number(position.pnl)
              const pnlTone = !Number.isFinite(pnl) ? '' : pnl >= 0 ? 'positive' : 'negative'
              return (
                <article className="market-open-trade" key={position.id}>
                  <strong>{position.symbol.replace(/_/g, '/')}</strong>
                  <span className={position.side === 'BUY' ? 'positive' : 'negative'}>
                    {position.side === 'BUY' ? '🟢 Buy' : '🔴 Sell'}
                  </span>
                  <span>{position.units} units</span>
                  <span className={pnlTone}>{Number.isFinite(pnl) ? `${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} ${accountCurrency}` : 'P/L unavailable'}</span>
                </article>
              )
            })}
            {openPositions.length > 4 && <p className="market-section-note">And {openPositions.length - 4} more positions…</p>}
          </div>
        )}
      </section>
    </>
  )
}
