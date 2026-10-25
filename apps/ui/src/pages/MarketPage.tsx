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
  if (!value) return 'زمان نامشخص'
  const timestamp = Date.parse(value)
  if (!Number.isFinite(timestamp)) return 'زمان نامشخص'
  return new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(timestamp)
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

function marketStatusLabel(status: MarketStatus | undefined) {
  if (status?.isOpen === true) return { label: 'بازار باز', tone: 'positive' }
  if (status?.isOpen === false) return { label: 'بازار بسته', tone: 'neutral' }
  return { label: 'وضعیت نامشخص', tone: 'neutral' }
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
          <p className="eyebrow">🌍 بازار ارز · اطلاعات زنده</p>
          <h2>نمای کلی بازار</h2>
          <p className="market-source-note">قیمت و زمان از بروکر · روند از کندل‌های روزانه · به‌روزرسانی خودکار</p>
        </div>
        <span className={`pill ${marketStatus.tone}`}>{marketStatus.label}</span>
      </header>

      <section className="market-summary-grid" aria-label="Market summary">
        <article className="market-summary-card market-summary-card--cyan">
          <span>🌐 جفت‌های فعال</span>
          <strong>{quoteQueries.some((query) => query.data || query.isError) ? `${activePairs} / ${selectedInstruments.length}` : '—'}</strong>
          <small>بر اساس قابلیت معامله از بروکر</small>
        </article>
        <article className="market-summary-card market-summary-card--green">
          <span>💧 کمترین اسپرد</span>
          <strong>{lowestSpread === null ? '—' : `${lowestSpread.toFixed(1)} pip`}</strong>
          <small>بین جفت‌های دارای quote</small>
        </article>
        <article className="market-summary-card market-summary-card--violet">
          <span>📈 بیشترین نوسان روزانه</span>
          <strong className={largestMove === null ? '' : largestMove >= 0 ? 'positive' : 'negative'}>
            {largestMove === null || largestMoveIndex === null
              ? '—'
              : `${selectedInstruments[largestMoveIndex]} · ${largestMove >= 0 ? '+' : ''}${largestMove.toFixed(2)}%`}
          </strong>
          <small>محاسبه از دو کندل روزانهٔ اخیر</small>
        </article>
        <article className="market-summary-card market-summary-card--amber">
          <span>⚠️ جفت‌های نیازمند بررسی</span>
          <strong>{selectedInstruments.length ? warningCount : '—'}</strong>
          <small>اسپرد بالای ۳ pip، quote قدیمی یا دادهٔ ناموجود</small>
        </article>
      </section>

      <section className="panel page-panel market-watch-panel">
        <div className="panel-header compact market-panel-heading">
          <div>
            <p className="eyebrow">⭐ واچ‌لیست شما</p>
            <h3>جفت‌های انتخاب‌شده در Setup</h3>
            <p className="market-section-note">قیمت میانی، تغییر روزانه و روند بر اساس داده‌های واقعی بروکر</p>
          </div>
          <button
            className="secondary-action market-expand-button"
            type="button"
            aria-expanded={watchlistExpanded}
            onClick={() => setWatchlistExpanded((expanded) => !expanded)}
          >
            {watchlistExpanded ? 'جمع‌کردن فهرست' : `نمایش ${selectedInstruments.length} جفت`}
          </button>
        </div>

        {watchlistExpanded && (
          <div className="market-table-wrap">
            {selectedInstruments.length === 0 ? (
              <div className="market-empty-state">
                <span>🧭</span>
                <strong>هنوز جفتی انتخاب نشده است</strong>
                <p>از Setup جفت‌های ارزی موردنظرت را انتخاب کن تا داده‌های زنده اینجا نمایش داده شوند.</p>
                <button className="secondary-action" type="button" onClick={() => navigate('/setup')}>رفتن به Setup</button>
              </div>
            ) : (
              <>
                <div className="market-table-heading" aria-hidden="true">
                  <span>جفت ارز</span><span>قیمت</span><span>تغییر روزانه</span><span>اسپرد</span><span>روند ۱۰روزه</span><span>وضعیت</span><span>به‌روزرسانی</span><span>نمودار</span>
                </div>
                <div className="market-watchlist">
                  {selectedInstruments.map((pair, index) => {
                    const quote = quotes[index]
                    const quoteQuery = quoteQueries[index]
                    const chartQuery = miniChartQueries[index]
                    const spread = spreads[index]
                    const dailyChange = dailyChanges[index]
                    const stale = getQuoteIsStale(quote)
                    const spreadWarning = spread !== null && spread > MAX_NORMAL_SPREAD_PIPS
                    const pairStatus = quote
                      ? quote.tradeable
                        ? { label: 'قابل معامله', tone: 'positive' }
                        : { label: 'غیرقابل معامله', tone: 'neutral' }
                      : { label: quoteQuery.isLoading ? 'در حال دریافت' : 'ناموجود', tone: 'neutral' }

                    return (
                      <article className="market-watch-row" key={pair}>
                        <div className="market-pair-cell">
                          <strong>{pair}</strong>
                          <span>{quote?.displayName ?? 'OANDA'}</span>
                        </div>
                        <div className="market-value-cell">
                          <span className="market-mobile-label">قیمت</span>
                          <strong>{quote ? formatPrice(quote, pair) : '—'}</strong>
                        </div>
                        <div className={`market-value-cell ${dailyChange === null ? '' : dailyChange >= 0 ? 'positive' : 'negative'}`}>
                          <span className="market-mobile-label">تغییر روزانه</span>
                          <strong>{dailyChange === null ? '—' : `${dailyChange >= 0 ? '+' : ''}${dailyChange.toFixed(2)}%`}</strong>
                        </div>
                        <div className={`market-value-cell ${spreadWarning ? 'negative' : ''}`}>
                          <span className="market-mobile-label">اسپرد</span>
                          <strong>{spread === null ? '—' : `${spread.toFixed(1)} pip`}</strong>
                        </div>
                        <div className="market-trend-cell">
                          <span className="market-mobile-label">روند ۱۰روزه</span>
                          {chartQuery.isError
                            ? <span className="market-mini-empty" title="Daily chart data unavailable">ناموجود</span>
                            : <MiniTrend chart={chartQuery.data} pair={pair} />}
                        </div>
                        <div className="market-value-cell">
                          <span className="market-mobile-label">وضعیت</span>
                          <span className={`pill ${pairStatus.tone}`}>{pairStatus.label}</span>
                          {(stale || spreadWarning || quoteQuery.isError) && (
                            <span className="market-warning-badges">
                              {stale && <span title="Quote is more than five minutes old">⏱️ قدیمی</span>}
                              {spreadWarning && <span title="Spread exceeds three pips">⚠️ اسپرد بالا</span>}
                              {quoteQuery.isError && <span title="Live broker quote unavailable">⚠️ داده ناموجود</span>}
                            </span>
                          )}
                        </div>
                        <div className={`market-updated-cell ${stale ? 'negative' : ''}`}>
                          <span className="market-mobile-label">آخرین به‌روزرسانی</span>
                          {quote ? formatQuoteTime(quote.time) : quoteQuery.isError ? 'داده در دسترس نیست' : '—'}
                        </div>
                        <button
                          className="market-chart-button"
                          type="button"
                          aria-expanded={expandedPair === pair}
                          onClick={() => setExpandedPair((current) => current === pair ? null : pair)}
                        >
                          {expandedPair === pair ? 'بستن نمودار' : '📊 نمودار'}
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
              <p className="eyebrow">📈 نمودار روزانه · {expandedPair}</p>
              <h3>تاریخچه قیمت</h3>
            </div>
            <span className="pill neutral">دادهٔ کندل بروکر · D1</span>
          </div>
          {selectedChartQuery.isLoading && <p className="market-chart-message">در حال دریافت کندل‌های روزانه…</p>}
          {selectedChartQuery.isError && (
            <p className="market-chart-message negative" role="alert">
              {selectedChartQuery.error instanceof Error ? selectedChartQuery.error.message : 'دادهٔ تاریخچه در دسترس نیست.'}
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
            <p className="eyebrow">🧾 پوزیشن‌های باز</p>
            <h3>معاملات فعلی</h3>
          </div>
          <span className="pill neutral">{positionsQuery.data ? `${openPositions.length} معامله` : 'اطلاعات حساب'}</span>
        </div>
        {positionsQuery.isLoading && <p className="market-chart-message">در حال دریافت پوزیشن‌های بروکر…</p>}
        {positionsQuery.isError && (
          <p className="market-chart-message negative" role="alert">
            {positionsQuery.error instanceof Error ? positionsQuery.error.message : 'اطلاعات معاملات باز در دسترس نیست.'}
          </p>
        )}
        {positionsQuery.data && openPositions.length === 0 && (
          <div className="market-no-positions">✅ در حال حاضر معاملهٔ بازی وجود ندارد.</div>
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
                    {position.side === 'BUY' ? '🟢 خرید' : '🔴 فروش'}
                  </span>
                  <span>{position.units} واحد</span>
                  <span className={pnlTone}>{Number.isFinite(pnl) ? `${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} ${accountCurrency}` : 'سود/زیان —'}</span>
                </article>
              )
            })}
            {openPositions.length > 4 && <p className="market-section-note">و {openPositions.length - 4} معاملهٔ دیگر…</p>}
          </div>
        )}
      </section>
    </>
  )
}
