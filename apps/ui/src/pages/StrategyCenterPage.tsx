import { Fragment, useMemo, useState } from 'react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  deleteHyperoptReport,
  getAvailableStrategies,
  getHyperoptLossFunctions,
  getHyperoptReport,
  getHyperoptReports,
  getHyperoptSavedScopes,
  getStrategyReview,
  saveStrategyReview,
  type HyperoptReport,
} from '../api/mockApi'

const TIMEFRAMES = ['M15', 'M30', 'H1', 'H4']
const PAIR_COLORS = ['#38bdf8', '#fbbf24', '#4ade80', '#c084fc', '#fb7185', '#22d3ee', '#a3e635', '#f97316']
const STRATEGY_COLORS = ['#c4b5fd', '#67e8f9', '#86efac', '#fde68a', '#fda4af', '#93c5fd', '#d8b4fe', '#6ee7b7']

function hashValue(value: string): number {
  return Array.from(value).reduce((hash, character) => ((hash << 5) - hash + character.charCodeAt(0)) | 0, 0)
}

function paletteColor(value: string, palette: string[]): string {
  return palette[Math.abs(hashValue(value)) % palette.length]
}

function numberValue(value: string | number | undefined): number {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : 0
}

function objectiveLabel(value: string): string {
  const cleaned = value.replace(/HyperOptLoss$/i, '').replace(/[_-]+/g, ' ').trim()
  const spaced = cleaned.replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2').replace(/([a-z0-9])([A-Z])/g, '$1 $2')
  return spaced.trim().replace(/\bPl\b/gi, 'P/L').replace(/\bP L\b/gi, 'P/L') || value
}

function mtfLabel(report: HyperoptReport): string {
  const mtf = report.mtfFilter
  if (!mtf?.enabled) return 'MTF Off'
  const chain = [mtf.entryTimeframe, mtf.mesoTimeframe, mtf.macroTimeframe].filter(Boolean).join(' → ')
  const off = [mtf.useMacro === false ? 'no Macro' : '', mtf.useMeso === false ? 'no Meso' : '']
    .filter(Boolean)
    .join(', ')
  return `${chain}${off ? ` (${off})` : ''}`
}

async function withRetry<T>(task: () => Promise<T>): Promise<T> {
  let lastError: unknown
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      return await task()
    } catch (error) {
      lastError = error
      await new Promise((resolve) => setTimeout(resolve, 400 * (attempt + 1)))
    }
  }
  throw lastError
}

async function fetchStrategyReview(pair: string, timeframe: string, strategyClass: string) {
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      return await getStrategyReview(pair, timeframe, strategyClass)
    } catch {
      await new Promise((resolve) => setTimeout(resolve, 250 * (attempt + 1)))
    }
  }
  return null
}

export function StrategyCenterPage() {
  const queryClient = useQueryClient()
  const [pairFilter, setPairFilter] = useState('All')
  const [timeframeFilter, setTimeframeFilter] = useState('All')
  const [strategyFilter, setStrategyFilter] = useState('All')
  const [objectiveFilter, setObjectiveFilter] = useState('All')
  const [startDateFilter, setStartDateFilter] = useState('')
  const [endDateFilter, setEndDateFilter] = useState('')
  const [expandedRunIds, setExpandedRunIds] = useState<Set<string>>(new Set())
  const [selectedRowKeys, setSelectedRowKeys] = useState<Set<string>>(new Set())
  const [tableSort, setTableSort] = useState<{ key: 'rank' | 'pair' | 'strategy' | 'objective' | 'mtf' | 'pl' | 'winRate' | 'trades'; direction: 'asc' | 'desc' }>({ key: 'pl', direction: 'desc' })

  const strategyCatalogQuery = useQuery({ queryKey: ['strategy-catalog'], queryFn: getAvailableStrategies })
  const lossFunctionsQuery = useQuery({ queryKey: ['hyperopt-loss-functions'], queryFn: getHyperoptLossFunctions })
  const savedScopesQuery = useQuery({ queryKey: ['hyperopt-saved-pairs'], queryFn: getHyperoptSavedScopes, refetchOnMount: 'always' })
  const savedScopes = savedScopesQuery.data
  const scopeKey = (savedScopes ?? []).map((item) => `${item.pair}|${item.strategyClass}|${item.timeframe}`).join(',')

  const reportsQuery = useQuery({
    queryKey: ['hyperopt-dashboard', scopeKey],
    enabled: savedScopes !== undefined,
    placeholderData: keepPreviousData,
    refetchOnMount: 'always',
    queryFn: async () => {
      const scopes = savedScopes ?? []
      const responses = await Promise.all(scopes.map(async (scope, scopeIndex) => {
        let failed = false
        const [reportResponse, historyResponse, reviewResponse] = await Promise.all([
          withRetry(() => getHyperoptReport(scope.pair, scope.strategyClass, scope.timeframe)).catch(() => {
            failed = true
            return { pair: scope.pair, available: false as const }
          }),
          withRetry(() => getHyperoptReports(scope.pair, scope.strategyClass, scope.timeframe)).catch(() => {
            failed = true
            return { pair: scope.pair, reports: [] }
          }),
          fetchStrategyReview(scope.pair, scope.timeframe, scope.strategyClass),
        ])
        return { reportResponse, historyResponse, reviewResponse, scopeIndex, failed }
      }))
      const failedScopes = responses.filter((item) => item.failed).length
      const rows = responses.flatMap(({ reportResponse, historyResponse, reviewResponse, scopeIndex }) => {
        if (!reportResponse.available || !reportResponse.report) return []
        const runtimeRevision = reviewResponse?.approvedRevision
        const active = Boolean(
          reviewResponse?.status === 'approved'
          && runtimeRevision
          && runtimeRevision.pair.replace('_', '/').toUpperCase() === reportResponse.report.pair.replace('_', '/').toUpperCase()
          && runtimeRevision.timeframe.toUpperCase() === reportResponse.report.timeframe.toUpperCase()
          && runtimeRevision.strategyClass === (reportResponse.report.strategyClass ?? reportResponse.report.strategy)
        )
        const approvedDataRevision = runtimeRevision?.hyperopt?.dataRevision
        const matchesApproved = (report: HyperoptReport) => (
          typeof approvedDataRevision === 'string'
            ? report.dataRevision === approvedDataRevision || report.hyperoptId === approvedDataRevision
            : report.dataRevision === reportResponse.report?.dataRevision
        )
        const historyReports = historyResponse.reports.length
          ? historyResponse.reports.map((entry) => ({
              ...entry.report,
              executedAt: entry.report.executedAt ?? entry.completedAt,
              scopeIndex,
              active: active && matchesApproved(entry.report),
            }))
          : [{ ...reportResponse.report, executedAt: reportResponse.completedAt ?? reportResponse.report.executedAt, scopeIndex, active }]
        return historyReports
      })
      return { rows, failedScopes, totalScopes: scopes.length }
    },
  })

  const reviewMutation = useMutation({
    mutationFn: saveStrategyReview,
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['strategy-review'] })
      await reportsQuery.refetch()
    },
  })
  const deleteReportMutation = useMutation({
    mutationFn: deleteHyperoptReport,
    onSuccess: async () => {
      await reportsQuery.refetch()
    },
  })

  const bulkDeleteMutation = useMutation({
    mutationFn: async (items: Array<Parameters<typeof deleteHyperoptReport>[0]>) => {
      const results = await Promise.allSettled(items.map((payload) => deleteHyperoptReport(payload)))
      const failed = results.filter((result) => result.status === 'rejected').length
      if (failed > 0) throw new Error(`${failed} of ${items.length} results could not be deleted.`)
    },
    onSettled: async () => {
      setSelectedRowKeys(new Set())
      await reportsQuery.refetch()
    },
  })

  const reports = reportsQuery.data?.rows ?? []
  const failedScopes = reportsQuery.data?.failedScopes ?? 0
  const isRefreshing = reportsQuery.isFetching || savedScopesQuery.isFetching || strategyCatalogQuery.isFetching
  const loadErrors = [
    strategyCatalogQuery.isError && 'Strategy list could not be loaded.',
    lossFunctionsQuery.isError && 'Objective list could not be loaded.',
    savedScopesQuery.isError && 'Saved results list could not be loaded.',
    reportsQuery.isError && 'Saved Hyperopt results could not be loaded.',
    failedScopes > 0 && `${failedScopes} of ${reportsQuery.data?.totalScopes ?? 0} result requests failed; some saved results may be missing.`,
  ].filter((message): message is string => Boolean(message))
  const refreshAll = () => {
    void strategyCatalogQuery.refetch()
    void lossFunctionsQuery.refetch()
    void savedScopesQuery.refetch()
    void queryClient.invalidateQueries({ queryKey: ['hyperopt-dashboard'] })
  }
  const availablePairs = ['All', ...Array.from(new Set(reports.map((item) => item.pair))).sort()]
  const availableStrategies = ['All', ...Array.from(new Set(reports.map((item) => item.strategyClass ?? item.strategy))).sort()]
  const availableObjectives = ['All', ...(lossFunctionsQuery.data?.options ?? [])]

  const filtered = useMemo(() => reports.filter((item) =>
    (pairFilter === 'All' || item.pair === pairFilter)
    && (timeframeFilter === 'All' || item.timeframe === timeframeFilter)
    && (strategyFilter === 'All' || (item.strategyClass ?? item.strategy) === strategyFilter)
    && (objectiveFilter === 'All' || item.hyperoptLoss === objectiveFilter || item.objective === objectiveFilter)
    && (!startDateFilter || (item.startDate ?? item.executedAt ?? '').slice(0, 10) >= startDateFilter)
    && (!endDateFilter || (item.endDate ?? item.executedAt ?? '').slice(0, 10) <= endDateFilter)
  ), [reports, pairFilter, timeframeFilter, strategyFilter, objectiveFilter, startDateFilter, endDateFilter])

  const ranked = [...filtered].sort((a, b) => numberValue(b.validation.netPl) - numberValue(a.validation.netPl))
  const best = ranked[0]
  const averagePl = filtered.length ? filtered.reduce((sum, item) => sum + numberValue(item.validation.netPl), 0) / filtered.length : 0
  const averageWinRate = filtered.length ? filtered.reduce((sum, item) => sum + numberValue(item.validation.winRate), 0) / filtered.length : 0
  const profitableCount = filtered.filter((item) => numberValue(item.validation.netPl) > 0).length

  const chartValues = ranked.slice(0, 8).reverse()
  const chartMax = Math.max(...chartValues.map((item) => Math.abs(numberValue(item.validation.netPl))), 1)
  const winBars = ranked.slice(0, 10)

  const tableRows = useMemo(() => {
    const textCollator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })
    const defaultRank = new Map(ranked.map((item, index) => [item, index + 1]))
    return [...ranked].sort((left, right) => {
      let comparison = 0
      switch (tableSort.key) {
        case 'rank': comparison = (defaultRank.get(left) ?? 0) - (defaultRank.get(right) ?? 0); break
        case 'pair': comparison = textCollator.compare(left.pair, right.pair) || textCollator.compare(left.timeframe, right.timeframe); break
        case 'strategy': comparison = textCollator.compare(left.strategyClass ?? left.strategy, right.strategyClass ?? right.strategy); break
        case 'objective': comparison = textCollator.compare(objectiveLabel(left.objective || left.hyperoptLoss), objectiveLabel(right.objective || right.hyperoptLoss)); break
        case 'mtf': comparison = Number(Boolean(left.mtfFilter?.enabled)) - Number(Boolean(right.mtfFilter?.enabled))
          || textCollator.compare(mtfLabel(left), mtfLabel(right)); break
        case 'pl': comparison = numberValue(left.validation.netPl) - numberValue(right.validation.netPl); break
        case 'winRate': comparison = numberValue(left.validation.winRate) - numberValue(right.validation.winRate); break
        case 'trades': comparison = left.validation.trades - right.validation.trades; break
      }
      return tableSort.direction === 'asc' ? comparison : -comparison
    })
  }, [ranked, tableSort])

  const rowKeyOf = (item: (typeof tableRows)[number]) => `${item.hyperoptId ?? item.dataRevision}-${item.scopeIndex}`
  const deletableRows = tableRows.filter((item) => item.dataRevision)
  const selectedRows = deletableRows.filter((item) => selectedRowKeys.has(rowKeyOf(item)))
  const allSelected = deletableRows.length > 0 && selectedRows.length === deletableRows.length
  const toggleRowSelected = (key: string) => setSelectedRowKeys((current) => {
    const next = new Set(current)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    return next
  })
  const deleteSelectedRows = () => {
    if (!selectedRows.length) return
    if (!window.confirm(`Delete ${selectedRows.length} selected Hyperopt result(s) from history? This does not change the currently approved strategy.`)) return
    bulkDeleteMutation.mutate(selectedRows.map((item) => ({
      pair: item.pair,
      strategyClass: item.strategyClass ?? item.strategy,
      timeframe: item.timeframe,
      dataRevision: item.dataRevision,
    })))
  }
  const changeTableSort = (key: typeof tableSort.key) => {
    setTableSort((current) => current.key === key
      ? { key, direction: current.direction === 'asc' ? 'desc' : 'asc' }
      : { key, direction: key === 'rank' || key === 'pair' || key === 'strategy' || key === 'objective' || key === 'mtf' ? 'asc' : 'desc' })
  }

  const sortLabel = {
    rank: 'Rank',
    pair: 'Pair · timeframe',
    strategy: 'Strategy',
    objective: 'Objective',
    mtf: 'MTF filter',
    pl: 'Validation P/L',
    winRate: 'Win rate',
    trades: 'Trades',
  }[tableSort.key]

  const sortHeader = (key: typeof tableSort.key, label: string) => (
    <button
      type="button"
      className={`hyperopt-sort-header ${tableSort.key === key ? 'active' : ''}`}
      onClick={() => changeTableSort(key)}
      aria-label={`Sort by ${label}`}
      aria-pressed={tableSort.key === key}
      title={`Sort by ${label}`}
    >
      <span>{label}</span>
      <span className="hyperopt-sort-indicator">{tableSort.key === key ? (tableSort.direction === 'asc' ? '▲' : '▼') : '↕'}</span>
    </button>
  )

  return (
    <div className="hyperopt-dashboard-page">
      <header className="topbar hyperopt-dashboard-topbar">
        <div>
          <p className="eyebrow">Hyperopt Intelligence</p>
          <h2>Strategy performance dashboard</h2>
        </div>
        <span className="pill success"><span className="status-dot" />Saved optimization results · 🟢 Active</span>
      </header>

      <section className="panel hyperopt-filter-panel">
        <div className="hyperopt-filter-heading">
          <div><span>🎛️</span><strong>Analytical filters</strong></div>
          <small>{filtered.length} saved results</small>
          <button type="button" className="quiet-button" onClick={refreshAll} disabled={isRefreshing}>{isRefreshing ? '⏳ Refreshing…' : '🔄 Refresh'}</button>
        </div>
        {loadErrors.length > 0 && (
          <div className="inline-error" role="alert">
            {loadErrors.map((message) => <p key={message}>⚠️ {message}</p>)}
            <button type="button" className="quiet-button" onClick={refreshAll} disabled={isRefreshing}>Retry</button>
          </div>
        )}
        <div className="hyperopt-filters">
          <label>Pair<select value={pairFilter} onChange={(event) => setPairFilter(event.target.value)}>{availablePairs.map((value) => <option key={value}>{value}</option>)}</select></label>
          <label>Timeframe<select value={timeframeFilter} onChange={(event) => setTimeframeFilter(event.target.value)}>{['All', ...Array.from(new Set([...TIMEFRAMES, ...reports.map((item) => item.timeframe)]))].map((value) => <option key={value}>{value}</option>)}</select></label>
          <label>Strategy<select value={strategyFilter} onChange={(event) => setStrategyFilter(event.target.value)}>{availableStrategies.map((value) => <option key={value}>{value}</option>)}</select></label>
          <label>🏆 Objective<select value={objectiveFilter} onChange={(event) => setObjectiveFilter(event.target.value)}>{availableObjectives.map((value) => <option key={value} value={value}>{value === 'All' ? value : `🏆 ${objectiveLabel(value)}`}</option>)}</select></label>
          <label>🟢 Start date<input type="date" value={startDateFilter} max={endDateFilter || undefined} onChange={(event) => setStartDateFilter(event.target.value)} /></label>
          <label>🏁 End date<input type="date" value={endDateFilter} min={startDateFilter || undefined} onChange={(event) => setEndDateFilter(event.target.value)} /></label>
          <button className="quiet-button" onClick={() => { setPairFilter('All'); setTimeframeFilter('All'); setStrategyFilter('All'); setObjectiveFilter('All'); setStartDateFilter(''); setEndDateFilter('') }}>Reset filters</button>
        </div>
      </section>

      {(reportsQuery.isLoading || strategyCatalogQuery.isLoading || lossFunctionsQuery.isLoading) && <div className="panel page-panel"><p>Loading saved Hyperopt results…</p></div>}

      {!reportsQuery.isLoading && !strategyCatalogQuery.isLoading && !lossFunctionsQuery.isLoading && (
        <>
          <section className="summary-grid hyperopt-kpi-grid">
            <article className="summary-card hyperopt-kpi accent-gold"><span>🏆 Best validation P/L</span><strong>{best ? numberValue(best.validation.netPl).toFixed(2) : '—'}</strong><small>{best ? `${best.pair} · ${best.timeframe}` : 'No saved result'}</small></article>
            <article className="summary-card hyperopt-kpi accent-blue"><span>🎯 Average win rate</span><strong>{filtered.length ? `${averageWinRate.toFixed(2)}%` : '—'}</strong><small>{filtered.length} evaluated configurations</small></article>
            <article className="summary-card hyperopt-kpi accent-green"><span>💵 Average validation P/L</span><strong>{filtered.length ? averagePl.toFixed(2) : '—'}</strong><small>{profitableCount} profitable / {filtered.length}</small></article>
            <article className="summary-card hyperopt-kpi accent-purple"><span>🧪 Saved configurations</span><strong>{filtered.length}</strong><small>{availablePairs.length - 1} pairs · {availableStrategies.length - 1} strategies</small></article>
          </section>

          <section className="hyperopt-analytics-grid">
            <div className="panel hyperopt-chart-panel">
              <div className="panel-header compact"><div><p className="eyebrow">Validation performance</p><h3>🏆 Top P/L comparison</h3></div><span className="chart-legend"><i /> Net P/L</span></div>
              {chartValues.length ? (
                <div className="hyperopt-bar-chart" dir="ltr">
                  {chartValues.map((item) => {
                    const value = numberValue(item.validation.netPl)
                    const height = Math.max(4, Math.abs(value) / chartMax * 100)
                    return <div className="hyperopt-bar-column" key={`${item.pair}-${item.timeframe}-${item.strategyClass}-${item.scopeIndex}`}>
                      <span className="hyperopt-bar-value">{value.toFixed(2)}</span>
                      <div className={`hyperopt-bar ${value >= 0 ? 'positive' : 'negative'}`} style={{ height: `${height}%` }} />
                      <small>{item.pair.replace('/USD', '')}/{item.timeframe}</small>
                    </div>
                  })}
                </div>
              ) : <div className="hyperopt-empty">No matching Hyperopt data</div>}
            </div>

            <div className="panel hyperopt-chart-panel">
              <div className="panel-header compact"><div><p className="eyebrow">Accuracy ranking</p><h3>🎯 Win rate leaderboard</h3></div><span className="chart-legend win"><i /> Win %</span></div>
              <div className="hyperopt-win-list">
                {winBars.map((item, index) => {
                  const winRate = numberValue(item.validation.winRate)
                  const strategyName = item.strategyClass ?? item.strategy
                  return <div className="hyperopt-win-row" key={`${item.pair}-${item.timeframe}-${item.strategyClass}-${item.scopeIndex}`}>
                    <span className="rank-badge">{index + 1}</span><div className="hyperopt-win-main"><div><strong style={{ color: paletteColor(item.pair, PAIR_COLORS) }}>{item.active ? '🟢 ' : ''}{item.pair}</strong><small><span className="hyperopt-leader-strategy" style={{ color: paletteColor(strategyName, STRATEGY_COLORS) }}>{item.active ? '🟢 ' : ''}{strategyName}</span> · {item.timeframe}</small></div><b className={winRate >= 50 ? 'win-positive' : 'win-negative'}>{winRate.toFixed(2)}%</b><div className="hyperopt-win-track"><i style={{ width: `${Math.min(100, winRate)}%` }} /></div></div>
                  </div>
                })}
                {!winBars.length && <div className="hyperopt-empty">No win-rate results in this selection</div>}
              </div>
            </div>
          </section>

          <section className="panel hyperopt-results-panel">
            <div className="panel-header"><div><p className="eyebrow">Saved Hyperopt rankings</p><h3>📊 Best configurations</h3></div><div className="hyperopt-panel-tools"><span className="pill neutral">Sorted by {sortLabel} {tableSort.direction === 'asc' ? '↑' : '↓'}</span>{selectedRows.length > 0 && <button type="button" className="quiet-button" onClick={deleteSelectedRows} disabled={bulkDeleteMutation.isPending} title="Delete all selected results">{bulkDeleteMutation.isPending ? '⏳ Deleting…' : `🗑️ Delete selected (${selectedRows.length})`}</button>}{bulkDeleteMutation.isError && <span className="pill negative">{bulkDeleteMutation.error.message}</span>}<button type="button" className="quiet-button" onClick={() => void reportsQuery.refetch()} disabled={reportsQuery.isFetching} title="Reload saved results without refreshing the page">{reportsQuery.isFetching ? '⏳ Refreshing…' : '🔄 Refresh'}</button></div></div>
            <div className="strategy-table-wrap">
              <table className="positions-table hyperopt-results-table">
                <thead><tr><th><input type="checkbox" checked={allSelected} onChange={() => setSelectedRowKeys(allSelected ? new Set() : new Set(deletableRows.map(rowKeyOf)))} disabled={!deletableRows.length || bulkDeleteMutation.isPending} aria-label="Select all results" /></th><th>{sortHeader('rank', 'Rank')}</th><th>{sortHeader('pair', 'Pair · timeframe')}</th><th>{sortHeader('strategy', 'Strategy')}</th><th>{sortHeader('objective', 'Objective')}</th><th>{sortHeader('mtf', 'MTF filter')}</th><th>{sortHeader('pl', 'Validation P/L')}</th><th>{sortHeader('winRate', 'Win rate')}</th><th>{sortHeader('trades', 'Trades')}</th><th><span className="hyperopt-sort-header">Actions</span></th></tr></thead>
                <tbody>
                  {tableRows.map((item) => {
                    const strategyName = item.strategyClass ?? item.strategy
                    const netPl = numberValue(item.validation.netPl)
                    const winRate = numberValue(item.validation.winRate)
                    const originalRank = ranked.findIndex((candidate) => candidate === item) + 1
                    const runId = item.hyperoptId ?? item.dataRevision
                    const expanded = expandedRunIds.has(runId)
                    return <Fragment key={`${runId}-${item.scopeIndex}`}>
                    <tr className={item.active ? 'hyperopt-row-active' : undefined}>
                      <td><input type="checkbox" checked={selectedRowKeys.has(rowKeyOf(item))} onChange={() => toggleRowSelected(rowKeyOf(item))} disabled={!item.dataRevision || bulkDeleteMutation.isPending} aria-label={`Select result for ${strategyName}, ${item.pair}, ${item.timeframe}`} /></td>
                      <td><span className={`hyperopt-rank ${originalRank === 1 ? 'best' : ''}`}>{originalRank === 1 ? '🏆' : originalRank}</span></td>
                      <td><strong className="hyperopt-pair-cell" style={{ color: paletteColor(item.pair, PAIR_COLORS) }}>{item.active ? '🟢 ' : ''}{item.pair}</strong><small className="table-subvalue hyperopt-timeframe-value">{item.timeframe}</small></td>
                      <td><span className="hyperopt-strategy-cell" style={{ color: paletteColor(strategyName, STRATEGY_COLORS) }}>{item.active ? '🟢 ' : ''}{strategyName}</span></td>
                      <td><span className="objective-pill">🏆 {objectiveLabel(item.objective || item.hyperoptLoss)}</span></td>
                      <td><span className={`mtf-filter-badge ${item.mtfFilter?.enabled ? 'mtf-on' : 'mtf-off'}`}>{item.mtfFilter?.enabled ? '🧭' : '⛔'} {mtfLabel(item)}</span></td>
                      <td><strong className={`hyperopt-pl-value ${netPl >= 0 ? 'positive' : 'negative'}`}>{netPl >= 0 ? '+' : '-'}{Math.abs(netPl).toFixed(2)}</strong></td>
                      <td><span className={`hyperopt-win-badge ${winRate >= 50 ? 'positive' : 'negative'}`}>{winRate.toFixed(2)}%</span></td>
                      <td>{item.validation.trades}</td>
                      <td>
                        <div className="hyperopt-row-actions">
                          <button
                            type="button"
                            className={`hyperopt-row-action approve ${item.active ? 'active' : ''}`}
                            onClick={() => reviewMutation.mutate({
                              status: 'approved',
                              pair: item.pair,
                              timeframe: item.timeframe,
                              strategyClass: strategyName,
                              requireOptimization: true,
                              dataRevision: item.dataRevision,
                              notes: 'Hyperopt result approved for the selected pair, timeframe, and strategy.',
                            })}
                            disabled={item.active || !item.dataRevision || reviewMutation.isPending}
                            aria-label={item.active ? `Active approved result for ${strategyName}, ${item.pair}, ${item.timeframe}` : `Approve result for ${strategyName}, ${item.pair}, ${item.timeframe}`}
                            title={item.active ? 'Active approved result' : 'Approve this result'}
                          >
                            <span aria-hidden="true">{reviewMutation.isPending ? '⏳' : item.active ? '🟢' : '✅'}</span>
                          </button>
                          <button
                            type="button"
                            className="hyperopt-row-action delete"
                            onClick={() => {
                              if (!window.confirm('Delete this Hyperopt result from history? This does not change the currently approved strategy.')) return
                              deleteReportMutation.mutate({
                                pair: item.pair,
                                strategyClass: strategyName,
                                timeframe: item.timeframe,
                                dataRevision: item.dataRevision,
                              })
                            }}
                            disabled={!item.dataRevision || deleteReportMutation.isPending}
                            aria-label={`Delete Hyperopt result for ${strategyName}, ${item.pair}, ${item.timeframe}`}
                            title="Delete result"
                          >
                            <span aria-hidden="true">{deleteReportMutation.isPending ? '⏳' : '🗑️'}</span>
                          </button>
                          <button
                            type="button"
                            className="hyperopt-row-action"
                            onClick={() => setExpandedRunIds((current) => {
                              const next = new Set(current)
                              if (next.has(runId)) next.delete(runId)
                              else next.add(runId)
                              return next
                            })}
                            aria-label={`${expanded ? 'Collapse' : 'Expand'} details for Hyperopt ${runId}`}
                            title={expanded ? 'Hide run details' : 'Show run details'}
                          >
                            <span aria-hidden="true">{expanded ? '🔼' : '🔽'}</span>
                          </button>
                        </div>
                      </td>
                    </tr>
                    {expanded && (
                      <tr className="hyperopt-detail-row">
                        <td colSpan={10}>
                          <div className="hyperopt-detail-grid">
                            <span><small>🆔 Run ID</small><strong>{runId}</strong></span>
                            <span><small>🕒 Hyperopt executed</small><strong>{item.executedAt ? new Date(item.executedAt).toLocaleString() : 'Not recorded'}</strong></span>
                            <span><small>🗓️ Research range</small><strong>{item.startDate && item.endDate ? `${item.startDate} → ${item.endDate} UTC` : item.historyMode === 'days' ? `Rolling ${item.historyValue} days` : item.historyMode === 'candles' ? `${item.historyValue} requested candles` : 'Not recorded'}</strong></span>
                            <span><small>🕯️ Hyperopt candles</small><strong>{item.candleCount ?? item.steps ?? 'Not recorded'}</strong></span>
                            <span><small>🏆 Objective</small><strong>{objectiveLabel(item.hyperoptLoss)}</strong></span>
                            <span><small>🛑 Stop loss</small><strong>{item.stopLoss ? `${item.stopLoss.mode}: ${item.stopLoss.value}${item.stopLoss.unit ? ` ${item.stopLoss.unit}` : ''}${item.stopLoss.optimized ? ' (optimized)' : ''}` : 'Not recorded'}</strong></span>
                          </div>
                        </td>
                      </tr>
                    )}
                    </Fragment>
                  })}
                </tbody>
              </table>
              {!ranked.length && <div className="hyperopt-empty table-empty">No saved Hyperopt report matches these filters.</div>}
            </div>
          </section>
        </>
      )}
    </div>
  )
}
