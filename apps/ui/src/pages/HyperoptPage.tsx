import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import {
  clearCandleCache,
  downloadCandleDateRange,
  getAutoHyperoptSchedule,
  getCandleCacheInventory,
  getAvailableStrategies,
  getBacktestJob,
  getHyperoptLossFunctions,
  getHyperoptReport,
  getHyperoptStatus,
  getMarketQuote,
  getManualHyperoptWorkflow,
  getSetupStatus,
  getStrategyReview,
  runBacktest,
  startHyperopt,
  startManualHyperoptWorkflow,
  stopHyperopt,
  stopManualHyperoptWorkflow,
} from '../api/mockApi'
import type { MtfFilterSettings, MtfSession } from '../api/mockApi'
import { useUiStore } from '../store/useUiStore'
import { MtfTip } from '../components/MtfTip'
import { DEFAULT_MTF_FILTER, DEFAULT_MTF_LEVEL, MTF_LEVELS, MTF_SESSIONS, deriveMtfTimeframes, matchMtfLevel, mtfTipId } from '../utils/mtfTimeframes'

const TIMEFRAMES = ['M1', 'M5', 'M15', 'M30', 'H1', 'H2', 'H4', 'H6', 'H8', 'H12', 'D1', 'W1', 'MN1']

function mtfLabel(filter: MtfFilterSettings): string {
  if (!filter.enabled) return 'Off'
  const chain = [filter.entryTimeframe, filter.mesoTimeframe, filter.macroTimeframe]
    .filter(Boolean)
    .join(' → ')
  const off = [filter.useMacro === false ? 'no Macro' : '', filter.useMeso === false ? 'no Meso' : '']
    .filter(Boolean)
    .join(', ')
  return `${chain}${off ? ` (${off})` : ''}`
}

function describePair(quote: {
  pair: string
  displayName?: string
  instrumentType?: string | null
} | undefined, pair: string, isPending: boolean): string {
  if (!quote) {
    return isPending
      ? 'در حال دریافت مشخصات این جفت از کارگزار…'
      : 'مشخصات این جفت از کارگزار در دسترس نیست.'
  }
  const displayName = quote.displayName?.trim() || quote.pair || pair
  const instrumentType = quote.instrumentType?.toUpperCase()
  if (instrumentType === 'CURRENCY') return `جفت‌ارز فارکس · ${displayName}`
  if (instrumentType === 'METAL') return `فلز گران‌بها · ${displayName}`
  if (instrumentType === 'CFD') return `قرارداد CFD · ${displayName}`
  return `ابزار معاملاتی کارگزار · ${displayName}`
}

function initialDateRange(): { startDate: string; endDate: string } {
  const end = new Date()
  const start = new Date(end)
  start.setUTCDate(start.getUTCDate() - 29)
  const utcDate = (value: Date) => (
    `${value.getUTCFullYear()}-${String(value.getUTCMonth() + 1).padStart(2, '0')}-${String(value.getUTCDate()).padStart(2, '0')}`
  )
  return {
    startDate: utcDate(start),
    endDate: utcDate(end),
  }
}

function formatDateRangeDate(value: string): string {
  const date = new Date(`${value}T00:00:00Z`)
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleDateString(undefined, {
      day: 'numeric',
      month: 'short',
      timeZone: 'UTC',
      year: 'numeric',
    })
}

function formatUtcDateTime(value: string): string {
  return `${new Date(value).toLocaleString(undefined, { timeZone: 'UTC' })} UTC`
}

function formatPercent(value: string | number | undefined, showPositiveSign = false): string {
  const numericValue = Number(value)
  if (value === undefined || !Number.isFinite(numericValue)) return '—'
  return `${showPositiveSign && numericValue > 0 ? '+' : ''}${numericValue.toFixed(2)}%`
}

function formatHyperoptObjective(value: string): string {
  const label = value.replace(/HyperOptLoss$/, '').replace(/([a-z0-9])([A-Z])/g, '$1 $2').trim()
  return label || value
}

function formatApproxDuration(totalSeconds: number): string {
  const seconds = Math.max(0, Math.round(totalSeconds))
  if (seconds < 60) return seconds === 0 ? 'less than a minute' : `about ${seconds}s`

  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `about ${minutes}m`

  const hours = Math.floor(minutes / 60)
  const remainingMinutes = minutes % 60
  if (hours < 24) {
    return remainingMinutes > 0
      ? `about ${hours}h ${remainingMinutes}m`
      : `about ${hours}h`
  }

  const days = Math.floor(hours / 24)
  const remainingHours = hours % 24
  return remainingHours > 0
    ? `about ${days}d ${remainingHours}h`
    : `about ${days}d`
}

type AutoObjectiveRun = {
  status: 'running' | 'completed' | 'stopped' | 'failed'
  currentObjective: string
  currentIndex: number
  total: number
  cancelRequested?: boolean
  error?: string
}

function metricTone(value: string | number | undefined, kind: 'return' | 'win-rate', trades?: number): string {
  const numericValue = Number(value)
  if (
    value === undefined
    || !Number.isFinite(numericValue)
    || (kind === 'win-rate' && (!trades || trades <= 0))
  ) return 'metric-neutral'
  if (kind === 'win-rate') return numericValue >= 50 ? 'metric-positive' : 'metric-negative'
  return numericValue > 0 ? 'metric-positive' : numericValue < 0 ? 'metric-negative' : 'metric-neutral'
}

function percentageOfInitialCapital(netPl?: string, startingBalance?: string): number | null {
  const profit = Number(netPl)
  const initialCapital = Number(startingBalance)
  if (!Number.isFinite(profit) || !Number.isFinite(initialCapital) || initialCapital <= 0) return null
  return profit / initialCapital * 100
}

function formatTrailingStopLoss(stopLoss: {
  mode: 'pips' | 'percent' | 'money'
  value: string
  unit?: string
} | undefined): string {
  if (!stopLoss) return 'value unavailable'
  const unit = stopLoss.unit
    ?? (stopLoss.mode === 'pips' ? 'pips' : stopLoss.mode === 'percent' ? '% of entry price' : '')
  const valueLabel = stopLoss.mode === 'money' ? 'max loss' : 'distance'
  return `${valueLabel}: ${stopLoss.value} ${unit}`.trim()
}

export function HyperoptPage() {
  const queryClient = useQueryClient()
  const pairs = useUiStore((state) => state.selectedInstruments)
  const [pair, setPair] = useState(pairs[0] ?? 'EUR/USD')
  const [timeframe, setTimeframe] = useState('M15')
  const [strategyClass, setStrategyClass] = useState('')
  const [dateRange, setDateRange] = useState(initialDateRange)
  const [attempts, setAttempts] = useState(100)
  const [workers, setWorkers] = useState<number | null>(null)
  const [lossFunction, setLossFunction] = useState('ForexWinRateProfitHyperOptLoss')
  const [autoObjectiveRun, setAutoObjectiveRun] = useState<AutoObjectiveRun | null>(null)
  const [selectedBatchPairs, setSelectedBatchPairs] = useState<string[]>([])
  const [batchWorkflowError, setBatchWorkflowError] = useState('')
  const [batchWorkflowStarting, setBatchWorkflowStarting] = useState(false)
  const autoObjectiveCancelledRef = useRef(false)
  const autoObjectiveJobRunningRef = useRef(false)
  const autoObjectiveScopeRef = useRef<{ pair: string; strategyClass: string; timeframe: string } | null>(null)
  const [spreadOverride, setSpreadOverride] = useState<{ pair: string; value: string } | null>(null)
  const [slippage, setSlippage] = useState('0')
  const [financingRatePerDay, setFinancingRatePerDay] = useState('0')
  const [commissionRatePercent, setCommissionRatePercent] = useState('0')
  const [stopLossMode, setStopLossMode] = useState<'pips' | 'percent' | 'money'>('pips')
  const [stopDistanceMode, setStopDistanceMode] = useState<'static' | 'automatic'>('automatic')
  const [trailingStopLoss, setTrailingStopLoss] = useState(true)
  const [optimizeRoi, setOptimizeRoi] = useState(false)
  const [analyzePerEpoch, setAnalyzePerEpoch] = useState(false)
  const [mtfEnabled, setMtfEnabled] = useState(true)
  const [mtfUseMacro, setMtfUseMacro] = useState(true)
  const [mtfUseMeso, setMtfUseMeso] = useState(true)
  const [mtfZoneAtr, setMtfZoneAtr] = useState(0.5)
  const [mtfEnter, setMtfEnter] = useState(3)
  const [mtfExit, setMtfExit] = useState(1)
  const [mtfCooldown, setMtfCooldown] = useState(3)
  const [mtfAdxFilter, setMtfAdxFilter] = useState(false)
  const [mtfAdxThreshold, setMtfAdxThreshold] = useState(20)
  const [mtfSession, setMtfSession] = useState<MtfSession>('off')
  const [mtfLevelPick, setMtfLevelPick] = useState(DEFAULT_MTF_LEVEL)
  const [stopLossPips, setStopLossPips] = useState('25')
  const [backtestStopLossPipsOverride, setBacktestStopLossPipsOverride] = useState<{
    scope: string
    value: string
  } | null>(null)
  const [stopLossPercent, setStopLossPercent] = useState('0.5')
  const [stopLossMoney, setStopLossMoney] = useState('50')
  const [positionSizeMode, setPositionSizeMode] = useState<'risk' | 'units' | 'account_amount'>('account_amount')
  const [unitSize, setUnitSize] = useState('1000')
  const [accountAmount, setAccountAmount] = useState('1000')
  const [backtestJobId, setBacktestJobId] = useState<string | null>(null)
  const strategiesQuery = useQuery({
    queryKey: ['available-strategies'],
    queryFn: getAvailableStrategies,
  })
  const lossFunctionsQuery = useQuery({
    queryKey: ['hyperopt-loss-functions'],
    queryFn: getHyperoptLossFunctions,
  })
  const quoteQuery = useQuery({
    queryKey: ['hyperopt-cost-quote', pair],
    queryFn: () => getMarketQuote(pair),
    enabled: Boolean(pair),
  })
  const setupQuery = useQuery({
    queryKey: ['setup-status'],
    queryFn: getSetupStatus,
  })
  const autoHyperoptQuery = useQuery({
    queryKey: ['auto-hyperopt-schedule'],
    queryFn: getAutoHyperoptSchedule,
    refetchInterval: (query) => query.state.data?.queue.status === 'running' ? 1500 : 5000,
  })
  const manualWorkflowQuery = useQuery({
    queryKey: ['manual-hyperopt-workflow'],
    queryFn: getManualHyperoptWorkflow,
    refetchInterval: (query) => (
      ['queued', 'running'].includes(query.state.data?.status ?? '')
        ? 1000
        : 5000
    ),
  })
  const cacheQuery = useQuery({
    queryKey: ['candle-cache', pair, timeframe],
    queryFn: () => getCandleCacheInventory(pair, timeframe),
    enabled: Boolean(pair && timeframe),
  })

  useEffect(() => {
    if (pairs.length && !pairs.includes(pair)) setPair(pairs[0])
  }, [pairs, pair])
  useEffect(() => {
    setSelectedBatchPairs((current) => (
      current.length
        ? current.filter((item) => pairs.includes(item))
        : pairs.length
          ? [pairs[0]]
          : []
    ))
  }, [pairs])

  useEffect(() => {
    const strategies = strategiesQuery.data
    if (!strategies?.length) return
    setStrategyClass((current) => (
      strategies.some((item) => item.name === current)
        ? current
        : strategies.find((item) => item.name === 'ForexMasterStrategy')?.name
          ?? strategies[0].name
    ))
  }, [strategiesQuery.data])

  useEffect(() => {
    if (lossFunctionsQuery.data?.default) setLossFunction(lossFunctionsQuery.data.default)
  }, [lossFunctionsQuery.data?.default])

  const scopeEnabled = Boolean(pair && timeframe && strategyClass)
  const statusQuery = useQuery({
    queryKey: ['hyperopt-status', pair, timeframe, strategyClass],
    queryFn: () => getHyperoptStatus(pair, strategyClass, timeframe),
    enabled: scopeEnabled,
    refetchInterval: (query) => query.state.data?.status === 'running' ? 1000 : false,
  })
  const reportQuery = useQuery({
    queryKey: ['hyperopt-report', pair, timeframe, strategyClass],
    queryFn: () => getHyperoptReport(pair, strategyClass, timeframe),
    enabled: scopeEnabled,
    refetchInterval: () => statusQuery.data?.status === 'running' ? 3000 : false,
  })
  const reviewQuery = useQuery({
    queryKey: ['strategy-review', pair, timeframe, strategyClass],
    queryFn: () => getStrategyReview(pair, timeframe, strategyClass),
    enabled: scopeEnabled,
  })
  useEffect(() => {
    const completedReportRevision = statusQuery.data?.status === 'completed'
      ? statusQuery.data.report?.dataRevision
      : undefined
    if (!completedReportRevision) return
    void queryClient.invalidateQueries({
      queryKey: ['strategy-review', pair, timeframe, strategyClass],
    })
    void queryClient.invalidateQueries({
      queryKey: ['hyperopt-report', pair, timeframe, strategyClass],
    })
    void queryClient.invalidateQueries({
      queryKey: ['hyperopt-reports', pair, timeframe, strategyClass],
    })
    void queryClient.invalidateQueries({ queryKey: ['hyperopt-dashboard'] })
    void queryClient.invalidateQueries({ queryKey: ['hyperopt-saved-pairs'] })
  }, [pair, queryClient, statusQuery.data?.report?.dataRevision, statusQuery.data?.status, strategyClass, timeframe])
  useEffect(() => {
    const revision = reviewQuery.data?.approvedRevision
    if (
      !revision
      || revision.pair !== pair
      || revision.timeframe.toUpperCase() !== timeframe.toUpperCase()
      || revision.strategyClass !== strategyClass
    ) return
    const runSettings = revision.hyperopt?.runSettings
    setAnalyzePerEpoch(runSettings?.analyzePerEpoch === true)
    const filter = revision.hyperopt?.mtfFilter ?? runSettings?.mtfFilter
    setMtfEnabled(filter?.enabled === true)
    if (!filter) return
    setMtfUseMacro(filter.useMacro !== false)
    setMtfUseMeso(filter.useMeso !== false)
    setMtfZoneAtr(filter.zoneAtr ?? DEFAULT_MTF_FILTER.zoneAtr!)
    setMtfEnter(filter.enterThreshold ?? DEFAULT_MTF_FILTER.enterThreshold!)
    setMtfExit(filter.exitThreshold ?? DEFAULT_MTF_FILTER.exitThreshold!)
    setMtfCooldown(filter.cooldownBars ?? DEFAULT_MTF_FILTER.cooldownBars!)
    setMtfAdxFilter(filter.adxFilter === true)
    setMtfAdxThreshold(filter.adxThreshold ?? DEFAULT_MTF_FILTER.adxThreshold!)
    setMtfSession(filter.session ?? 'off')
  }, [pair, reviewQuery.data?.approvedRevision, strategyClass, timeframe])
  const backtestQuery = useQuery({
    queryKey: ['backtest-job', backtestJobId],
    queryFn: () => getBacktestJob(backtestJobId ?? ''),
    enabled: Boolean(backtestJobId),
    refetchInterval: (query) => (
      query.state.data?.status === 'completed' || query.state.data?.status === 'failed'
        ? false
        : 1000
    ),
  })

  const hyperoptMutation = useMutation({
    mutationFn: startHyperopt,
    onSuccess: () => {
      void statusQuery.refetch()
      void reportQuery.refetch()
      void queryClient.invalidateQueries({ queryKey: ['candle-cache', pair, timeframe] })
    },
  })
  const stopMutation = useMutation({
    mutationFn: (scope?: { pair: string; strategyClass: string; timeframe: string }) => (
      stopHyperopt(scope?.pair ?? pair, scope?.strategyClass ?? strategyClass, scope?.timeframe ?? timeframe)
    ),
    onSuccess: (_result, scope) => {
      if (scope) {
        void queryClient.invalidateQueries({
          queryKey: ['hyperopt-status', scope.pair, scope.timeframe, scope.strategyClass],
        })
      } else {
        void statusQuery.refetch()
      }
    },
  })
  const backtestMutation = useMutation({
    mutationFn: runBacktest,
    onSuccess: (job) => {
      setBacktestJobId(job.id)
      if (job.status === 'completed') void backtestQuery.refetch()
    },
  })
  const downloadMutation = useMutation({
    mutationFn: downloadCandleDateRange,
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['candle-cache', pair, timeframe] })
    },
  })
  const clearCacheMutation = useMutation({
    mutationFn: () => clearCandleCache(pair, timeframe),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['candle-cache', pair, timeframe] })
    },
  })

  const report = statusQuery.data?.report ?? reportQuery.data?.report
  const availableWorkers = statusQuery.data?.availableWorkers
    ?? autoHyperoptQuery.data?.availableWorkers
    ?? 1
  const selectedWorkers = Math.min(workers ?? availableWorkers, availableWorkers)
  const completedAttempts = statusQuery.data?.attemptsCompleted ?? 0
  const totalAttempts = statusQuery.data?.attemptsTotal ?? 0
  const progressPercent = totalAttempts > 0
    ? Math.min(100, Math.max(0, completedAttempts / totalAttempts * 100))
    : 0
  const startedAtMs = statusQuery.data?.startedAt ? new Date(statusQuery.data.startedAt).getTime() : Number.NaN
  const elapsedSeconds = Number.isFinite(startedAtMs)
    ? Math.max(0, (Date.now() - startedAtMs) / 1000)
    : 0
  const estimatedRemainingSeconds = completedAttempts > 0 && totalAttempts > completedAttempts
    ? elapsedSeconds / completedAttempts * (totalAttempts - completedAttempts)
    : null
  const approvedRevision = reviewQuery.data?.approvedRevision
  const approvedHyperopt = approvedRevision?.hyperopt
  const approvedTrailingStopLossMatches = Boolean(
    approvedRevision
    && approvedRevision.pair === pair
    && approvedRevision.timeframe.toUpperCase() === timeframe.toUpperCase()
    && approvedRevision.strategyClass === strategyClass
    && approvedHyperopt?.trailingStopLoss === true,
  )
  const reportStopLossPips = report?.status === 'completed'
    && report.stopLoss?.mode === 'pips'
    && Number.isFinite(Number(report.stopLoss.value))
    && Number(report.stopLoss.value) > 0
    ? report.stopLoss.value
    : null
  const backtestStopLossScope = `${pair}|${timeframe}|${strategyClass}|${report?.dataRevision ?? 'no-report'}`
  const backtestStopLossPips = backtestStopLossPipsOverride?.scope === backtestStopLossScope
    ? backtestStopLossPipsOverride.value
    : reportStopLossPips ?? stopLossPips
  const backtest = backtestQuery.data?.result ?? backtestQuery.data
  const backtestReturn = percentageOfInitialCapital(backtest?.netPl, backtest?.startingBalance)
  const running = statusQuery.data?.status === 'running'
  const autoHyperoptRunning = autoHyperoptQuery.data?.queue.status === 'running'
    || autoHyperoptQuery.data?.queue.status === 'queued'
  const backtestRunning = Boolean(
    backtestJobId
    && backtestQuery.data?.status !== 'completed'
    && backtestQuery.data?.status !== 'failed',
  )
  const researchBusy = running
    || autoObjectiveRun?.status === 'running'
    || ['queued', 'running'].includes(manualWorkflowQuery.data?.status ?? '')
    || backtestRunning
    || hyperoptMutation.isPending
    || backtestMutation.isPending
    || downloadMutation.isPending
    || clearCacheMutation.isPending
    || autoHyperoptRunning
  const strategies = strategiesQuery.data ?? []
  const pairKey = pair.replace(/\//g, '_').toUpperCase()
  const activePairStrategy = setupQuery.data?.pairStrategies[pairKey]
  const activePairTimeframe = setupQuery.data?.pairTimeframes[pairKey]
  const dateRangeValid = Boolean(dateRange.startDate && dateRange.endDate)
    && dateRange.startDate <= dateRange.endDate
  const selectedDateCount = dateRangeValid
    ? Math.floor(
      (Date.parse(`${dateRange.endDate}T00:00:00Z`) - Date.parse(`${dateRange.startDate}T00:00:00Z`))
      / 86_400_000,
    ) + 1
    : 0
  const effectiveSpread = spreadOverride?.pair === pair
    ? spreadOverride.value
    : quoteQuery.data?.spread ?? ''
  const costValues = [effectiveSpread, slippage, financingRatePerDay, commissionRatePercent]
  const costSettingsValid = costValues.every((value) => value.trim() !== ''
    && Number.isFinite(Number(value))
    && Number(value) >= 0)
  const selectedPositionSize = positionSizeMode === 'units' ? unitSize : accountAmount
  const positionSizeValid = positionSizeMode === 'risk'
    || (selectedPositionSize.trim() !== ''
      && Number.isFinite(Number(selectedPositionSize))
      && Number(selectedPositionSize) > 0)
  const riskFraction = setupQuery.data?.riskFraction ?? '0.01'
  const stopLossValue = stopLossMode === 'pips'
    ? stopLossPips
    : stopLossMode === 'percent'
      ? stopLossPercent
      : stopLossMoney
  const stopLossValid = Number.isFinite(Number(stopLossValue)) && Number(stopLossValue) > 0
  const backtestStopLossValue = stopLossMode === 'pips'
    ? backtestStopLossPips
    : stopLossValue
  const backtestStopLossValid = Number.isFinite(Number(backtestStopLossValue))
    && Number(backtestStopLossValue) > 0
  const hyperoptStopLossValid = stopDistanceMode === 'automatic' || stopLossValid
  const mtfDerivation = deriveMtfTimeframes(timeframe)
  const mtfMatchedLevel = matchMtfLevel({
    useMacro: mtfUseMacro,
    useMeso: mtfUseMeso,
    zoneAtr: mtfZoneAtr,
    enterThreshold: mtfEnter,
    exitThreshold: mtfExit,
    cooldownBars: mtfCooldown,
    adxFilter: mtfAdxFilter,
    adxThreshold: mtfAdxThreshold,
  })
  const mtfIsCustom = mtfMatchedLevel === null
  const mtfLevel = mtfMatchedLevel ?? mtfLevelPick
  const applyMtfLevel = (level: number) => {
    const preset = MTF_LEVELS[level - 1]
    if (!preset) return
    setMtfLevelPick(level)
    setMtfUseMacro(preset.values.useMacro)
    setMtfUseMeso(preset.values.useMeso)
    setMtfZoneAtr(preset.values.zoneAtr)
    setMtfEnter(preset.values.enterThreshold)
    setMtfExit(preset.values.exitThreshold)
    setMtfCooldown(preset.values.cooldownBars)
    setMtfAdxFilter(preset.values.adxFilter)
    setMtfAdxThreshold(preset.values.adxThreshold)
  }
  const mtfFilterValid = !mtfEnabled || (mtfDerivation.ok && mtfExit < mtfEnter
    && mtfZoneAtr >= 0.1 && mtfZoneAtr <= 3)
  const mtfFilter: MtfFilterSettings = {
    enabled: mtfEnabled,
    useMacro: mtfUseMacro,
    useMeso: mtfUseMeso,
    zoneAtr: mtfZoneAtr,
    enterThreshold: mtfEnter,
    exitThreshold: mtfExit,
    cooldownBars: mtfCooldown,
    adxFilter: mtfAdxFilter,
    adxThreshold: mtfAdxThreshold,
    session: mtfSession,
  }

  useEffect(() => {
    if (backtestQuery.data?.status === 'completed') {
      void queryClient.invalidateQueries({ queryKey: ['candle-cache', pair, timeframe] })
    }
  }, [backtestQuery.data?.status, pair, queryClient, timeframe])

  const runResearch = () => {
    const history = {
      historyMode: 'date_range' as const,
      historyValue: 0,
      steps: 0,
      ...dateRange,
    }
    backtestMutation.mutate({
      pair,
      timeframe,
      strategyClass,
      ...history,
      spread: effectiveSpread,
      slippage,
      financingRatePerDayPercent: financingRatePerDay,
      commissionRatePercent,
      positionSizeMode,
      positionSize: positionSizeMode === 'risk' ? null : selectedPositionSize,
      stopLossMode,
      stopLossValue: backtestStopLossValue,
      mtfFilter,
    })
  }

  const createOptimizationPayload = (objective: string) => ({
    pair,
    timeframe,
    strategyClass,
    steps: 0,
    historyMode: 'date_range' as const,
    historyValue: 0,
    ...dateRange,
    attempts,
    workers: selectedWorkers,
    hyperoptLoss: objective,
    spread: effectiveSpread,
    slippage,
    financingRatePerDayPercent: financingRatePerDay,
    commissionRatePercent,
    positionSizeMode,
    positionSize: selectedPositionSize,
    stopDistanceMode,
    trailingStopLoss,
    optimizeRoi,
    analyzePerEpoch,
    mtfFilter,
    stopLossMode: stopDistanceMode === 'automatic' ? 'pips' : stopLossMode,
    stopLossValue: stopDistanceMode === 'automatic' ? stopLossPips : stopLossValue,
  })

  const runOptimization = () => {
    hyperoptMutation.mutate(createOptimizationPayload(lossFunction))
  }

  const runServerAutomaticObjectives = () => {
    const objectives = lossFunctionsQuery.data?.options ?? []
    if (!objectives.length) return
    setBatchWorkflowError('')
    void startManualHyperoptWorkflow({
      mode: 'objective',
      objectives,
      ...createOptimizationPayload(objectives[0]),
    }).then(() => {
      void manualWorkflowQuery.refetch()
    }).catch((error) => setBatchWorkflowError(error instanceof Error ? error.message : 'Could not start Auto Objective'))
  }

  const runPairBatchHyperopt = () => {
    if (!selectedBatchPairs.length) return
    setBatchWorkflowError('')
    setBatchWorkflowStarting(true)
    void Promise.allSettled(selectedBatchPairs.map((selectedPair) => getMarketQuote(selectedPair)))
      .then(async (quoteResults) => {
        const pairSpreads: Record<string, number> = {}
        const quoteErrors: string[] = []
        quoteResults.forEach((result, index) => {
          const selectedPair = selectedBatchPairs[index]
          if (result.status === 'rejected') {
            quoteErrors.push(selectedPair)
            return
          }
          const spread = Number(result.value.spread)
          if (Number.isFinite(spread) && spread >= 0) {
            pairSpreads[selectedPair] = spread
          } else {
            quoteErrors.push(selectedPair)
          }
        })
        if (Object.keys(pairSpreads).length === 0) {
          throw new Error(`No valid broker spread was available for: ${quoteErrors.join(', ')}`)
        }
        const runnablePairs = selectedBatchPairs.filter((selectedPair) => pairSpreads[selectedPair] !== undefined)
        await startManualHyperoptWorkflow({
          mode: 'pairs',
          pairs: runnablePairs.map((selectedPair) => ({
            pair: selectedPair,
            timeframe,
            strategyClass,
          })),
          pairSpreads,
          quoteErrors,
          ...createOptimizationPayload(lossFunction),
        })
        if (quoteErrors.length > 0) {
          setBatchWorkflowError(`Broker spread unavailable; skipped: ${quoteErrors.join(', ')}`)
        }
        await manualWorkflowQuery.refetch()
      })
      .catch((error) => {
        setBatchWorkflowError(error instanceof Error ? error.message : 'Could not start Hyperopt All Pairs')
      })
      .finally(() => setBatchWorkflowStarting(false))
  }

  const stopOptimization = () => {
    if (['queued', 'running', 'stopped'].includes(manualWorkflowQuery.data?.status ?? '')) {
      void stopManualHyperoptWorkflow().then(() => {
        void manualWorkflowQuery.refetch()
      })
    }
    if (autoObjectiveRun?.status === 'running') {
      autoObjectiveCancelledRef.current = true
      setAutoObjectiveRun((current) => current ? { ...current, cancelRequested: true } : current)
      if (autoObjectiveJobRunningRef.current) {
        stopMutation.mutate(autoObjectiveScopeRef.current ?? undefined)
      }
      return
    }
    stopMutation.mutate()
  }

  const clearSelectedCache = () => {
    if (!window.confirm(`Clear all cached ${timeframe} candles for ${pair}?`)) return
    clearCacheMutation.mutate()
  }

  const timeframeOptions = TIMEFRAMES

  return (
    <>
      <header className="topbar">
        <div>
          <p className="eyebrow">STRATEGY OPTIMIZATION</p>
          <h2>Hyperopt &amp; approval</h2>
        </div>
        <span className="pill neutral">Approval required before execution</span>
      </header>

      {autoHyperoptRunning && (
        <section className="auto-hyperopt-running" role="status" aria-live="polite">
          <span className="auto-hyperopt-pulse" />
          <div>
            <strong>
              Scheduled Hyperopt is running
              {autoHyperoptQuery.data?.queue.activePair
                ? ` · ${autoHyperoptQuery.data.queue.activePair}`
                : ''}
            </strong>
            <p>Manual Hyperopt and Backtests are disabled until the automatic queue finishes.</p>
          </div>
        </section>
      )}
      {autoHyperoptQuery.isError && (
        <p className="auto-hyperopt-status-warning" role="status">
          Automatic queue status could not be checked. Server-side safeguards remain active.
        </p>
      )}

      <section className="content-grid hyperopt-research-parent" aria-label="Research setup">
        <div className="panel hyperopt-scope-panel">
          <div className="panel-header compact">
            <div><p className="eyebrow">🧭 Scope</p><h3>Choose research inputs</h3></div>
            <span className="hyperopt-step-badge step-1" aria-label="Step 1">1️⃣ <strong>Step 1</strong></span>
          </div>
          <div className="settings-grid hyperopt-scope-fields">
            <label className="field-block">
              <span>💱 Pair</span>
              <select value={pair} onChange={(event) => setPair(event.target.value)}>
                {(pairs.length ? pairs : ['EUR/USD']).map((item) => <option key={item}>{item}</option>)}
              </select>
              <small className="pair-description" aria-live="polite">
                {describePair(quoteQuery.data, pair, quoteQuery.isPending)}
              </small>
              {activePairStrategy && (
                <small className="hyperopt-active-pair-strategy" aria-live="polite">
                  ✅ Active strategy: {activePairStrategy}
                  {activePairTimeframe ? ` · ⏱️ ${activePairTimeframe}` : ' · timeframe unavailable'}
                </small>
              )}
            </label>
            <label className="field-block">
              <span>⏱️ Timeframe</span>
              <select value={timeframe} onChange={(event) => setTimeframe(event.target.value)}>
                {timeframeOptions.map((item) => <option key={item}>{item}</option>)}
              </select>
            </label>
            <label className="field-block">
              <span>🧠 Strategy</span>
              <select value={strategyClass} onChange={(event) => setStrategyClass(event.target.value)}>
                {strategies.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}
              </select>
            </label>
          </div>
          <section className="hyperopt-date-range" aria-labelledby="hyperopt-date-range-title">
            <div className="hyperopt-date-range-heading">
              <div>
                <h4 id="hyperopt-date-range-title">📅 Research date range</h4>
                <p>Choose the UTC candle history used by Backtest and Hyperopt.</p>
              </div>
              <span className="hyperopt-date-range-timezone">🌐 UTC</span>
            </div>
            <div className="hyperopt-date-fields">
              <label className="field-block">
                <span>🟢 Start date</span>
                <input
                  type="date"
                  value={dateRange.startDate}
                  max={dateRange.endDate || undefined}
                  onChange={(event) => setDateRange((current) => ({ ...current, startDate: event.target.value }))}
                />
                <small>First UTC day included</small>
              </label>
              <label className="field-block">
                <span>🏁 End date</span>
                <input
                  type="date"
                  value={dateRange.endDate}
                  min={dateRange.startDate || undefined}
                  onChange={(event) => setDateRange((current) => ({ ...current, endDate: event.target.value }))}
                />
                <small>Last UTC day included</small>
              </label>
            </div>
            <div className="hyperopt-date-range-summary" aria-live="polite">
              <span>🗓️ Selected window</span>
              {dateRangeValid ? (
                <>
                  <strong>{formatDateRangeDate(dateRange.startDate)} <span aria-hidden="true">→</span> {formatDateRangeDate(dateRange.endDate)}</strong>
                  <small>{selectedDateCount.toLocaleString()} calendar days · both dates included</small>
                </>
              ) : (
                <strong className="hyperopt-date-range-invalid">Choose a valid start and end date.</strong>
              )}
            </div>
          </section>
          <section className="hyperopt-cache-summary" aria-label="Cached candle data">
            <div className="hyperopt-cache-heading">
              <strong>🧊 Cached {timeframe} candles · {pair}</strong>
              {cacheQuery.isLoading ? (
                <span>Checking cache…</span>
              ) : cacheQuery.data ? (
                <span>
                  {cacheQuery.data.candles.toLocaleString()} candles
                  {' · '}{cacheQuery.data.cachedRanges} cached range{cacheQuery.data.cachedRanges === 1 ? '' : 's'}
                </span>
              ) : (
                <span>No cache information available</span>
              )}
            </div>
            {cacheQuery.data?.from && cacheQuery.data.to && (
              <small className="hyperopt-cache-coverage">
                📍 Coverage: {formatUtcDateTime(cacheQuery.data.from)} – {formatUtcDateTime(cacheQuery.data.to)}
              </small>
            )}
            {cacheQuery.data?.ranges.map((range) => (
              <small className="hyperopt-cache-range" key={range.key}>
                {range.kind === 'range' ? '📆 Date range' : '🕘 Recent cache'} · {range.candles.toLocaleString()} candles
                {range.from && range.to
                  ? ` · ${formatUtcDateTime(range.from)} – ${formatUtcDateTime(range.to)}`
                  : ''}
              </small>
            ))}
          </section>
          {cacheQuery.error && <p role="alert">Cache inventory unavailable: {cacheQuery.error.message}</p>}
          {downloadMutation.error && <p role="alert">Data download failed: {downloadMutation.error.message}</p>}
          {downloadMutation.data && (
            <p aria-live="polite">
              Downloaded {downloadMutation.data.candles.toLocaleString()} {downloadMutation.data.timeframe} candles for {downloadMutation.data.pair}
              {' '}({downloadMutation.data.startDate} through {downloadMutation.data.endDate}; available through {formatUtcDateTime(downloadMutation.data.effectiveEnd)}).
            </p>
          )}
          {clearCacheMutation.error && <p role="alert">Cache clear failed: {clearCacheMutation.error.message}</p>}
          {clearCacheMutation.data && (
            <p aria-live="polite">Removed {clearCacheMutation.data.removedRanges} cached range(s) for {clearCacheMutation.data.pair} · {clearCacheMutation.data.timeframe}.</p>
          )}
          {(strategiesQuery.isError || lossFunctionsQuery.isError) && (
            <p role="alert">Optimization inputs could not be loaded from the API.</p>
          )}
          {!strategies.length && !strategiesQuery.isLoading && (
            <p role="alert">No strategies are available. Add a valid strategy before starting research.</p>
          )}
          <div className="hyperopt-scope-actions">
            <button
              className="primary-action"
              type="button"
              onClick={() => downloadMutation.mutate({ pair, timeframe, ...dateRange })}
              disabled={!scopeEnabled || !dateRangeValid || researchBusy}
            >
              {downloadMutation.isPending ? '⏳ Downloading candles…' : '⬇️ Download selected dates'}
            </button>
            <button
              className="secondary-action"
              type="button"
              onClick={clearSelectedCache}
              disabled={!cacheQuery.data?.cachedRanges || researchBusy}
            >
              {clearCacheMutation.isPending ? '⏳ Clearing cache…' : '🧹 Clear pair & timeframe cache'}
            </button>
          </div>
        </div>

        <div className="panel research-panel hyperopt-backtest-panel">
          <div className="panel-header compact hyperopt-backtest-header">
            <div><p className="eyebrow">🧪 Research · 01</p><h3>📊 Backtest</h3></div>
            <button className="primary-action" type="button" onClick={runResearch} disabled={!scopeEnabled || !dateRangeValid || !costSettingsValid || !positionSizeValid || !backtestStopLossValid || !mtfFilterValid || quoteQuery.isPending || quoteQuery.isError || setupQuery.isPending || setupQuery.isError || researchBusy}>
              {backtestMutation.isPending || backtestRunning ? '⏳ Backtest running…' : '▶️ Run backtest'}
            </button>
          </div>
          <p>{pair} · {timeframe} · {strategyClass || 'Select a strategy'}</p>
          <section className="cost-position-parent-panel" aria-label="Backtest execution settings">
            <div className="cost-position-panel-heading">
              <span className="cost-position-icon" aria-hidden="true">💱</span>
              <div>
                <strong>Trading costs & position sizing</strong>
                <small>🔧 Shared execution settings</small>
              </div>
            </div>
            <div className="settings-grid cost-position-settings-grid">
            <label className="field-block">
              <span>💱 Spread (price units)</span>
              <input
                type="number"
                min="0"
                step="any"
                value={effectiveSpread}
                onChange={(event) => setSpreadOverride({ pair, value: event.target.value })}
              />
              <small>Default: current broker spread ({quoteQuery.data?.spread ?? 'loading'}). Applied as half-spread at entry and exit.</small>
            </label>
            <label className="field-block">
              <span>⚡ Slippage (price units)</span>
              <input type="number" min="0" step="any" value={slippage} onChange={(event) => setSlippage(event.target.value)} />
              <small>Default: 0. Applied adversely at entry and exit.</small>
            </label>
            <label className="field-block">
              <span>📅 Financing rate per day (%)</span>
              <input type="number" min="0" step="any" value={financingRatePerDay} onChange={(event) => setFinancingRatePerDay(event.target.value)} />
              <small>Default: 0. Debited from longs and credited to shorts.</small>
            </label>
            <label className="field-block">
              <span>💰 Commission per side (%)</span>
              <input type="number" min="0" step="any" value={commissionRatePercent} onChange={(event) => setCommissionRatePercent(event.target.value)} />
              <small>Default: 0. Charged on notional at entry and exit.</small>
            </label>
            <label className="field-block">
              <span>⚖️ Initial position sizing</span>
              <select value={positionSizeMode} onChange={(event) => setPositionSizeMode(event.target.value as typeof positionSizeMode)}>
                <option value="risk">Risk-based (default)</option>
                <option value="units">Fixed units</option>
                <option value="account_amount">Fixed amount in account currency</option>
              </select>
              <small>Default: risk-based, {Number(riskFraction) * 100}% of account balance. Size follows the selected pip/percent stop; money stops use the default 25-pip sizing distance.</small>
            </label>
            {positionSizeMode === 'units' && (
              <label className="field-block">
                <span>Initial size (units)</span>
                <input type="number" min="1" step="1" value={unitSize} onChange={(event) => setUnitSize(event.target.value)} />
                <small>Default: 1,000 units. Rounded down to instrument precision.</small>
              </label>
            )}
            {positionSizeMode === 'account_amount' && (
              <label className="field-block">
                <span>💵 Initial notional ({quoteQuery.data?.accountCurrency ?? 'account currency'})</span>
                <input type="number" min="0.01" step="any" value={accountAmount} onChange={(event) => setAccountAmount(event.target.value)} />
                <small>Default: 1,000 {quoteQuery.data?.accountCurrency ?? 'account currency'}, converted to units using live currency conversion.</small>
              </label>
            )}
            </div>
          </section>
          <div className="settings-grid stop-loss-settings-grid">
            <label className="field-block">
              <span>
                {approvedTrailingStopLossMatches
                  ? 'Stop distance (approved trailing stop overrides this value)'
                  : 'Static stop loss'}
              </span>
              <select value={stopLossMode} onChange={(event) => setStopLossMode(event.target.value as typeof stopLossMode)}>
                <option value="pips">Pips</option>
                <option value="percent">Percent of entry price</option>
                <option value="money">Money ({quoteQuery.data?.accountCurrency ?? 'account currency'})</option>
              </select>
              <small>Static per-trade setting; not optimized. Defaults: 25 pips, 0.5% of entry price, or 50 {quoteQuery.data?.accountCurrency ?? 'account currency'}.</small>
            </label>
            <label className="field-block">
              <span>
                {stopLossMode === 'pips' ? 'Stop distance (pips)' : stopLossMode === 'percent' ? 'Stop distance (% of entry)' : `Maximum price-loss (${quoteQuery.data?.accountCurrency ?? 'account currency'})`}
              </span>
              <input
                type="number"
                min="0.000001"
                step="any"
                value={stopLossMode === 'pips' ? backtestStopLossPips : stopLossValue}
                onChange={(event) => {
                  if (stopLossMode === 'pips') {
                    setBacktestStopLossPipsOverride({
                      scope: backtestStopLossScope,
                      value: event.target.value,
                    })
                  }
                  else if (stopLossMode === 'percent') setStopLossPercent(event.target.value)
                  else setStopLossMoney(event.target.value)
                }}
              />
              <small>
                {approvedTrailingStopLossMatches && approvedHyperopt?.stopLoss
                  ? `This Backtest uses the approved Hyperopt trailing stop: ${formatTrailingStopLoss(approvedHyperopt.stopLoss)}.`
                  : stopLossMode === 'pips' && reportStopLossPips
                  ? `Default from Hyperopt result: ${reportStopLossPips} pips.`
                  : stopLossMode === 'money'
                  ? 'Default: 50. Converted to a price distance after position size and currency conversion; commissions and financing are additional costs.'
                  : `Default: ${stopLossMode === 'pips' ? '25 pips' : '0.5% of entry price'}.`}
                {stopLossMode === 'money' && positionSizeMode === 'risk' ? ' Risk-based volume still uses the default 25-pip sizing distance.' : ''}
              </small>
            </label>
          </div>
          {quoteQuery.error && <p role="alert">Could not load the default broker spread: {quoteQuery.error.message}</p>}
          {setupQuery.error && <p role="alert">Could not load the account risk default: {setupQuery.error.message}</p>}
          {backtest && (
            <div className="bullet-list">
              <div><span>Status</span><strong>{backtest.status}</strong></div>
              <div><span>Net P/L</span><strong>{backtest.netPl ?? '—'}</strong></div>
              <div><span>Trades</span><strong>{backtest.trades ?? '—'}</strong></div>
              <div>
                <span>Win rate</span>
                <strong className={`metric-value ${metricTone(backtest.winRate, 'win-rate', backtest.trades)}`}>
                  {formatPercent(backtest.winRate)}
                </strong>
              </div>
              <div>
                <span>Return on initial capital</span>
                <strong className={`metric-value ${metricTone(backtestReturn ?? undefined, 'return')}`}>
                  {formatPercent(backtestReturn ?? undefined, true)}
                </strong>
              </div>
              <div><span>Max drawdown</span><strong>{backtest.maxDrawdown ?? '—'}</strong></div>
              {backtest.execution && (
                <div><span>Applied assumptions</span><strong>
                  Spread {backtest.execution.spread} · Slippage {backtest.execution.slippage} · Financing {backtest.execution.financingRatePerDayPercent}%/day · Commission {backtest.execution.commissionRatePercent}%/side · Size {backtest.execution.positionSizeMode === 'risk' ? `risk-based (${Number(backtest.execution.riskFraction) * 100}%)` : `${backtest.execution.positionSize} ${backtest.execution.positionSizeUnit}`}
                </strong></div>
              )}
              {backtest.execution && (
                <div>
                  <span>{backtest.execution.trailingStopLoss ? 'Trailing stop loss' : 'Static stop loss'}</span>
                  <strong>
                    {backtest.execution.trailingStopLoss
                      ? `Enabled · ${backtest.execution.stopLossValue} ${backtest.execution.stopLossUnit}`
                      : 'Disabled'}
                    {backtest.execution.configSource === 'approved-hyperopt'
                      ? ' · approved Hyperopt'
                      : ' · Backtest settings'}
                    {backtest.execution.stopLossOptimized ? ' · optimized' : ''}
                  </strong>
                </div>
              )}
              {backtest.execution && (
                <div>
                  <span>Applied exit behavior</span>
                  <strong>
                    ROI {backtest.execution.useRoi ? 'enabled' : 'disabled'} · strategy exit signals {backtest.execution.useExitSignal ? 'enabled' : 'disabled'}
                    {backtest.execution.configSource === 'approved-hyperopt' ? ' · approved ROI' : ''}
                  </strong>
                </div>
              )}
              {backtest.execution && (
                <div>
                  <span>Multi-timeframe filter</span>
                  <strong>
                    {backtest.execution.mtfFilter?.enabled
                      ? `${mtfLabel(backtest.execution.mtfFilter)} · zone ${backtest.execution.mtfFilter.zoneAtr ?? 0.5} ATR`
                      : 'Disabled'}
                    {backtest.execution.configSource === 'approved-hyperopt'
                      ? ' · approved Hyperopt'
                      : ''}
                  </strong>
                </div>
              )}
              {backtest.warning && <div><span>Data note</span><strong>{backtest.warning}</strong></div>}
            </div>
          )}
          {backtest?.macroStateBreakdown && backtest.macroStateBreakdown.length > 0 && (
            <div className="mtf-breakdown">
              <h4>Performance by Macro state</h4>
              <table>
                <thead>
                  <tr><th>State</th><th>Trades</th><th>Wins</th><th>Win rate</th><th>Net P/L</th></tr>
                </thead>
                <tbody>
                  {backtest.macroStateBreakdown.map((row) => (
                    <tr key={row.state}>
                      <td>{row.state.replace('_', ' ').toLowerCase()}</td>
                      <td>{row.trades}</td>
                      <td>{row.wins}</td>
                      <td>{row.winRate}%</td>
                      <td>{row.netPl}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {backtestQuery.data?.status === 'running' && (
            <p aria-live="polite">{backtestQuery.data.message} History {backtestQuery.data.historyProgress ?? 0}% · backtest {backtestQuery.data.backtestProgress ?? 0}%</p>
          )}
          {backtestQuery.data?.status === 'failed' && <p role="alert">Backtest failed: {backtestQuery.data.message}</p>}
          {backtestMutation.error && <p role="alert">Backtest request failed: {backtestMutation.error.message}</p>}
          {backtestQuery.error && <p role="alert">Backtest status failed: {backtestQuery.error.message}</p>}
        </div>

        <div className="panel research-panel hyperopt-optimization-panel">
          <div className="panel-header compact hyperopt-panel-header">
            <div>
              <p className="eyebrow">⚙️ Research · 02</p>
              <h3>🧠 Optimize strategy parameters</h3>
              <p className="hyperopt-panel-intro">Find stronger settings using historical market data and your selected objective.</p>
            </div>
            <div className="hyperopt-panel-header-actions">
              <span className="pill neutral">✨ Manual Hyperopt</span>
            </div>
          </div>
          <section className="cost-position-parent-panel" aria-label="Hyperopt execution settings">
            <div className="cost-position-panel-heading">
              <span className="cost-position-icon" aria-hidden="true">💱</span>
              <div>
                <strong>Trading costs & position sizing</strong>
                <small>🔧 Identical settings for every selected pair</small>
              </div>
              <span className="hyperopt-step-badge step-2" aria-label="Step 2">2️⃣ <strong>Step 2</strong></span>
            </div>
            <div className="settings-grid cost-position-settings-grid">
            <label className="field-block">
              <span>💱 Spread (price units)</span>
              <input type="number" min="0" step="any" value={effectiveSpread} onChange={(event) => setSpreadOverride({ pair, value: event.target.value })} />
              <small>Default: current broker spread ({quoteQuery.data?.spread ?? 'loading'}).</small>
            </label>
            <label className="field-block">
              <span>⚡ Slippage (price units)</span>
              <input type="number" min="0" step="any" value={slippage} onChange={(event) => setSlippage(event.target.value)} />
              <small>Default: 0.</small>
            </label>
            <label className="field-block">
              <span>📅 Financing rate per day (%)</span>
              <input type="number" min="0" step="any" value={financingRatePerDay} onChange={(event) => setFinancingRatePerDay(event.target.value)} />
              <small>Default: 0.</small>
            </label>
            <label className="field-block">
              <span>💰 Commission per side (%)</span>
              <input type="number" min="0" step="any" value={commissionRatePercent} onChange={(event) => setCommissionRatePercent(event.target.value)} />
              <small>Default: 0.</small>
            </label>
            <label className="field-block">
              <span>⚖️ Initial position sizing</span>
              <select value={positionSizeMode} onChange={(event) => setPositionSizeMode(event.target.value as typeof positionSizeMode)}>
                <option value="risk">Risk-based (default)</option>
                <option value="units">Fixed units</option>
                <option value="account_amount">Fixed amount in account currency</option>
              </select>
              <small>Default: risk-based, {Number(riskFraction) * 100}% of account balance. Size follows the selected pip/percent stop; money stops use the default 25-pip sizing distance.</small>
            </label>
            {positionSizeMode === 'units' && (
              <label className="field-block">
                <span>Initial size (units)</span>
                <input type="number" min="1" step="1" value={unitSize} onChange={(event) => setUnitSize(event.target.value)} />
                <small>Default: 1,000 units.</small>
              </label>
            )}
            {positionSizeMode === 'account_amount' && (
              <label className="field-block">
                <span>💵 Initial notional ({quoteQuery.data?.accountCurrency ?? 'account currency'})</span>
                <input type="number" min="0.01" step="any" value={accountAmount} onChange={(event) => setAccountAmount(event.target.value)} />
                <small>Default: 1,000 {quoteQuery.data?.accountCurrency ?? 'account currency'}.</small>
              </label>
            )}
            </div>
          </section>
          <div className="hyperopt-stop-distance-group">
              <div className="hyperopt-stop-distance-heading">
                <span aria-hidden="true">🛡️</span>
                <div>
                  <strong>Stop distance</strong>
                  <small>Choose how the protective stop is set for this optimization.</small>
                </div>
                <span className="hyperopt-step-badge step-3" aria-label="Step 3">3️⃣ <strong>Step 3</strong></span>
              </div>
              <div className="hyperopt-stop-distance-fields">
                <label className="field-block">
                  <span>⚙️ Stop distance mode</span>
                  <select value={stopDistanceMode} onChange={(event) => setStopDistanceMode(event.target.value as typeof stopDistanceMode)}>
                    <option value="static">Static</option>
                    <option value="automatic">Automatic (optimize with Hyperopt)</option>
                  </select>
                  <small>Automatic mode searches from 0.5× to 3× the training candles' median true range (minimum 0.1 pip) and saves the best result with the approved strategy.</small>
                </label>
                {stopDistanceMode === 'static' ? (
                  <>
                    <label className="field-block">
                      <span>📏 Static stop loss unit</span>
                      <select value={stopLossMode} onChange={(event) => setStopLossMode(event.target.value as typeof stopLossMode)}>
                        <option value="pips">Pips</option>
                        <option value="percent">Percent of entry price</option>
                        <option value="money">Money ({quoteQuery.data?.accountCurrency ?? 'account currency'})</option>
                      </select>
                      <small>Fixed per-trade stop distance; this value is not optimized.</small>
                    </label>
                    <label className="field-block">
                      <span>
                        🎯 {stopLossMode === 'pips' ? 'Stop distance (pips)' : stopLossMode === 'percent' ? 'Stop distance (% of entry)' : `Maximum price-loss (${quoteQuery.data?.accountCurrency ?? 'account currency'})`}
                      </span>
                      <input
                        type="number"
                        min="0.000001"
                        step="any"
                        value={stopLossValue}
                        onChange={(event) => {
                          if (stopLossMode === 'pips') setStopLossPips(event.target.value)
                          else if (stopLossMode === 'percent') setStopLossPercent(event.target.value)
                          else setStopLossMoney(event.target.value)
                        }}
                      />
                      <small>
                        {stopLossMode === 'money'
                          ? 'Default: 50. Converted to a price distance after position size and currency conversion; commissions and financing are additional costs.'
                          : `Default: ${stopLossMode === 'pips' ? '25 pips' : '0.5% of entry price'}.`}
                        {stopLossMode === 'money' && positionSizeMode === 'risk' ? ' Risk-based volume uses the default 25-pip sizing distance.' : ''}
                      </small>
                    </label>
                  </>
                ) : (
                  <div className="field-block hyperopt-stop-distance-auto">
                    <span>✨ Stop distance (pips)</span>
                    <strong>Selected automatically by Hyperopt for this pair</strong>
                  </div>
                )}
              </div>
            </div>
            <section className="hyperopt-exit-options-group" aria-labelledby="hyperopt-exit-options-title">
              <div className="hyperopt-exit-options-heading">
                <span aria-hidden="true">🎛️</span>
                <div>
                  <h4 id="hyperopt-exit-options-title">Exit behavior &amp; objective</h4>
                  <p>Choose the ROI and scoring settings. Strategy exit signals follow the strategy definition.</p>
                </div>
                <span className="hyperopt-step-badge step-4" aria-label="Step 4">4️⃣ <strong>Step 4</strong></span>
              </div>
              <div className="hyperopt-exit-options-fields">
                <label className="field-block hyperopt-exit-option hyperopt-exit-option--trailing">
                  <span>🛡️ Trailing stop loss</span>
                  <input
                    className="trailing-stop-checkbox"
                    type="checkbox"
                    checked={trailingStopLoss}
                    onChange={(event) => setTrailingStopLoss(event.target.checked)}
                  />
                  <small>
                    When enabled, Hyperopt evaluates a trailing stop using the selected stop distance. Approved trades use OANDA's native trailing-stop order; when disabled, the fixed stop loss remains in effect.
                  </small>
                </label>
                <label className="field-block hyperopt-exit-option hyperopt-exit-option--roi">
                  <span>💰 Include ROI in optimization</span>
                  <input
                    className="trailing-stop-checkbox"
                    type="checkbox"
                    checked={optimizeRoi}
                    onChange={(event) => setOptimizeRoi(event.target.checked)}
                  />
                  <small>
                    When enabled, Hyperopt searches ROI targets and includes the approved ROI schedule in Backtest and live trading. Disabled means ROI exits are off, regardless of the strategy default.
                  </small>
                </label>
                <label className="field-block hyperopt-exit-option hyperopt-exit-option--objective">
                  <span>🏆 Objective</span>
                  <select value={lossFunction} onChange={(event) => setLossFunction(event.target.value)}>
                    {(lossFunctionsQuery.data?.options ?? [lossFunction]).map((item) => (
                      <option key={item} value={item}>🏆 {formatHyperoptObjective(item)}</option>
                    ))}
                  </select>
                  <small>🎯 Choose how validation results are scored.</small>
                </label>
              </div>
            </section>
            <section className="hyperopt-mtf-group" aria-labelledby="hyperopt-mtf-title">
              <div className="hyperopt-mtf-heading">
                <div>
                  <h4 id="hyperopt-mtf-title">🧭 Multi-timeframe (top-down) filter</h4>
                  <p>Pick one entry timeframe. The zone (Meso) and trend (Macro) timeframes are derived automatically and use only closed higher-timeframe candles.</p>
                </div>
                <span className="hyperopt-step-badge step-5" aria-label="Step 5">5️⃣ <strong>Step 5</strong></span>
                <label className="hyperopt-mtf-toggle">
                  <span>Enable filter</span>
                  <input
                    className="trailing-stop-checkbox"
                    type="checkbox"
                    checked={mtfEnabled}
                    onChange={(event) => setMtfEnabled(event.target.checked)}
                  />
                </label>
              </div>
              {mtfEnabled && (
                <>
                  <ol className="mtf-ladder" aria-label="Derived timeframes">
                    <li className={`mtf-layer mtf-macro ${mtfUseMacro ? '' : 'mtf-layer-off'}`}>
                      <span className="mtf-layer-role">Macro · trend state</span>
                      <strong>{mtfDerivation.ok ? mtfDerivation.macro : '—'}</strong>
                      <small>{mtfUseMacro ? 'Gates direction and risk' : 'Disabled'}</small>
                    </li>
                    <li className={`mtf-layer mtf-meso ${mtfUseMeso ? '' : 'mtf-layer-off'}`}>
                      <span className="mtf-layer-role">Meso · zone</span>
                      <strong>{mtfDerivation.ok ? mtfDerivation.meso : '—'}</strong>
                      <small>{mtfUseMeso ? `Within ${mtfZoneAtr} ATR of a zone` : 'Disabled'}</small>
                    </li>
                    <li className="mtf-layer mtf-micro">
                      <span className="mtf-layer-role">Micro · entry</span>
                      <strong>{mtfDerivation.ok ? mtfDerivation.entry : timeframe.toUpperCase()}</strong>
                      <small>Your strategy timeframe</small>
                    </li>
                  </ol>
                  {mtfDerivation.ok && (
                    <p className="mtf-hint">
                      Macro needs about {mtfDerivation.warmupCandles.toLocaleString()} {mtfDerivation.entry} candles of history before the first valid signal. Pick a start date accordingly.
                    </p>
                  )}
                  <div className="mtf-level mtf-has-tip">
                    <div className="mtf-level-head">
                      <label htmlFor="mtf-level-slider">Entry strictness</label>
                      <span className={`mtf-level-badge ${mtfIsCustom ? 'mtf-level-custom' : ''}`}>
                        {mtfIsCustom ? `Custom (closest: ${MTF_LEVELS[mtfLevel - 1].name})` : `Level ${mtfLevel} · ${MTF_LEVELS[mtfLevel - 1].name}`}
                      </span>
                    </div>
                    <input
                      id="mtf-level-slider"
                      className="mtf-level-slider"
                      type="range"
                      min="1"
                      max="5"
                      step="1"
                      value={mtfLevel}
                      aria-describedby={mtfTipId('level')}
                      aria-valuetext={`Level ${mtfLevel}, ${MTF_LEVELS[mtfLevel - 1].name}`}
                      onChange={(event) => applyMtfLevel(Number(event.target.value))}
                    />
                    <div className="mtf-level-scale" aria-hidden="true">
                      <span>Easier · more trades</span>
                      <span>Stricter · fewer trades</span>
                    </div>
                    <small>{MTF_LEVELS[mtfLevel - 1].summary}</small>
                    <MtfTip tip="level" />
                  </div>
                  <div className="hyperopt-mtf-fields">
                    <label className="mtf-check mtf-has-tip">
                      <input
                        className="trailing-stop-checkbox"
                        type="checkbox"
                        checked={mtfUseMacro}
                        aria-describedby={mtfTipId('macro')}
                        onChange={(event) => setMtfUseMacro(event.target.checked)}
                      />
                      <span>Use Macro trend filter<small>Blocks entries in TRANSITION and against the trend.</small></span>
                      <MtfTip tip="macro" />
                    </label>
                    <label className="mtf-check mtf-has-tip">
                      <input
                        className="trailing-stop-checkbox"
                        type="checkbox"
                        checked={mtfUseMeso}
                        aria-describedby={mtfTipId('meso')}
                        onChange={(event) => setMtfUseMeso(event.target.checked)}
                      />
                      <span>Use Meso zone filter<small>Requires price near EMA(50), a swing or the previous day/week high/low.</small></span>
                      <MtfTip tip="meso" />
                    </label>
                    <label className="field-block mtf-has-tip">
                      <span>Zone distance (ATR)</span>
                      <input
                        type="number"
                        min="0.1"
                        max="3"
                        step="0.1"
                        value={mtfZoneAtr}
                        disabled={!mtfUseMeso}
                        aria-describedby={mtfTipId('zone')}
                        onChange={(event) => setMtfZoneAtr(Number(event.target.value))}
                      />
                      <small>Allowed 0.1 - 3.</small>
                      <MtfTip tip="zone" />
                    </label>
                    <label className="field-block mtf-has-tip">
                      <span>Trading session</span>
                      <select value={mtfSession} aria-describedby={mtfTipId('session')} onChange={(event) => setMtfSession(event.target.value as MtfSession)}>
                        {MTF_SESSIONS.map((item) => (
                          <option key={item.value} value={item.value}>{item.label}</option>
                        ))}
                      </select>
                      <MtfTip tip="session" />
                    </label>
                  </div>
                  <details className="mtf-advanced">
                    <summary>Advanced Macro settings</summary>
                    <div className="hyperopt-mtf-fields">
                      <label className="field-block mtf-has-tip">
                        <span>Enter trend at |score| ≥</span>
                        <input type="number" min="2" max="4" step="1" value={mtfEnter} aria-describedby={mtfTipId('enter')} onChange={(event) => setMtfEnter(Number(event.target.value))} />
                        <MtfTip tip="enter" />
                      </label>
                      <label className="field-block mtf-has-tip">
                        <span>Leave trend at |score| ≤</span>
                        <input type="number" min="1" max="3" step="1" value={mtfExit} aria-describedby={mtfTipId('exit')} onChange={(event) => setMtfExit(Number(event.target.value))} />
                        <MtfTip tip="exit" />
                      </label>
                      <label className="field-block mtf-has-tip">
                        <span>Cooldown after state change (bars)</span>
                        <input type="number" min="0" max="20" step="1" value={mtfCooldown} aria-describedby={mtfTipId('cooldown')} onChange={(event) => setMtfCooldown(Number(event.target.value))} />
                        <MtfTip tip="cooldown" />
                      </label>
                      <label className="mtf-check mtf-has-tip">
                        <input className="trailing-stop-checkbox" type="checkbox" checked={mtfAdxFilter} aria-describedby={mtfTipId('adx')} onChange={(event) => setMtfAdxFilter(event.target.checked)} />
                        <span>ADX regime filter<small>No trades while Macro ADX(14) is below the threshold.</small></span>
                        <MtfTip tip="adx" />
                      </label>
                      <label className="field-block mtf-has-tip">
                        <span>ADX threshold</span>
                        <input type="number" min="5" max="50" step="1" value={mtfAdxThreshold} disabled={!mtfAdxFilter} aria-describedby={mtfTipId('adxThreshold')} onChange={(event) => setMtfAdxThreshold(Number(event.target.value))} />
                        <MtfTip tip="adxThreshold" />
                      </label>
                    </div>
                  </details>
                </>
              )}
            </section>
            {!mtfFilterValid && (
              <p className="field-block" role="alert">
                {mtfDerivation.ok ? 'Exit threshold must be lower than the enter threshold.' : mtfDerivation.error}
              </p>
            )}
          {quoteQuery.error && <p role="alert">Could not load the default broker spread: {quoteQuery.error.message}</p>}
          {setupQuery.error && <p role="alert">Could not load the account risk default: {setupQuery.error.message}</p>}
          {statusQuery.data?.error && <p role="alert">Hyperopt failed: {statusQuery.data.error}</p>}
          {hyperoptMutation.error && <p role="alert">Hyperopt request failed: {hyperoptMutation.error.message}</p>}
          {statusQuery.error && <p role="alert">Hyperopt status failed: {statusQuery.error.message}</p>}
          {stopMutation.error && <p role="alert">Stop request failed: {stopMutation.error.message}</p>}
          <div className="hyperopt-action-bar">
            <div className="hyperopt-action-heading">
              <div className="hyperopt-action-copy">
                <div className="hyperopt-ready-row">
                  <strong>{running || autoObjectiveRun?.status === 'running' || ['queued', 'running'].includes(manualWorkflowQuery.data?.status ?? '') ? '🔄 Optimization in progress' : '🚀 Ready to optimize?'}</strong>
                  <span className="hyperopt-step-badge step-6" aria-label="Step 6">6️⃣ <strong>Step 6</strong></span>
                </div>
                <small>
                  {running
                    ? 'Stop the current run if you need to change course.'
                    : 'Choose the run size.'}
                </small>
              </div>
              <div className="hyperopt-run-settings">
                <div className="field-block">
                  <span>🔁 Attempts</span>
                  <input type="number" min="1" max="900" value={attempts} onChange={(event) => setAttempts(Number(event.target.value))} />
                  <label className="hyperopt-analyze-toggle">
                    <span>⚡ Analyze indicators per epoch</span>
                    <input
                      type="checkbox"
                      checked={analyzePerEpoch}
                      onChange={(event) => setAnalyzePerEpoch(event.target.checked)}
                    />
                    <small>Enable</small>
                  </label>
                </div>
                <label className="field-block">
                  <span>🖥️ CPU worker processes</span>
                  <select value={selectedWorkers} onChange={(event) => setWorkers(Number(event.target.value))}>
                    {Array.from({ length: availableWorkers }, (_, index) => index + 1).map((count) => (
                      <option key={count} value={count}>{count}</option>
                    ))}
                  </select>
                  <small>
                    {availableWorkers} available. Manual runs can use all available CPU cores.
                  </small>
                </label>
              </div>
            </div>
            <details className="hyperopt-batch-selector">
              <summary>🎯 Choose pairs for sequential Hyperopt</summary>
              <div className="hyperopt-batch-pairs" role="group" aria-label="Pairs to Hyperopt sequentially">
                {pairs.map((selectedPair) => (
                  <label key={selectedPair}>
                    <input
                      type="checkbox"
                      checked={selectedBatchPairs.includes(selectedPair)}
                      onChange={(event) => setSelectedBatchPairs((current) => (
                        event.target.checked
                          ? [...current.filter((item) => item !== selectedPair), selectedPair]
                          : current.filter((item) => item !== selectedPair)
                      ))}
                    />
                    <span>{selectedPair}</span>
                  </label>
                ))}
              </div>
              <small>📅 Every pair uses the historical date range above. Missing data is downloaded first; errors do not stop the sequence.</small>
            </details>
            {manualWorkflowQuery.data && manualWorkflowQuery.data.status !== 'idle' && (
              <div className={`hyperopt-workflow-status ${manualWorkflowQuery.data.status}`} aria-live="polite">
                <div>
                  <strong>
                    {manualWorkflowQuery.data.status === 'running' || manualWorkflowQuery.data.status === 'queued'
                      ? manualWorkflowQuery.data.mode === 'objective'
                        ? '🏆 Auto Objective workflow'
                        : '🎯 Sequential pair Hyperopt'
                      : manualWorkflowQuery.data.status === 'completed'
                        ? '✅ Workflow completed'
                        : manualWorkflowQuery.data.status === 'stopped'
                          ? '🛑 Workflow stopped'
                          : '⚠️ Workflow stopped with issues'}
                  </strong>
                  <span>
                    {manualWorkflowQuery.data.position ?? 0}/{manualWorkflowQuery.data.total ?? 0}
                    {manualWorkflowQuery.data.currentPair ? ` · ${manualWorkflowQuery.data.currentPair}` : ''}
                    {manualWorkflowQuery.data.currentObjective ? ` · ${formatHyperoptObjective(manualWorkflowQuery.data.currentObjective)}` : ''}
                  </span>
                </div>
                <small>{manualWorkflowQuery.data.phase ? `Phase: ${manualWorkflowQuery.data.phase}` : manualWorkflowQuery.data.message}</small>
                {manualWorkflowQuery.data.results.length > 0 && (
                  <progress
                    max={manualWorkflowQuery.data.total ?? 1}
                    value={Math.min(manualWorkflowQuery.data.results.length, manualWorkflowQuery.data.total ?? 1)}
                    aria-label="Workflow progress"
                  />
                )}
              </div>
            )}
            {running && statusQuery.data && (
              <div className="hyperopt-run-progress" aria-live="polite">
                <div className="hyperopt-run-progress-label">
                  <span>📊 Progress: {completedAttempts} / {totalAttempts} attempts</span>
                  <strong>{Math.round(progressPercent)}%</strong>
                </div>
                <div className="hyperopt-run-eta" role="status">
                  <span>⏱️ Estimated time remaining</span>
                  <strong>
                    {estimatedRemainingSeconds === null
                      ? '⏳ Calculating…'
                      : `⌛ ${formatApproxDuration(estimatedRemainingSeconds)}`}
                  </strong>
                </div>
                <progress
                  className="hyperopt-progress-bar"
                  max="100"
                  value={progressPercent}
                  aria-label="Hyperopt attempts progress"
                />
              </div>
            )}
            {autoObjectiveRun && (
              <p
                className={`hyperopt-auto-objective-status ${autoObjectiveRun.status}`}
                aria-live="polite"
                role={autoObjectiveRun.status === 'failed' ? 'alert' : undefined}
              >
                {autoObjectiveRun.status === 'running'
                  ? `🏆 Auto Objective ${autoObjectiveRun.currentIndex}/${autoObjectiveRun.total}: ${formatHyperoptObjective(autoObjectiveRun.currentObjective)} · settings captured for this sequence`
                  : autoObjectiveRun.status === 'completed'
                    ? `✅ Auto Objective completed all ${autoObjectiveRun.total} objectives.`
                    : autoObjectiveRun.status === 'stopped'
                      ? `🛑 Auto Objective stopped at objective ${autoObjectiveRun.currentIndex}/${autoObjectiveRun.total}: ${formatHyperoptObjective(autoObjectiveRun.currentObjective)}.`
                      : `⚠️ Auto Objective stopped at ${formatHyperoptObjective(autoObjectiveRun.currentObjective)}: ${autoObjectiveRun.error}`}
              </p>
            )}
            {batchWorkflowError && (
              <p className="hyperopt-batch-error" role="alert">
                ⚠️ {batchWorkflowError}
              </p>
            )}
            <div className="hyperopt-action-buttons">
              <button
                className="primary-action hyperopt-start-action"
                type="button"
                onClick={runOptimization}
                disabled={!scopeEnabled || !dateRangeValid || !costSettingsValid || !positionSizeValid || !hyperoptStopLossValid || !mtfFilterValid || quoteQuery.isPending || quoteQuery.isError || setupQuery.isPending || setupQuery.isError || researchBusy || !strategies.length}
              >
                {running || hyperoptMutation.isPending || autoObjectiveRun?.status === 'running' ? '⏳ Optimizing…' : '🚀 Start Hyperopt'}
              </button>
              <button
                className="secondary-action hyperopt-auto-objective-action"
                type="button"
                onClick={runServerAutomaticObjectives}
                disabled={!scopeEnabled || !dateRangeValid || !costSettingsValid || !positionSizeValid || !hyperoptStopLossValid || !mtfFilterValid || quoteQuery.isPending || quoteQuery.isError || setupQuery.isPending || setupQuery.isError || researchBusy || lossFunctionsQuery.isPending || lossFunctionsQuery.isError || !lossFunctionsQuery.data?.options.length}
              >
                {manualWorkflowQuery.data?.mode === 'objective' && ['queued', 'running'].includes(manualWorkflowQuery.data.status)
                  ? `⏳ Objective ${manualWorkflowQuery.data.position ?? 0}/${manualWorkflowQuery.data.total ?? 0}`
                  : '🏆 Auto Objective'}
              </button>
              <button
                className="secondary-action hyperopt-pair-batch-action"
                type="button"
                onClick={runPairBatchHyperopt}
                disabled={!scopeEnabled || !dateRangeValid || !costSettingsValid || !positionSizeValid || !hyperoptStopLossValid || !mtfFilterValid || quoteQuery.isPending || quoteQuery.isError || setupQuery.isPending || setupQuery.isError || researchBusy || batchWorkflowStarting || !selectedBatchPairs.length || !strategies.length}
              >
                {manualWorkflowQuery.data?.mode === 'pairs' && ['queued', 'running'].includes(manualWorkflowQuery.data.status)
                  ? `⏳ Pair ${manualWorkflowQuery.data.position ?? 0}/${manualWorkflowQuery.data.total ?? 0}`
                  : batchWorkflowStarting
                  ? '⏳ Fetching pair spreads…'
                  : '🎯 Hyperopt All Pairs'}
              </button>
              <button
                className="secondary-action hyperopt-stop-action"
                type="button"
                onClick={stopOptimization}
                disabled={(!running && autoObjectiveRun?.status !== 'running' && !['queued', 'running'].includes(manualWorkflowQuery.data?.status ?? '')) || stopMutation.isPending || autoObjectiveRun?.cancelRequested === true}
              >
                {stopMutation.isPending || autoObjectiveRun?.cancelRequested
                  ? '⏳ Stopping…'
                  : '🛑 Stop Hyperopt'}
              </button>
            </div>
          </div>
        </div>

      </section>
    </>
  )
}
