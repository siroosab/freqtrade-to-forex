import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { ForexChart } from '../components/ForexChart'
import { ChartDataControls } from '../components/ChartDataControls'
import { chartCandleCount, chartTimeframeFromStrategy } from '../components/chartOptions'
import {
  applyBrokerRiskProtection,
  createAverageEntryOrder,
  getBrokerPositions,
  getMarketQuote,
  getOrdersChart,
  getVolatilitySideAnalysis,
  getRiskConfig,
  getRiskSummary,
  getPortfolioRiskConfig,
  getPortfolioRiskSummary,
  savePortfolioRiskConfig,
  getSetupStatus,
  type PortfolioRiskConfig,
  saveRiskConfig,
  getStrategyReview,
  type LiveQuote,
  type RiskConfig,
  type StrategyReview,
} from '../api/mockApi'
import { useUiStore } from '../store/useUiStore'
import { convertTrailingStopPipsToDistance } from '../utils/trailingStopLoss'
import {
  AUTO_SIDE_THRESHOLD_KEYS,
  optimizeAutoSideThresholds,
  type AutoSideThresholdBounds,
  type AutoSideThresholdKey,
  type AutoSideThresholds,
} from '../utils/autoSideCalculator'
import type { ForexChartData } from '../components/ForexChart'

type ProtectionMode = 'price' | 'percent' | 'pips'
type ProtectedValue = 'stopLoss' | 'takeProfit' | 'averageEntry'
const ENTRY_PRICE_SOURCES: Array<{
  value: PortfolioRiskConfig['entryPriceSource']
  label: string
}> = [
  { value: 'market', label: 'Market quote' },
  { value: 'order_book', label: 'Weighted order-book depth' },
  { value: 'order_book_level', label: 'Specific order-book row' },
]
const AUTO_SIDE_THRESHOLD_FIELDS: Record<AutoSideThresholdKey, keyof RiskConfig> = {
  dailyLongMin: 'autoSideDailyLongMinPercent',
  dailyLongMax: 'autoSideDailyLongMaxPercent',
  dailyShortMin: 'autoSideDailyShortMinPercent',
  dailyShortMax: 'autoSideDailyShortMaxPercent',
  hourlyLongMin: 'autoSideHourlyLongMinPercent',
  hourlyLongMax: 'autoSideHourlyLongMaxPercent',
  hourlyShortMin: 'autoSideHourlyShortMinPercent',
  hourlyShortMax: 'autoSideHourlyShortMaxPercent',
}
const AUTO_SIDE_THRESHOLD_BOUND_FIELDS: Record<AutoSideThresholdKey, {
  min: keyof RiskConfig
  max: keyof RiskConfig
}> = {
  dailyLongMin: {
    min: 'autoSideDailyLongMinRangeMinPercent',
    max: 'autoSideDailyLongMinRangeMaxPercent',
  },
  dailyLongMax: {
    min: 'autoSideDailyLongMaxRangeMinPercent',
    max: 'autoSideDailyLongMaxRangeMaxPercent',
  },
  dailyShortMin: {
    min: 'autoSideDailyShortMinRangeMinPercent',
    max: 'autoSideDailyShortMinRangeMaxPercent',
  },
  dailyShortMax: {
    min: 'autoSideDailyShortMaxRangeMinPercent',
    max: 'autoSideDailyShortMaxRangeMaxPercent',
  },
  hourlyLongMin: {
    min: 'autoSideHourlyLongMinRangeMinPercent',
    max: 'autoSideHourlyLongMinRangeMaxPercent',
  },
  hourlyLongMax: {
    min: 'autoSideHourlyLongMaxRangeMinPercent',
    max: 'autoSideHourlyLongMaxRangeMaxPercent',
  },
  hourlyShortMin: {
    min: 'autoSideHourlyShortMinRangeMinPercent',
    max: 'autoSideHourlyShortMinRangeMaxPercent',
  },
  hourlyShortMax: {
    min: 'autoSideHourlyShortMaxRangeMinPercent',
    max: 'autoSideHourlyShortMaxRangeMaxPercent',
  },
}
const AUTO_SIDE_INTERVAL_KEYS: Array<[AutoSideThresholdKey, AutoSideThresholdKey]> = [
  ['dailyLongMin', 'dailyLongMax'],
  ['dailyShortMin', 'dailyShortMax'],
  ['hourlyLongMin', 'hourlyLongMax'],
  ['hourlyShortMin', 'hourlyShortMax'],
]

function autoSideThresholdBoundsMatch(
  left: AutoSideThresholdBounds | undefined,
  right: AutoSideThresholdBounds,
): boolean {
  return Boolean(left && AUTO_SIDE_THRESHOLD_KEYS.every((key) => (
    left[key].min === right[key].min && left[key].max === right[key].max
  )))
}
type ApprovedHyperopt = NonNullable<
  NonNullable<StrategyReview['approvedRevision']>['hyperopt']
>

function resolvePrice(
  value: string | null,
  mode: ProtectionMode,
  reference: number,
  pipSize: number,
  precision: number,
  side: 'BUY' | 'SELL',
  kind: ProtectedValue,
): string | null {
  if (!value?.trim()) return null
  const amount = Number(value)
  if (!Number.isFinite(amount) || amount <= 0) return null
  if (mode === 'price') return amount.toFixed(precision)
  if (!Number.isFinite(reference) || reference <= 0) return null
  const distance = mode === 'pips' ? amount * pipSize : reference * amount / 100
  if (!Number.isFinite(distance) || distance <= 0) return null
  const movesHigher = kind === 'averageEntry'
    ? side === 'SELL'
    : (kind === 'takeProfit') === (side === 'BUY')
  const price = reference + (movesHigher ? distance : -distance)
  return price > 0 ? price.toFixed(precision) : null
}

function displayedValues(priceText: string | null, reference: number, pipSize: number, precision: number) {
  const price = Number(priceText)
  if (!priceText || !Number.isFinite(price) || !Number.isFinite(reference) || reference <= 0) {
    return { price: priceText ?? '—', percent: '—', pips: '—' }
  }
  const difference = Math.abs(price - reference)
  return {
    price: price.toFixed(precision),
    percent: `${(difference / reference * 100).toFixed(3)}%`,
    pips: Number.isFinite(pipSize) && pipSize > 0 ? (difference / pipSize).toFixed(1) : '—',
  }
}

function emaLast(values: number[], period: number): number {
  if (values.length < period || values.some((value) => !Number.isFinite(value))) {
    return Number.NaN
  }
  const multiplier = 2 / (period + 1)
  let ema = values.slice(0, period).reduce((total, value) => total + value, 0) / period
  for (let index = period; index < values.length; index += 1) {
    ema += (values[index] - ema) * multiplier
  }
  return ema
}

function normalizePair(pair: string): string {
  return pair.replace(/_/g, '/').toUpperCase()
}

function normalizeTimeframe(timeframe: string): string {
  const normalized = timeframe.trim().toUpperCase()
  const unitFirst = normalized.match(/^([MHDW])(\d+)$/)
  return unitFirst ? `${unitFirst[2]}${unitFirst[1]}` : normalized
}

function chartTimeframeDurationMs(timeframe: string): number {
  const normalized = timeframe.trim().toUpperCase()
  if (normalized === 'M') return 30 * 24 * 60 * 60 * 1000
  const match = normalized.match(/^([SMHDW])(\d+)$/)
  if (!match) throw new Error(`Unsupported chart timeframe: ${timeframe}`)
  const unitDuration: Record<string, number> = {
    S: 1000,
    M: 60 * 1000,
    H: 60 * 60 * 1000,
    D: 24 * 60 * 60 * 1000,
    W: 7 * 24 * 60 * 60 * 1000,
  }
  return unitDuration[match[1]] * Number(match[2])
}

function hyperoptStopLossSummary(hyperopt: ApprovedHyperopt | null): string {
  const stopLoss = hyperopt?.stopLoss
  if (!stopLoss) return 'No stop-loss value is available in the approved Hyperopt result.'
  const unit = stopLoss.unit
    ?? (stopLoss.mode === 'pips' ? 'pips' : stopLoss.mode === 'percent' ? '% of entry price' : 'account currency')
  const kind = stopLoss.mode === 'money' ? 'maximum loss' : 'distance'
  const trailing = hyperopt.trailingStopLoss === true ? ' · trailing stop enabled' : ''
  return `Approved Hyperopt: ${stopLoss.value} ${unit} ${kind}${stopLoss.optimized ? ' · optimized' : ''}${trailing}`
}

function hyperoptRoiSummary(hyperopt: ApprovedHyperopt | null): string {
  const roi = hyperopt?.minimal_roi ?? hyperopt?.bestMinimalRoi
  if (!roi || !Object.keys(roi).length) {
    return 'No ROI exit schedule is available in the approved Hyperopt result.'
  }
  return `Approved Hyperopt ROI exits: ${Object.entries(roi)
    .sort(([left], [right]) => Number(left) - Number(right))
    .map(([minutes, rate]) => `${minutes} min: ${(rate * 100).toFixed(2)}%`)
    .join(' · ')}`
}

function hyperoptParametersSummary(hyperopt: ApprovedHyperopt | null): string {
  const parameters = hyperopt?.parameters ?? hyperopt?.bestParameters
  if (!parameters || !Object.keys(parameters).length) {
    return 'No strategy parameter overrides are available in the approved Hyperopt result.'
  }
  return Object.entries(parameters).map(([name, value]) => `${name} = ${value}`).join(' · ')
}

export function RiskPage() {
  const queryClient = useQueryClient()
  const { data, isLoading, isError, error } = useQuery({ queryKey: ['risk'], queryFn: getRiskSummary, refetchInterval: 10000 })
  const portfolioQuery = useQuery({ queryKey: ['portfolio-risk-summary'], queryFn: getPortfolioRiskSummary, refetchInterval: 5000, retry: false })
  const portfolioConfigQuery = useQuery({ queryKey: ['portfolio-risk-config'], queryFn: getPortfolioRiskConfig, retry: false })
  const [portfolioDraft, setPortfolioDraft] = useState<PortfolioRiskConfig | null>(null)
  const portfolioConfig = portfolioDraft ?? portfolioConfigQuery.data
  const trailingSettingsValid = Boolean(portfolioConfig
    && Number.isFinite(Number(portfolioConfig.trailingActivationOffsetPips))
    && Number(portfolioConfig.trailingActivationOffsetPips) > 0
    && Number.isFinite(Number(portfolioConfig.trailingGapPips))
    && Number(portfolioConfig.trailingGapPips) > 0
    && Number.isInteger(portfolioConfig.trailingTimeCycleMinutes)
    && portfolioConfig.trailingTimeCycleMinutes >= 15
    && portfolioConfig.trailingTimeCycleMinutes <= 4320
    && portfolioConfig.trailingTimeCycleMinutes % 15 === 0)
  const portfolioMutation = useMutation({
    mutationFn: savePortfolioRiskConfig,
    onSuccess: async (saved) => {
      setPortfolioDraft(saved)
      queryClient.setQueryData(['portfolio-risk-config'], saved)
      await queryClient.invalidateQueries({ queryKey: ['portfolio-risk-summary'] })
    },
  })
  const correlatedProtectionMutation = useMutation({
    mutationFn: (enabled: boolean) => savePortfolioRiskConfig({
      cancelCorrelatedOrdersOnFill: enabled,
    }),
    onSuccess: (saved) => {
      queryClient.setQueryData(['portfolio-risk-config'], saved)
      setPortfolioDraft((draft) => draft
        ? { ...draft, cancelCorrelatedOrdersOnFill: saved.cancelCorrelatedOrdersOnFill }
        : saved)
    },
  })
  const availablePairs = useUiStore((state) => state.selectedInstruments)
  const [pair, setPair] = useState(availablePairs[0] ?? '')
  const selectedPair = availablePairs.length && !availablePairs.includes(pair) ? availablePairs[0] : pair
  const setupQuery = useQuery({ queryKey: ['setup-status'], queryFn: getSetupStatus })
  const selectedPairKey = selectedPair.replace(/\//g, '_').toUpperCase()
  const pairStrategy = setupQuery.data?.pairStrategies[selectedPairKey]
  const pairTimeframe = setupQuery.data?.pairTimeframes[selectedPairKey]
  const hyperoptReviewQuery = useQuery({
    queryKey: ['risk-hyperopt-review', selectedPair, pairStrategy, pairTimeframe],
    queryFn: () => {
      if (!pairStrategy || !pairTimeframe) {
        throw new Error(`No configured strategy and timeframe are available for ${selectedPair}.`)
      }
      return getStrategyReview(selectedPair, pairTimeframe, pairStrategy)
    },
    enabled: Boolean(pairStrategy && pairTimeframe),
  })
  const revision = hyperoptReviewQuery.data?.approvedRevision
  const revisionMatches = Boolean(revision
    && normalizePair(revision.pair) === normalizePair(selectedPair)
    && revision.strategyClass === pairStrategy
    && normalizeTimeframe(revision.timeframe) === normalizeTimeframe(pairTimeframe ?? ''))
  const approvedHyperopt = revisionMatches && revision ? revision.hyperopt ?? null : null
  const [timeframeOverride, setTimeframeOverride] = useState<string | null>(null)
  const timeframe = timeframeOverride
    ?? chartTimeframeFromStrategy(pairTimeframe, 'M15')
  const [countMultiplier, setCountMultiplier] = useState(1)
  const configQuery = useQuery({ queryKey: ['risk-config', selectedPair], queryFn: () => getRiskConfig(selectedPair), enabled: Boolean(selectedPair) })
  const chartQuery = useQuery({
    queryKey: ['risk-chart', selectedPair, timeframe, countMultiplier],
    queryFn: () => getOrdersChart(selectedPair, timeframe, chartCandleCount(countMultiplier)),
    refetchInterval: 30000,
    enabled: !setupQuery.isLoading && Boolean(selectedPair),
  })
  const volatilityQuery = useQuery({
    queryKey: ['risk-volatility', selectedPair],
    queryFn: () => getOrdersChart(selectedPair, 'D', 30),
    refetchInterval: 300000,
    enabled: Boolean(selectedPair),
  })
  const hourlyVolatilityQuery = useQuery({
    queryKey: ['risk-hourly-volatility', selectedPair],
    queryFn: () => getOrdersChart(selectedPair, 'H1', 30),
    refetchInterval: 60000,
    enabled: Boolean(selectedPair),
  })
  const quoteQuery = useQuery({
    queryKey: ['risk-live-quote', selectedPair],
    queryFn: () => getMarketQuote(selectedPair),
    refetchInterval: 3000,
    retry: false,
    enabled: Boolean(selectedPair),
  })
  const positionsQuery = useQuery({
    queryKey: ['broker-positions'],
    queryFn: getBrokerPositions,
    refetchInterval: 3000,
    retry: false,
  })
  const [formDrafts, setFormDrafts] = useState<Record<string, RiskConfig>>({})
  const [autoSideBalanceByPair, setAutoSideBalanceByPair] = useState<Record<string, number>>({})
  const autoSideBalance = autoSideBalanceByPair[selectedPair] ?? 0
  const [portfolioControlsExpanded, setPortfolioControlsExpanded] = useState(false)
  const saveMutation = useMutation({
    mutationFn: saveRiskConfig,
    onSuccess: async (savedConfig) => {
      setFormDrafts((current) => ({ ...current, [savedConfig.pair]: savedConfig }))
      setAutoSideBalanceByPair((current) => ({ ...current, [savedConfig.pair]: 0 }))
      queryClient.setQueryData(['risk-config', savedConfig.pair], savedConfig)
      await queryClient.invalidateQueries({
        queryKey: ['risk-config', savedConfig.pair],
      })
      await queryClient.invalidateQueries({
        queryKey: ['risk-auto-side', savedConfig.pair],
      })
    },
  })
  const protectionMutation = useMutation({
    mutationFn: ({ tradeId, payload }: {
      tradeId: string
      payload: Partial<{ stopLoss: string; takeProfit: string; trailingStopLossDistance: string }>
    }) => applyBrokerRiskProtection(tradeId, payload),
    onSuccess: async () => {
      setExecutionFeedback({ message: 'Protection update sent to OANDA.', error: false, kind: 'protection' })
      await queryClient.invalidateQueries({ queryKey: ['broker-positions'] })
    },
    onError: (error) => setExecutionFeedback({
      message: error instanceof Error ? error.message : 'OANDA protection update failed.',
      error: true,
      kind: 'protection',
    }),
  })
  const averageMutation = useMutation({
    mutationFn: ({ tradeId, payload }: {
      tradeId: string
      payload: { units: string; price: string; stopLoss?: string; takeProfit?: string }
    }) => createAverageEntryOrder(tradeId, payload),
    onSuccess: async () => {
      setExecutionFeedback({
        message: 'Average-entry limit order placed at OANDA; it will be cancelled if its parent trade closes.',
        error: false,
        kind: 'average',
      })
      await queryClient.invalidateQueries({ queryKey: ['broker-pending-orders'] })
    },
    onError: (error) => setExecutionFeedback({
      message: error instanceof Error ? error.message : 'OANDA average-entry order failed.',
      error: true,
      kind: 'average',
    }),
  })
  const [selection, setSelection] = useState<ProtectedValue | null>(null)
  const [riskMapExpanded, setRiskMapExpanded] = useState(false)
  const [selectedTradeId, setSelectedTradeId] = useState('')
  const [averageUnitsByTrade, setAverageUnitsByTrade] = useState<Record<string, string>>({})
  const [trailingStopPips, setTrailingStopPips] = useState('')
  const [saveFeedback, setSaveFeedback] = useState<string | null>(null)
  const [executionFeedback, setExecutionFeedback] = useState<{
    message: string
    error: boolean
    kind: 'protection' | 'average'
  } | null>(null)

  const pairConfig = configQuery.data?.pair.replace('_', '/').toUpperCase() === selectedPair.toUpperCase()
    ? configQuery.data
    : null
  const rawForm = formDrafts[selectedPair] ?? pairConfig
  const form = rawForm?.side === 'AUTO'
    ? {
      ...rawForm,
      autoSideDailyLongMinPercent: Math.max(0, Math.min(100, rawForm.autoSideDailyLongMinPercent ?? rawForm.autoSideDailyThresholdPercent ?? 0)),
      autoSideDailyLongMaxPercent: Math.max(0, Math.min(100, rawForm.autoSideDailyLongMaxPercent ?? 100)),
      autoSideDailyShortMinPercent: Math.max(0, Math.min(100, rawForm.autoSideDailyShortMinPercent ?? 0)),
      autoSideDailyShortMaxPercent: Math.max(0, Math.min(100, rawForm.autoSideDailyShortMaxPercent ?? 100 - (rawForm.autoSideDailyThresholdPercent ?? 0))),
      autoSideHourlyLongMinPercent: Math.max(0, Math.min(100, rawForm.autoSideHourlyLongMinPercent ?? rawForm.autoSideHourlyThresholdPercent ?? 100)),
      autoSideHourlyLongMaxPercent: Math.max(0, Math.min(100, rawForm.autoSideHourlyLongMaxPercent ?? 100)),
      autoSideHourlyShortMinPercent: Math.max(0, Math.min(100, rawForm.autoSideHourlyShortMinPercent ?? 0)),
      autoSideHourlyShortMaxPercent: Math.max(0, Math.min(100, rawForm.autoSideHourlyShortMaxPercent ?? 100 - (rawForm.autoSideHourlyThresholdPercent ?? 100))),
      autoSideDailyLongMinRangeMinPercent: rawForm.autoSideDailyLongMinRangeMinPercent ?? 0,
      autoSideDailyLongMinRangeMaxPercent: rawForm.autoSideDailyLongMinRangeMaxPercent ?? 100,
      autoSideDailyLongMaxRangeMinPercent: rawForm.autoSideDailyLongMaxRangeMinPercent ?? 0,
      autoSideDailyLongMaxRangeMaxPercent: rawForm.autoSideDailyLongMaxRangeMaxPercent ?? 100,
      autoSideDailyShortMinRangeMinPercent: rawForm.autoSideDailyShortMinRangeMinPercent ?? 0,
      autoSideDailyShortMinRangeMaxPercent: rawForm.autoSideDailyShortMinRangeMaxPercent ?? 100,
      autoSideDailyShortMaxRangeMinPercent: rawForm.autoSideDailyShortMaxRangeMinPercent ?? 0,
      autoSideDailyShortMaxRangeMaxPercent: rawForm.autoSideDailyShortMaxRangeMaxPercent ?? 100,
      autoSideHourlyLongMinRangeMinPercent: rawForm.autoSideHourlyLongMinRangeMinPercent ?? 0,
      autoSideHourlyLongMinRangeMaxPercent: rawForm.autoSideHourlyLongMinRangeMaxPercent ?? 100,
      autoSideHourlyLongMaxRangeMinPercent: rawForm.autoSideHourlyLongMaxRangeMinPercent ?? 0,
      autoSideHourlyLongMaxRangeMaxPercent: rawForm.autoSideHourlyLongMaxRangeMaxPercent ?? 100,
      autoSideHourlyShortMinRangeMinPercent: rawForm.autoSideHourlyShortMinRangeMinPercent ?? 0,
      autoSideHourlyShortMinRangeMaxPercent: rawForm.autoSideHourlyShortMinRangeMaxPercent ?? 100,
      autoSideHourlyShortMaxRangeMinPercent: rawForm.autoSideHourlyShortMaxRangeMinPercent ?? 0,
      autoSideHourlyShortMaxRangeMaxPercent: rawForm.autoSideHourlyShortMaxRangeMaxPercent ?? 100,
    }
    : rawForm
  const autoSideThresholds = useMemo<AutoSideThresholds>(() => ({
    dailyLongMin: form?.autoSideDailyLongMinPercent ?? 0,
    dailyLongMax: form?.autoSideDailyLongMaxPercent ?? 100,
    dailyShortMin: form?.autoSideDailyShortMinPercent ?? 0,
    dailyShortMax: form?.autoSideDailyShortMaxPercent ?? 100,
    hourlyLongMin: form?.autoSideHourlyLongMinPercent ?? 100,
    hourlyLongMax: form?.autoSideHourlyLongMaxPercent ?? 100,
    hourlyShortMin: form?.autoSideHourlyShortMinPercent ?? 0,
    hourlyShortMax: form?.autoSideHourlyShortMaxPercent ?? 0,
  }), [
    form?.autoSideDailyLongMinPercent,
    form?.autoSideDailyLongMaxPercent,
    form?.autoSideDailyShortMinPercent,
    form?.autoSideDailyShortMaxPercent,
    form?.autoSideHourlyLongMinPercent,
    form?.autoSideHourlyLongMaxPercent,
    form?.autoSideHourlyShortMinPercent,
    form?.autoSideHourlyShortMaxPercent,
  ])
  const autoSideThresholdBounds = useMemo<AutoSideThresholdBounds>(() => ({
    dailyLongMin: {
      min: form?.autoSideDailyLongMinRangeMinPercent ?? 0,
      max: form?.autoSideDailyLongMinRangeMaxPercent ?? 100,
    },
    dailyLongMax: {
      min: form?.autoSideDailyLongMaxRangeMinPercent ?? 0,
      max: form?.autoSideDailyLongMaxRangeMaxPercent ?? 100,
    },
    dailyShortMin: {
      min: form?.autoSideDailyShortMinRangeMinPercent ?? 0,
      max: form?.autoSideDailyShortMinRangeMaxPercent ?? 100,
    },
    dailyShortMax: {
      min: form?.autoSideDailyShortMaxRangeMinPercent ?? 0,
      max: form?.autoSideDailyShortMaxRangeMaxPercent ?? 100,
    },
    hourlyLongMin: {
      min: form?.autoSideHourlyLongMinRangeMinPercent ?? 0,
      max: form?.autoSideHourlyLongMinRangeMaxPercent ?? 100,
    },
    hourlyLongMax: {
      min: form?.autoSideHourlyLongMaxRangeMinPercent ?? 0,
      max: form?.autoSideHourlyLongMaxRangeMaxPercent ?? 100,
    },
    hourlyShortMin: {
      min: form?.autoSideHourlyShortMinRangeMinPercent ?? 0,
      max: form?.autoSideHourlyShortMinRangeMaxPercent ?? 100,
    },
    hourlyShortMax: {
      min: form?.autoSideHourlyShortMaxRangeMinPercent ?? 0,
      max: form?.autoSideHourlyShortMaxRangeMaxPercent ?? 100,
    },
  }), [
    form?.autoSideDailyLongMinRangeMinPercent,
    form?.autoSideDailyLongMinRangeMaxPercent,
    form?.autoSideDailyLongMaxRangeMinPercent,
    form?.autoSideDailyLongMaxRangeMaxPercent,
    form?.autoSideDailyShortMinRangeMinPercent,
    form?.autoSideDailyShortMinRangeMaxPercent,
    form?.autoSideDailyShortMaxRangeMinPercent,
    form?.autoSideDailyShortMaxRangeMaxPercent,
    form?.autoSideHourlyLongMinRangeMinPercent,
    form?.autoSideHourlyLongMinRangeMaxPercent,
    form?.autoSideHourlyLongMaxRangeMinPercent,
    form?.autoSideHourlyLongMaxRangeMaxPercent,
    form?.autoSideHourlyShortMinRangeMinPercent,
    form?.autoSideHourlyShortMinRangeMaxPercent,
    form?.autoSideHourlyShortMaxRangeMinPercent,
    form?.autoSideHourlyShortMaxRangeMaxPercent,
  ])
  const [analysisThresholds, setAnalysisThresholds] = useState<AutoSideThresholds & {
    pair: string
  }>({
    pair: '',
    ...autoSideThresholds,
  })
  useEffect(() => {
    if (form?.side !== 'AUTO') return
    const timeout = window.setTimeout(() => {
      setAnalysisThresholds({
        pair: selectedPair,
        ...autoSideThresholds,
      })
    }, 250)
    return () => window.clearTimeout(timeout)
  }, [selectedPair, form?.side, autoSideThresholds])
  const autoSideQuery = useQuery({
    queryKey: [
      'risk-auto-side',
      selectedPair,
      ...AUTO_SIDE_THRESHOLD_KEYS.map((key) => analysisThresholds[key]),
    ],
    queryFn: () => getVolatilitySideAnalysis(selectedPair, analysisThresholds),
    enabled: form?.side === 'AUTO' && analysisThresholds.pair === selectedPair && Boolean(selectedPair),
    refetchInterval: 15000,
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry: false,
  })
  const autoSideRequestMatchesDraft = analysisThresholds.pair === selectedPair
    && AUTO_SIDE_THRESHOLD_KEYS.every((key) => (
      analysisThresholds[key] === autoSideThresholds[key]
    ))
  const autoSideAnalysisMatchesDraft = autoSideRequestMatchesDraft
    && autoSideQuery.data?.dailyLongMinPercent === autoSideThresholds.dailyLongMin
    && autoSideQuery.data?.dailyLongMaxPercent === autoSideThresholds.dailyLongMax
    && autoSideQuery.data?.dailyShortMinPercent === autoSideThresholds.dailyShortMin
    && autoSideQuery.data?.dailyShortMaxPercent === autoSideThresholds.dailyShortMax
    && autoSideQuery.data?.hourlyLongMinPercent === autoSideThresholds.hourlyLongMin
    && autoSideQuery.data?.hourlyLongMaxPercent === autoSideThresholds.hourlyLongMax
    && autoSideQuery.data?.hourlyShortMinPercent === autoSideThresholds.hourlyShortMin
    && autoSideQuery.data?.hourlyShortMaxPercent === autoSideThresholds.hourlyShortMax
  const autoSideThresholdsUnsaved = Boolean(pairConfig && form
    && (pairConfig.autoSideDailyLongMinPercent !== form.autoSideDailyLongMinPercent
      || pairConfig.autoSideDailyLongMaxPercent !== form.autoSideDailyLongMaxPercent
      || pairConfig.autoSideDailyShortMinPercent !== form.autoSideDailyShortMinPercent
      || pairConfig.autoSideDailyShortMaxPercent !== form.autoSideDailyShortMaxPercent
      || pairConfig.autoSideHourlyLongMinPercent !== form.autoSideHourlyLongMinPercent
      || pairConfig.autoSideHourlyLongMaxPercent !== form.autoSideHourlyLongMaxPercent
      || pairConfig.autoSideHourlyShortMinPercent !== form.autoSideHourlyShortMinPercent
      || pairConfig.autoSideHourlyShortMaxPercent !== form.autoSideHourlyShortMaxPercent
      || pairConfig.autoSideDailyLongMinRangeMinPercent !== form.autoSideDailyLongMinRangeMinPercent
      || pairConfig.autoSideDailyLongMinRangeMaxPercent !== form.autoSideDailyLongMinRangeMaxPercent
      || pairConfig.autoSideDailyLongMaxRangeMinPercent !== form.autoSideDailyLongMaxRangeMinPercent
      || pairConfig.autoSideDailyLongMaxRangeMaxPercent !== form.autoSideDailyLongMaxRangeMaxPercent
      || pairConfig.autoSideDailyShortMinRangeMinPercent !== form.autoSideDailyShortMinRangeMinPercent
      || pairConfig.autoSideDailyShortMinRangeMaxPercent !== form.autoSideDailyShortMinRangeMaxPercent
      || pairConfig.autoSideDailyShortMaxRangeMinPercent !== form.autoSideDailyShortMaxRangeMinPercent
      || pairConfig.autoSideDailyShortMaxRangeMaxPercent !== form.autoSideDailyShortMaxRangeMaxPercent
      || pairConfig.autoSideHourlyLongMinRangeMinPercent !== form.autoSideHourlyLongMinRangeMinPercent
      || pairConfig.autoSideHourlyLongMinRangeMaxPercent !== form.autoSideHourlyLongMinRangeMaxPercent
      || pairConfig.autoSideHourlyLongMaxRangeMinPercent !== form.autoSideHourlyLongMaxRangeMinPercent
      || pairConfig.autoSideHourlyLongMaxRangeMaxPercent !== form.autoSideHourlyLongMaxRangeMaxPercent
      || pairConfig.autoSideHourlyShortMinRangeMinPercent !== form.autoSideHourlyShortMinRangeMinPercent
      || pairConfig.autoSideHourlyShortMinRangeMaxPercent !== form.autoSideHourlyShortMinRangeMaxPercent
      || pairConfig.autoSideHourlyShortMaxRangeMinPercent !== form.autoSideHourlyShortMaxRangeMinPercent
      || pairConfig.autoSideHourlyShortMaxRangeMaxPercent !== form.autoSideHourlyShortMaxRangeMaxPercent))
  const autoSideBalanceMinimum = Math.ceil(
    autoSideBalance + Math.max(
      -Math.min(
        autoSideThresholds.dailyLongMin,
        autoSideThresholds.dailyLongMax,
        autoSideThresholds.dailyShortMin,
        autoSideThresholds.dailyShortMax,
      ),
      Math.max(
        autoSideThresholds.hourlyLongMin,
        autoSideThresholds.hourlyLongMax,
        autoSideThresholds.hourlyShortMin,
        autoSideThresholds.hourlyShortMax,
      ) - 100,
    ),
  )
  const autoSideBalanceMaximum = Math.floor(
    autoSideBalance + Math.min(
      100 - Math.max(
        autoSideThresholds.dailyLongMin,
        autoSideThresholds.dailyLongMax,
        autoSideThresholds.dailyShortMin,
        autoSideThresholds.dailyShortMax,
      ),
      Math.min(
        autoSideThresholds.hourlyLongMin,
        autoSideThresholds.hourlyLongMax,
        autoSideThresholds.hourlyShortMin,
        autoSideThresholds.hourlyShortMax,
      ),
    ),
  )
  const update = <Key extends keyof RiskConfig,>(key: Key, value: RiskConfig[Key]) => setFormDrafts((current) => {
    const config = current[selectedPair] ?? form ?? configQuery.data
    return config ? { ...current, [selectedPair]: { ...config, [key]: value } } : current
  })
  const updateAutoSideThreshold = (key: AutoSideThresholdKey, threshold: number) => {
    let value = Math.max(0, Math.min(100, threshold))
    const interval = AUTO_SIDE_INTERVAL_KEYS.find(([minimum, maximum]) => (
      key === minimum || key === maximum
    ))
    if (interval) {
      const [minimum, maximum] = interval
      if (key === minimum) value = Math.min(value, autoSideThresholds[maximum])
      else value = Math.max(value, autoSideThresholds[minimum])
    }
    update(AUTO_SIDE_THRESHOLD_FIELDS[key], value)
    setAutoSideBalanceByPair((current) => ({ ...current, [selectedPair]: 0 }))
  }
  const updateAutoSideThresholdBound = (
    key: AutoSideThresholdKey,
    bound: 'min' | 'max',
    threshold: number,
  ) => {
    const value = Math.max(0, Math.min(100, threshold))
    const fields = AUTO_SIDE_THRESHOLD_BOUND_FIELDS[key]
    const currentBounds = autoSideThresholdBounds[key]
    if (bound === 'min') {
      update(fields.min, value)
      if (value > currentBounds.max) update(fields.max, value)
    } else {
      update(fields.max, value)
      if (value < currentBounds.min) update(fields.min, value)
    }
  }
  const applyAutoSideThresholds = (thresholds: AutoSideThresholds) => {
    setFormDrafts((current) => {
      const config = current[selectedPair] ?? form ?? configQuery.data
      return config ? {
        ...current,
        [selectedPair]: {
          ...config,
          autoSideDailyLongMinPercent: thresholds.dailyLongMin,
          autoSideDailyLongMaxPercent: thresholds.dailyLongMax,
          autoSideDailyShortMinPercent: thresholds.dailyShortMin,
          autoSideDailyShortMaxPercent: thresholds.dailyShortMax,
          autoSideHourlyLongMinPercent: thresholds.hourlyLongMin,
          autoSideHourlyLongMaxPercent: thresholds.hourlyLongMax,
          autoSideHourlyShortMinPercent: thresholds.hourlyShortMin,
          autoSideHourlyShortMaxPercent: thresholds.hourlyShortMax,
        },
      } : current
    })
    setAutoSideBalanceByPair((current) => ({ ...current, [selectedPair]: 0 }))
  }
  const updateAutoSideBalance = (nextBalance: number) => {
    const boundedBalance = Math.max(
      autoSideBalanceMinimum,
      Math.min(autoSideBalanceMaximum, nextBalance),
    )
    const adjustment = boundedBalance - autoSideBalance
    setFormDrafts((current) => {
      const config = current[selectedPair] ?? form ?? configQuery.data
      if (!config) return current
      return {
        ...current,
        [selectedPair]: {
          ...config,
          autoSideDailyLongMinPercent: Math.max(
            0,
            Math.min(100, config.autoSideDailyLongMinPercent + adjustment),
          ),
          autoSideDailyLongMaxPercent: Math.max(
            0,
            Math.min(100, config.autoSideDailyLongMaxPercent + adjustment),
          ),
          autoSideDailyShortMinPercent: Math.max(
            0,
            Math.min(100, config.autoSideDailyShortMinPercent + adjustment),
          ),
          autoSideDailyShortMaxPercent: Math.max(
            0,
            Math.min(100, config.autoSideDailyShortMaxPercent + adjustment),
          ),
          autoSideHourlyLongMinPercent: Math.max(
            0,
            Math.min(100, config.autoSideHourlyLongMinPercent - adjustment),
          ),
          autoSideHourlyLongMaxPercent: Math.max(
            0,
            Math.min(100, config.autoSideHourlyLongMaxPercent - adjustment),
          ),
          autoSideHourlyShortMinPercent: Math.max(
            0,
            Math.min(100, config.autoSideHourlyShortMinPercent - adjustment),
          ),
          autoSideHourlyShortMaxPercent: Math.max(
            0,
            Math.min(100, config.autoSideHourlyShortMaxPercent - adjustment),
          ),
        },
      }
    })
    setAutoSideBalanceByPair((current) => ({ ...current, [selectedPair]: boundedBalance }))
  }
  const [autoSideCalculatorProgress, setAutoSideCalculatorProgress] = useState<{
    pair: string
    timeframe: string
    stage: string
    percent: number
  } | null>(null)
  const autoSideCalculatorMutation = useMutation({
    mutationFn: async ({ chart, pair, chartTimeframe, currentThresholds, searchBounds, roundTripCostFraction }: {
      chart: ForexChartData
      pair: string
      chartTimeframe: string
      currentThresholds: AutoSideThresholds
      searchBounds: AutoSideThresholdBounds
      roundTripCostFraction: number
    }) => {
      if (!chart.candles.length) throw new Error('The selected chart has no candles to analyze.')
      if (!Number.isFinite(roundTripCostFraction) || roundTripCostFraction < 0) {
        throw new Error('A valid live bid/ask quote is required to estimate round-trip spread costs.')
      }
      const firstTime = Date.parse(chart.candles[0].time)
      const lastTime = Date.parse(chart.candles[chart.candles.length - 1].time)
      if (!Number.isFinite(firstTime) || !Number.isFinite(lastTime) || lastTime < firstTime) {
        throw new Error('The selected chart has invalid candle timestamps.')
      }
      const spanMs = lastTime - firstTime + chartTimeframeDurationMs(chartTimeframe)
      const dailyCount = Math.ceil(spanMs / (24 * 60 * 60 * 1000)) + 8
      const hourlyCount = Math.ceil(spanMs / (60 * 60 * 1000)) + 31
      if (hourlyCount > 5000) {
        throw new Error('This chart range needs more than 5,000 hourly candles. Reduce the candle count or choose a more granular chart timeframe.')
      }
      setAutoSideCalculatorProgress({
        pair,
        timeframe: chartTimeframe,
        stage: 'Loading D1/H1 candle history',
        percent: 5,
      })
      const [dailyChart, hourlyChart] = await Promise.all([
        getOrdersChart(pair, 'D', dailyCount),
        getOrdersChart(pair, 'H1', hourlyCount),
      ])
      return optimizeAutoSideThresholds(
        dailyChart,
        hourlyChart,
        currentThresholds,
        searchBounds,
        (progress) => setAutoSideCalculatorProgress({
          pair,
          timeframe: chartTimeframe,
          ...progress,
        }),
        roundTripCostFraction,
        hourlyChart.signals,
      )
    },
  })
  const liveBid = Number(quoteQuery.data?.bid)
  const liveAsk = Number(quoteQuery.data?.ask)
  const liveMid = (liveBid + liveAsk) / 2
  const roundTripCostFraction = Number.isFinite(liveBid)
    && Number.isFinite(liveAsk)
    && liveBid > 0
    && liveAsk >= liveBid
    && liveMid > 0
    ? (liveAsk - liveBid) / liveMid
    : null
  const calculatorScopeMatches = autoSideCalculatorMutation.variables?.pair === selectedPair
    && autoSideCalculatorMutation.variables?.chartTimeframe === timeframe
    && autoSideCalculatorMutation.variables?.roundTripCostFraction === roundTripCostFraction
  const calculatorResultBoundsMatch = autoSideThresholdBoundsMatch(
    autoSideCalculatorMutation.variables?.searchBounds,
    autoSideThresholdBounds,
  )
  const autoSideCalculation = calculatorScopeMatches && calculatorResultBoundsMatch
    ? {
      isPending: autoSideCalculatorMutation.isPending,
      result: autoSideCalculatorMutation.data,
      error: autoSideCalculatorMutation.error instanceof Error
        ? autoSideCalculatorMutation.error.message
        : undefined,
      progress: autoSideCalculatorMutation.isPending
        && autoSideCalculatorProgress?.pair === selectedPair
        && autoSideCalculatorProgress.timeframe === timeframe
        ? autoSideCalculatorProgress
        : undefined,
    }
    : { isPending: autoSideCalculatorMutation.isPending }
  const autoSideSuggestion = autoSideCalculation.result?.method === 'joint-three-state'
    || autoSideCalculation.result?.method === 'strategy-pivot-trades'
    ? autoSideCalculation.result
    : null
  const autoSideSuggestionApplied = Boolean(autoSideSuggestion
    && AUTO_SIDE_THRESHOLD_KEYS.every((key) => (
      autoSideSuggestion[key] === autoSideThresholds[key]
    )))
  const calculateAutoSideThresholds = () => {
    if (!chartQuery.data || form?.side !== 'AUTO') return
    autoSideCalculatorMutation.mutate({
      chart: chartQuery.data,
      pair: selectedPair,
      chartTimeframe: timeframe,
      currentThresholds: autoSideThresholds,
      searchBounds: autoSideThresholdBounds,
      roundTripCostFraction: roundTripCostFraction ?? Number.NaN,
    })
  }
  const trades = useMemo(
    () => (positionsQuery.data?.open ?? []).filter((trade) => normalizePair(trade.symbol) === normalizePair(selectedPair)),
    [selectedPair, positionsQuery.data?.open],
  )
  const activePairs = useMemo(() => {
    const pairs = (positionsQuery.data?.open ?? [])
      .map((trade) => normalizePair(trade.symbol))
      .filter((item) => item && availablePairs.some((pairName) => normalizePair(pairName) === item))
    return [...new Set(pairs)]
  }, [availablePairs, positionsQuery.data?.open])
  const selectedTrade = trades.find((trade) => trade.id === selectedTradeId) ?? trades[0]
  const averageUnits = selectedTrade
    ? averageUnitsByTrade[selectedTrade.id] ?? selectedTrade.units
    : ''

  const quote: LiveQuote | undefined = quoteQuery.data
  const availableUnits = quote?.unitsAvailable?.default
  const availableLongUnits = Number(availableUnits?.long)
  const availableShortUnits = Number(availableUnits?.short)
  const pairLongUnits = trades
    .filter((trade) => trade.side === 'BUY')
    .reduce((total, trade) => total + Math.abs(Number(trade.units)), 0)
  const pairShortUnits = trades
    .filter((trade) => trade.side === 'SELL')
    .reduce((total, trade) => total + Math.abs(Number(trade.units)), 0)
  const pairUsedUnits = pairLongUnits + pairShortUnits
  const pairVolumeBreakdownAvailable = !positionsQuery.isLoading
    && !positionsQuery.isError
    && Number.isFinite(availableLongUnits) && availableLongUnits >= 0
    && Number.isFinite(availableShortUnits) && availableShortUnits >= 0
    && Number.isFinite(pairUsedUnits) && pairUsedUnits >= 0
  const pairRemainingUnits = pairVolumeBreakdownAvailable
    ? availableLongUnits + availableShortUnits
    : 0
  const pairTotalCapacityUnits = pairUsedUnits + pairRemainingUnits
  const pairUsedPercent = pairVolumeBreakdownAvailable && pairTotalCapacityUnits > 0
    ? pairUsedUnits / pairTotalCapacityUnits * 100
    : 0
  const pairVolumeDonutStyle = {
    background: `conic-gradient(#fb7185 0 ${pairUsedPercent}%, #60a5fa ${pairUsedPercent}% 100%)`,
  }
  const liveAccountUnitsLimit = Number.isFinite(availableLongUnits) && availableLongUnits >= 0
    && Number.isFinite(availableShortUnits) && availableShortUnits >= 0
    ? Math.max(availableLongUnits, availableShortUnits)
    : 0
  const maximumOrderUnits = Number(quote?.maximumOrderUnits)
  const maximumPositionSize = Number(quote?.maximumPositionSize)
  const positionDataAvailable = !positionsQuery.isLoading
    && !positionsQuery.isError
    && Boolean(positionsQuery.data)
  const allowedPositionDirections = form?.side === 'LONG'
    ? [1]
    : form?.side === 'SHORT'
      ? [-1]
      : [1, -1]
  const remainingPositionUnits = maximumPositionSize > 0 && positionDataAvailable
    ? Math.max(0, Math.min(...allowedPositionDirections.map(
      (direction) => maximumPositionSize - (direction > 0 ? pairLongUnits : pairShortUnits),
    )))
    : maximumPositionSize > 0 ? 0 : Number.POSITIVE_INFINITY
  const liveUnitsLimit = Math.max(0, Math.min(
    liveAccountUnitsLimit,
    Number.isFinite(maximumOrderUnits) && maximumOrderUnits > 0
      ? maximumOrderUnits
      : Number.POSITIVE_INFINITY,
    remainingPositionUnits,
  ))
  const liveMarginLimitGbp = Number(quote?.marginAvailableGbp)
  const marginAvailableValue = quote?.marginAvailable !== undefined && quote.marginAvailable !== null
    ? Number(quote.marginAvailable)
    : Number.NaN
  const marginUsedValue = quote?.marginUsed !== undefined && quote.marginUsed !== null
    ? Number(quote.marginUsed)
    : Number.NaN
  const marginTotal = marginAvailableValue + marginUsedValue
  const marginBreakdownAvailable = Number.isFinite(marginAvailableValue) && marginAvailableValue >= 0
    && Number.isFinite(marginUsedValue) && marginUsedValue >= 0
    && marginTotal > 0
  const marginUsedPercent = marginBreakdownAvailable ? marginUsedValue / marginTotal * 100 : 0
  const marginDonutStyle = {
    background: `conic-gradient(#fb7185 0 ${marginUsedPercent}%, #34d399 ${marginUsedPercent}% 100%)`,
  }
  const exposureSliderMaximum = form?.maxExposureMode === 'units'
    ? liveUnitsLimit
    : form?.maxExposureMode === 'margin_gbp'
      ? liveMarginLimitGbp
      : form?.maxExposureMode === 'margin_percent'
        ? 100
        : 0
  const exposureSliderStep = form?.maxExposureMode === 'margin_percent'
    ? 1
    : form?.maxExposureMode === 'margin_gbp'
      ? Math.max(exposureSliderMaximum / 200, 0.01)
      : 1
  const precision = quote?.displayPrecision ?? (selectedPair.endsWith('/JPY') ? 3 : 5)
  const pipSize = Number(quote?.pipSize)
  const side = selectedTrade?.side ?? 'BUY'
  const entryReference = Number(selectedTrade?.entryPrice)
  const marketReference = selectedTrade?.currentPrice
    ? Number(selectedTrade.currentPrice)
    : quote ? (Number(quote.bid) + Number(quote.ask)) / 2 : Number.NaN
  const protectionReference = Number.isFinite(entryReference) && entryReference > 0
    ? entryReference
    : marketReference
  const averageReference = Number.isFinite(marketReference) && marketReference > 0
    ? marketReference
    : protectionReference
  const stopPrice = resolvePrice(form?.stopLoss ?? null, form?.stopLossMode ?? 'price', protectionReference, pipSize, precision, side, 'stopLoss')
  const takeProfitPrice = resolvePrice(form?.takeProfit ?? null, form?.takeProfitMode ?? 'price', protectionReference, pipSize, precision, side, 'takeProfit')
  const averagePrice = resolvePrice(form?.averageEntry ?? null, form?.averageEntryMode ?? 'price', averageReference, pipSize, precision, side, 'averageEntry')
  const stopLossConfigured = Boolean(form?.stopLoss?.trim())
  const takeProfitConfigured = Boolean(form?.takeProfit?.trim())
  const averageEntryConfigured = Boolean(form?.averageEntry?.trim())
  const stopLossInvalid = stopLossConfigured && !stopPrice
  const takeProfitInvalid = takeProfitConfigured && !takeProfitPrice
  const averageEntryInvalid = averageEntryConfigured && !averagePrice
  const stopValues = displayedValues(stopPrice, protectionReference, pipSize, precision)
  const takeProfitValues = displayedValues(takeProfitPrice, protectionReference, pipSize, precision)
  const averageValues = displayedValues(averagePrice, averageReference, pipSize, precision)
  const trailingDistance = convertTrailingStopPipsToDistance(trailingStopPips, pipSize, precision)
  const volatilityCandles = volatilityQuery.data?.candles
    .filter((candle) => candle.complete !== false)
    .slice(-7) ?? []
  const volatilityHigh = volatilityCandles.length ? Math.max(...volatilityCandles.map((candle) => candle.high)) : Number.NaN
  const volatilityLow = volatilityCandles.length ? Math.min(...volatilityCandles.map((candle) => candle.low)) : Number.NaN
  const latestPrice = quote ? (Number(quote.bid) + Number(quote.ask)) / 2 : Number.NaN
  const volatilityRange = volatilityHigh - volatilityLow
  const pricePositionPercent = Number.isFinite(latestPrice)
    && Number.isFinite(volatilityLow)
    && Number.isFinite(volatilityHigh)
    && volatilityRange > 0
    ? (latestPrice - volatilityLow) / volatilityRange * 100
    : Number.NaN
  const rangeMarkerPosition = Number.isFinite(pricePositionPercent)
    ? Math.min(100, Math.max(0, pricePositionPercent))
    : 0
  const rangeLabelPosition = Math.min(92, Math.max(8, rangeMarkerPosition))
  const priceRangeStatus = Number.isFinite(pricePositionPercent)
    ? pricePositionPercent < 0
      ? 'Below 7-day low'
      : pricePositionPercent > 100
        ? 'Above 7-day high'
        : 'Inside 7-day range'
    : 'Price/range unavailable'
  const volatilityPercent = Number.isFinite(volatilityHigh) && Number.isFinite(volatilityLow) && volatilityLow > 0
    ? (volatilityHigh - volatilityLow) / volatilityLow * 100
    : Number.NaN
  const hourlyCandles = hourlyVolatilityQuery.data?.candles
    .filter((candle) => candle.complete !== false) ?? []
  const hourlyEmaHigh = emaLast(hourlyCandles.map((candle) => candle.high), 4)
  const hourlyEmaLow = emaLast(hourlyCandles.map((candle) => candle.low), 4)
  const hourlyBandWidth = hourlyEmaHigh - hourlyEmaLow
  const hourlyPositionPercent = Number.isFinite(latestPrice)
    && Number.isFinite(hourlyEmaLow)
    && Number.isFinite(hourlyEmaHigh)
    && hourlyBandWidth > 0
    ? (latestPrice - hourlyEmaLow) / hourlyBandWidth * 100
    : Number.NaN
  const hourlyMarkerPosition = Number.isFinite(hourlyPositionPercent)
    ? Math.min(100, Math.max(0, hourlyPositionPercent))
    : 0
  const hourlyLabelPosition = Math.min(92, Math.max(8, hourlyMarkerPosition))
  const hourlyPriceStatus = Number.isFinite(hourlyPositionPercent)
    ? hourlyPositionPercent < 0
      ? 'Below EMA(4) low'
      : hourlyPositionPercent > 100
        ? 'Above EMA(4) high'
        : 'Inside EMA(4) range'
    : 'Live price unavailable'
  const hourlyVolatilityPercent = Number.isFinite(hourlyEmaHigh)
    && Number.isFinite(hourlyEmaLow)
    && hourlyEmaLow > 0
    && hourlyBandWidth > 0
    ? hourlyBandWidth / hourlyEmaLow * 100
    : Number.NaN
  const pairProfitLoss = trades.reduce((total, trade) => total + Number(trade.pnl || 0), 0)
  const accountCurrency = positionsQuery.data?.accountCurrency ?? quote?.accountCurrency ?? ''
  const getTradeActionDisabledMessage = (isPending: boolean): string | null => {
    if (!selectedTrade) {
      if (positionsQuery.isLoading) return 'در حال دریافت معاملات باز از OANDA؛ پس از بارگذاری، معامله‌ای برای این نماد انتخاب کنید.'
      if (positionsQuery.isError) return 'دریافت معاملات باز از OANDA ناموفق بود؛ اتصال را بررسی و صفحه را دوباره بارگذاری کنید.'
      return `برای استفاده از این دکمه، ابتدا باید یک معاملهٔ باز OANDA برای ${selectedPair} داشته باشید.`
    }
    if (!quote) {
      if (quoteQuery.isLoading) return 'در انتظار دریافت قیمت زنده از OANDA؛ دکمه پس از دریافت قیمت فعال می‌شود.'
      return 'قیمت زندهٔ OANDA در دسترس نیست؛ اتصال بروکر را بررسی کنید.'
    }
    if (!quote.tradeable) return `OANDA در حال حاضر ${selectedPair} را غیرقابل‌معامله اعلام کرده است؛ ممکن است بازار بسته یا متوقف باشد.`
    if (isPending) return 'درخواست در حال ارسال به OANDA است؛ لطفاً صبر کنید.'
    return null
  }
  const averageActionDisabledMessage = getTradeActionDisabledMessage(averageMutation.isPending)
  const protectionActionDisabledMessage = getTradeActionDisabledMessage(protectionMutation.isPending)

  const setChartPrice = (price: number, valueKind: ProtectedValue) => {
    if (!form || !Number.isFinite(price) || price <= 0) return
    const entry = Number.isFinite(protectionReference) && protectionReference > 0 ? protectionReference : price
    let rejection: string | null = null
    if (valueKind === 'stopLoss' && entry > 0) {
      rejection = side === 'BUY' && price >= entry
        ? '🛑 Stop loss must be below the BUY entry price.'
        : side === 'SELL' && price <= entry
          ? '🛑 Stop loss must be above the SELL entry price.'
          : null
    }
    if (valueKind === 'takeProfit' && entry > 0) {
      rejection = side === 'BUY' && price <= entry
        ? '🎯 Take profit must be above the BUY entry price.'
        : side === 'SELL' && price >= entry
          ? '🎯 Take profit must be below the SELL entry price.'
          : null
    }
    if (rejection) {
      setSaveFeedback(rejection)
      return
    }
    const modeKey: keyof RiskConfig = valueKind === 'stopLoss'
      ? 'stopLossMode'
      : valueKind === 'takeProfit' ? 'takeProfitMode' : 'averageEntryMode'
    setFormDrafts((current) => ({
      ...current,
      [selectedPair]: {
        ...form,
        [valueKind]: price.toFixed(precision),
        [modeKey]: 'price',
      },
    }))
    setSaveFeedback(`✅ ${valueKind === 'stopLoss' ? 'Stop loss' : valueKind === 'takeProfit' ? 'Take profit' : 'Average entry'} set exactly to ${price.toFixed(precision)}`)
  }

  const priceGuides = chartQuery.data ? [
    { id: 'stopLoss', label: '🛑 STOP', value: stopPrice ? Number(stopPrice) : entryReference > 0 ? entryReference * 0.995 : latestPrice, color: '#fb7185' },
    { id: 'takeProfit', label: '🎯 TARGET', value: takeProfitPrice ? Number(takeProfitPrice) : entryReference > 0 ? entryReference * 1.01 : latestPrice, color: '#34d399' },
    { id: 'averageEntry', label: '⚖️ AVERAGE', value: averagePrice ? Number(averagePrice) : latestPrice, color: '#60a5fa' },
  ].filter((guide) => Number.isFinite(guide.value) && guide.value > 0) : []

  const modeOptions = (value: ProtectionMode, onChange: (mode: ProtectionMode) => void) => (
    <select value={value} onChange={(event) => onChange(event.target.value as ProtectionMode)}>
      <option value="price">Price</option><option value="percent">%</option><option value="pips">Pips</option>
    </select>
  )
  const renderValues = (values: ReturnType<typeof displayedValues>) => (
    <small className="calculated-price">Price: {values.price} · %: {values.percent} · Pips: {values.pips}</small>
  )
  const portfolioRiskMetrics = [
    {
      label: 'Open trades',
      controlLabel: 'Maximum open trades',
      currentValue: portfolioQuery.data?.openTrades ?? 0,
      limitValue: portfolioConfig?.maxOpenTrades ?? 5,
      percent: false,
      color: '#60a5fa',
      min: 1,
      max: 100,
      step: 1,
      onLimitChange: (value: number) => portfolioConfig && setPortfolioDraft({ ...portfolioConfig, maxOpenTrades: value }),
    },
    {
      label: 'Drawdown',
      controlLabel: 'Maximum drawdown',
      currentValue: portfolioQuery.data?.drawdownPercent ?? 0,
      limitValue: portfolioConfig?.maxDrawdownPercent ?? 10,
      percent: true,
      color: '#fb7185',
      min: 0.1,
      max: 100,
      step: 0.1,
      onLimitChange: (value: number) => portfolioConfig && setPortfolioDraft({ ...portfolioConfig, maxDrawdownPercent: value }),
    },
    {
      label: 'Daily loss',
      controlLabel: 'Daily loss limit',
      currentValue: portfolioQuery.data?.dailyLossPercent ?? 0,
      limitValue: portfolioConfig?.dailyLossLimitPercent ?? 2,
      percent: true,
      color: '#fbbf24',
      min: 0.1,
      max: 100,
      step: 0.1,
      onLimitChange: (value: number) => portfolioConfig && setPortfolioDraft({ ...portfolioConfig, dailyLossLimitPercent: value }),
    },
    {
      label: 'Margin usage',
      controlLabel: 'Maximum margin usage',
      currentValue: portfolioQuery.data?.marginUsedPercent ?? 0,
      limitValue: portfolioConfig?.maxMarginUsagePercent ?? 70,
      percent: true,
      color: '#a78bfa',
      min: 1,
      max: 100,
      step: 1,
      onLimitChange: (value: number) => portfolioConfig && setPortfolioDraft({ ...portfolioConfig, maxMarginUsagePercent: value }),
    },
  ]

  return (
    <>
      <header className="topbar">
        <div><p className="eyebrow">CONTROL CENTER / RISK</p><h2>Controls and exposure</h2><p className="settings-intro">Every order passes through these limits before it reaches the broker.</p></div>
        <span className={`status-pill ${isError || data?.killSwitch ? 'negative' : isLoading ? 'neutral' : 'online'}`}>
          {isError ? 'Risk status unavailable' : isLoading ? 'Checking risk status' : data?.killSwitch ? 'Kill switch active' : 'Risk controls clear'}
        </span>
      </header>

      <section className="panel page-panel portfolio-risk-panel" aria-label="Portfolio-wide risk controls">
        <div className="panel-header compact">
          <div><p className="eyebrow">🌐 ACCOUNT-WIDE · LIVE OANDA</p><h3>Portfolio risk cockpit</h3></div>
          <span className={`pill ${portfolioQuery.isError || portfolioQuery.data?.stopped || portfolioQuery.data?.killSwitch ? 'negative' : portfolioQuery.isLoading ? 'neutral' : 'positive'}`}>
            {portfolioQuery.isError ? 'Live risk unavailable' : portfolioQuery.isLoading ? 'Checking live risk…' : portfolioQuery.data?.stopped || portfolioQuery.data?.killSwitch ? '⛔ Trading stopped' : '✅ Trading armed'}
          </span>
        </div>
        <div className="portfolio-risk-layout">
          {portfolioQuery.data && !portfolioQuery.isError && <div className="portfolio-risk-metrics">
            {portfolioRiskMetrics.map((metric) => {
              const usage = metric.limitValue > 0 ? Math.min(100, metric.currentValue / metric.limitValue * 100) : 0
              const tone = usage >= 100 ? '#fb7185' : usage >= 75 ? '#fbbf24' : metric.color
              const formattedValue = metric.percent ? metric.currentValue.toFixed(2) : String(metric.currentValue)
              const formattedLimit = `${metric.limitValue}${metric.percent ? '%' : ''}`
              return <div className="portfolio-risk-metric" key={metric.label}>
                <div className="portfolio-risk-current-heading">
                  <span>{metric.label}</span>
                  <strong>{metric.percent ? `${formattedValue}%` : formattedValue}</strong>
                </div>
                <div
                  className="portfolio-risk-meter"
                  role="meter"
                  aria-valuemin={0}
                  aria-valuemax={metric.limitValue}
                  aria-valuenow={Math.min(metric.currentValue, metric.limitValue)}
                  aria-valuetext={`${formattedValue} of ${formattedLimit}`}
                  aria-label={`${metric.label} against its limit`}
                >
                  <span style={{ width: `${usage}%`, background: tone }} />
                </div>
                <small>{formattedValue} / {formattedLimit}</small>
              </div>
            })}
          </div>}
          {portfolioConfig && <>
            <div className="portfolio-risk-settings-strip" aria-label="Current account-wide settings">
              <div><span>Account exposure</span><strong>{portfolioConfig.maxAccountExposurePercent}%</strong></div>
              <div><span>Global stop</span><strong>{portfolioConfig.globalStopLossEnabled
                ? `${portfolioConfig.globalStopLossPips} pips`
                : 'Off'}</strong></div>
              <div>
                <span>Entry reference</span>
                <strong>{portfolioConfig.entryPriceSource === 'order_book_level'
                  ? `Book row · ${portfolioConfig.orderBookLevel}`
                  : ENTRY_PRICE_SOURCES.find((source) => source.value === portfolioConfig.entryPriceSource)?.label ?? 'Not set'}</strong>
              </div>
              <div><span>Trailing cycle</span><strong>{portfolioConfig.trailingTimeCycleMinutes} min</strong></div>
              <div><span>Activation offset</span><strong>{portfolioConfig.trailingActivationOffsetPips} pips</strong></div>
              <div><span>Initial gap</span><strong>{portfolioConfig.trailingGapPips} pips</strong></div>
            </div>
            <button
              id="portfolio-risk-controls-toggle"
              className="portfolio-risk-controls-toggle"
              type="button"
              aria-expanded={portfolioControlsExpanded}
              aria-controls="portfolio-risk-controls"
              onClick={() => setPortfolioControlsExpanded((expanded) => !expanded)}
            >
              <span>{portfolioControlsExpanded ? 'Hide account controls' : 'Adjust account-wide settings'}</span>
              <span className="portfolio-risk-controls-chevron" aria-hidden="true">⌄</span>
            </button>
            <div
              id="portfolio-risk-controls"
              className="portfolio-risk-controls-panel"
              aria-labelledby="portfolio-risk-controls-toggle"
              hidden={!portfolioControlsExpanded}
            >
              <div className="portfolio-risk-controls">
            {portfolioRiskMetrics.map((metric) => (
              <div className="portfolio-risk-control portfolio-risk-limit-control" key={metric.label}>
                <label>
                  <span>{metric.controlLabel}</span>
                  <strong>{metric.limitValue}{metric.percent ? '%' : ''}</strong>
                </label>
                <input
                  aria-label={metric.controlLabel}
                  type="range"
                  min={metric.min}
                  max={metric.max}
                  step={metric.step}
                  value={metric.limitValue}
                  onChange={(event) => metric.onLimitChange(Number(event.target.value))}
                />
              </div>
            ))}
            <div className="portfolio-risk-control"><label><span>Maximum account exposure</span><strong>{portfolioConfig.maxAccountExposurePercent}%</strong></label><input aria-label="Maximum account exposure" type="range" min="1" max="1000" step="1" value={portfolioConfig.maxAccountExposurePercent} onChange={(event) => setPortfolioDraft({ ...portfolioConfig, maxAccountExposurePercent: Number(event.target.value) })} /></div>
            <section className="portfolio-risk-correlation-control" aria-labelledby="account-correlated-orders-heading">
              <div className="portfolio-risk-global-stop-intro">
                <span className="portfolio-risk-global-stop-mark" aria-hidden="true">↔</span>
                <div>
                  <h4 id="account-correlated-orders-heading">Correlated-pair fill protection</h4>
                  <p>Allow related entry orders to remain pending together.</p>
                </div>
              </div>
              <label className="portfolio-risk-global-stop-toggle" htmlFor="account-cancel-correlated-orders">
                <input
                  id="account-cancel-correlated-orders"
                  type="checkbox"
                  checked={correlatedProtectionMutation.isPending
                    ? correlatedProtectionMutation.variables
                    : portfolioConfig.cancelCorrelatedOrdersOnFill}
                  disabled={correlatedProtectionMutation.isPending || portfolioMutation.isPending}
                  onChange={(event) => correlatedProtectionMutation.mutate(event.target.checked)}
                  aria-describedby="account-correlated-orders-help"
                />
                <span className="portfolio-risk-global-stop-switch" aria-hidden="true" />
                <span className="portfolio-risk-global-stop-toggle-copy">
                  <strong>{correlatedProtectionMutation.isPending
                    ? 'Saving…'
                    : portfolioConfig.cancelCorrelatedOrdersOnFill ? 'Enabled' : 'Disabled'}</strong>
                  <small id="account-correlated-orders-help">
                    While a trade is open, cancel pending entry orders sharing either currency—for example TRY/JPY and USD/JPY.
                  </small>
                  {correlatedProtectionMutation.isError && <small className="portfolio-risk-feedback negative" role="alert">
                    Could not save: {correlatedProtectionMutation.error instanceof Error
                      ? correlatedProtectionMutation.error.message
                      : 'Request failed'}
                  </small>}
                </span>
              </label>
            </section>
            <section className="portfolio-risk-global-stop-control" aria-labelledby="account-global-stop-heading">
              <div className="portfolio-risk-global-stop-intro">
                <span className="portfolio-risk-global-stop-mark" aria-hidden="true">⌖</span>
                <div>
                  <h4 id="account-global-stop-heading">Global stop loss</h4>
                  <p>Use one pip distance for new trades across every pair.</p>
                </div>
              </div>
              <label className="portfolio-risk-global-stop-toggle">
                <input
                  type="checkbox"
                  checked={portfolioConfig.globalStopLossEnabled}
                  onChange={(event) => setPortfolioDraft({
                    ...portfolioConfig,
                    globalStopLossEnabled: event.target.checked,
                  })}
                />
                <span className="portfolio-risk-global-stop-switch" aria-hidden="true" />
                <span className="portfolio-risk-global-stop-toggle-copy">
                  <strong>{portfolioConfig.globalStopLossEnabled ? 'Enabled for new trades' : 'Disabled'}</strong>
                  <small>When off, each pair uses its own risk setting or approved Hyperopt stop.</small>
                </span>
              </label>
              <label className="portfolio-risk-global-stop-distance" htmlFor="account-global-stop-pips">
                <span>Stop distance</span>
                <span className="portfolio-risk-global-stop-input">
                  <input
                    id="account-global-stop-pips"
                    aria-label="Global stop loss distance in pips"
                    type="number"
                    min="0.1"
                    max="10000"
                    step="0.1"
                    value={portfolioConfig.globalStopLossPips}
                    onChange={(event) => setPortfolioDraft({
                      ...portfolioConfig,
                      globalStopLossPips: event.target.value,
                    })}
                    disabled={!portfolioConfig.globalStopLossEnabled}
                  />
                  <span>pips</span>
                </span>
              </label>
              <p className="portfolio-risk-global-stop-note">
                When enabled, the default is 50 pips. If a trade comes within 10 pips of this stop while the volatility filter is aligned or neutral, it is extended once by 15 pips.
              </p>
            </section>
            <div className="portfolio-risk-control portfolio-risk-price-control">
              <label htmlFor="account-entry-price-source">
                <span>Entry price reference · all pairs</span>
                <strong>{ENTRY_PRICE_SOURCES.find((source) => source.value === portfolioConfig.entryPriceSource)?.label}</strong>
              </label>
              <input
                id="account-entry-price-source"
                aria-label="Account-wide entry price reference"
                aria-valuetext={ENTRY_PRICE_SOURCES.find((source) => source.value === portfolioConfig.entryPriceSource)?.label}
                type="range"
                min="0"
                max={ENTRY_PRICE_SOURCES.length - 1}
                step="1"
                value={Math.max(0, ENTRY_PRICE_SOURCES.findIndex((source) => source.value === portfolioConfig.entryPriceSource))}
                onChange={(event) => {
                  const source = ENTRY_PRICE_SOURCES[Number(event.target.value)]
                  if (source) setPortfolioDraft({ ...portfolioConfig, entryPriceSource: source.value })
                }}
              />
              <div className="portfolio-risk-choice-labels" aria-hidden="true">
                {ENTRY_PRICE_SOURCES.map((source) => (
                  <span className={source.value === portfolioConfig.entryPriceSource ? 'selected' : undefined} key={source.value}>
                    {source.value === 'order_book' ? 'Weighted depth' : source.value === 'order_book_level' ? 'Book row' : 'Market quote'}
                  </span>
                ))}
              </div>
              {portfolioConfig.entryPriceSource === 'order_book_level' && <div className="portfolio-risk-subcontrol">
                <label htmlFor="account-order-book-level">
                  <span>Order-book row</span>
                  <strong>{portfolioConfig.orderBookLevel}</strong>
                </label>
                <input
                  id="account-order-book-level"
                  aria-label="Account-wide order-book row"
                  type="range"
                  min="1"
                  max="10"
                  step="1"
                  value={portfolioConfig.orderBookLevel}
                  onChange={(event) => setPortfolioDraft({
                    ...portfolioConfig,
                    orderBookLevel: Number(event.target.value),
                  })}
                />
              </div>}
              <small>
                Applies to all pairs' entry-risk and size estimates. Row mode starts with a limit at the chosen row, moves toward row 1 every 10 minutes, then sends a market order. Missing rows block entry; failed depth reads use a one-pip-better limit. Weighted depth is unchanged.
              </small>
            </div>
            <div className="portfolio-risk-control portfolio-risk-cycle-control">
              <label htmlFor="account-trailing-time-cycle">
                <span>Trailing distance time cycle</span>
                <strong>{portfolioConfig.trailingTimeCycleMinutes} minutes</strong>
              </label>
              <input
                id="account-trailing-time-cycle"
                type="number"
                min="15"
                max="4320"
                step="15"
                value={portfolioConfig.trailingTimeCycleMinutes}
                onChange={(event) => setPortfolioDraft({
                  ...portfolioConfig,
                  trailingTimeCycleMinutes: Number(event.target.value),
                })}
                aria-describedby="account-trailing-time-cycle-help"
              />
              <small id="account-trailing-time-cycle-help">
                Starts at trade open. The activation offset and initial gap decrease continuously from their configured values to breakeven over this cycle. At cycle end, profitable positions near their best price may close if OANDA's minimum trailing distance cannot lock profit. Losing positions stay protected and may close after two cycles only when price is within 2 pips of entry. Use 15-minute steps (15–4320 minutes).
              </small>
            </div>
            <div className="portfolio-risk-control portfolio-risk-buffer-control">
              <label htmlFor="account-trailing-activation-offset">
                <span>Trailing activation offset (open-trade profit buffer)</span>
                <strong>{portfolioConfig.trailingActivationOffsetPips} pips</strong>
              </label>
              <input
                id="account-trailing-activation-offset"
                aria-label="Account-wide trailing activation offset in pips"
                type="number"
                min="0.1"
                max="10000"
                step="0.1"
                value={portfolioConfig.trailingActivationOffsetPips}
                onChange={(event) => setPortfolioDraft({
                  ...portfolioConfig,
                  trailingActivationOffsetPips: event.target.value,
                })}
              />
              <small id="account-trailing-activation-offset-help">
                Initial favorable move required before profit trailing activates. It decreases smoothly to 0 pips by the end of the configured time cycle.
              </small>
              <label htmlFor="account-trailing-gap">
                <span>Initial trailing gap</span>
                <strong>{portfolioConfig.trailingGapPips} pips</strong>
              </label>
              <input
                id="account-trailing-gap"
                aria-label="Account-wide initial trailing gap in pips"
                type="number"
                min="0.1"
                max="10000"
                step="0.1"
                value={portfolioConfig.trailingGapPips}
                onChange={(event) => setPortfolioDraft({
                  ...portfolioConfig,
                  trailingGapPips: event.target.value,
                })}
              />
              <small id="account-trailing-gap-help">
                Starts at this gap and decreases smoothly to 0 pips over the time cycle. The live broker gap also responds to profit and 5-minute ATR, and never goes below OANDA's minimum distance.
              </small>
            </div>
            <div className="portfolio-risk-actions">
              <button className="secondary-action" type="button" disabled={portfolioMutation.isPending || correlatedProtectionMutation.isPending || !trailingSettingsValid} onClick={() => portfolioMutation.mutate(portfolioConfig)}>{portfolioMutation.isPending ? 'Saving…' : '💾 Save portfolio settings'}</button>
              <button className={portfolioConfig.stopped ? 'primary-action' : 'risk-emergency-button'} type="button" disabled={portfolioMutation.isPending || correlatedProtectionMutation.isPending || !trailingSettingsValid} onClick={() => portfolioMutation.mutate({ ...portfolioConfig, stopped: !portfolioConfig.stopped, stopReason: !portfolioConfig.stopped ? 'Manually stopped from the portfolio risk panel' : null })}>{portfolioConfig.stopped ? '▶ Resume trading' : '⛔ Stop new trades'}</button>
            </div>
            {!trailingSettingsValid && <small className="portfolio-risk-feedback negative" role="alert">Use positive pip distances and a 15-minute cycle between 15 and 4320 minutes.</small>}
            {portfolioMutation.isSuccess && <small className="portfolio-risk-feedback positive">✅ Portfolio risk settings saved</small>}
            {portfolioMutation.isError && <small className="portfolio-risk-feedback negative">⚠️ {portfolioMutation.error instanceof Error ? portfolioMutation.error.message : 'Save failed'}</small>}
              </div>
            </div>
          </>}
        </div>
        {portfolioQuery.isError && <p className="risk-helper risk-trade-status--error" role="alert">Live portfolio risk could not be loaded. New-trade creation is blocked while the server cannot verify account limits.</p>}
        {!portfolioQuery.isError && portfolioQuery.data?.stopReason && <div className="portfolio-risk-stop-banner"><strong>Portfolio stop active</strong><span>{portfolioQuery.data.stopReason}</span></div>}
      </section>

      {data && !isError && <section className="risk-snapshot" aria-label="Risk snapshot">
        <div><span>Daily loss</span><strong>{data.dailyLoss}</strong><small>Policy limit</small></div>
        <div><span>Max exposure</span><strong>{data.maxExposure}</strong><small>Across open positions</small></div>
        <div><span>Margin level</span><strong>{data.marginLevel}</strong><small>Account health</small></div>
        <div className={data.killSwitch ? 'danger' : 'safe'}><span>Execution gate</span><strong>{data.killSwitch ? 'Blocked' : 'Armed'}</strong><small>{data.killSwitch ? 'Manual review required' : 'Pre-trade checks active'}</small></div>
      </section>}

      <section className="panel page-panel">
        <div className="panel-header compact market-panel-heading">
          <div><p className="eyebrow">Risk map</p><h3>Price-based protection</h3></div>
          <div className="risk-map-header-actions">
            <div className="chart-controls"><select aria-label="Risk pair" value={selectedPair} onChange={(event) => setPair(event.target.value)}>{availablePairs.length ? availablePairs.map((item) => <option key={item} value={item}>{item}</option>) : <option value="" disabled>No configured pairs</option>}</select><ChartDataControls timeframe={timeframe} countMultiplier={countMultiplier} onTimeframeChange={setTimeframeOverride} onCountMultiplierChange={setCountMultiplier} extendedCandleOptions /></div>
            <button type="button" className="secondary-action market-expand-button" aria-expanded={riskMapExpanded} onClick={() => setRiskMapExpanded((expanded) => !expanded)}>{riskMapExpanded ? 'Collapse chart' : 'Expand chart'}</button>
          </div>
        </div>
        {riskMapExpanded && <><div className="risk-active-pairs" aria-label="Pairs with active trades">
          <span className="risk-active-pairs-label">🟢 Active trades</span>
          {positionsQuery.isLoading && <small>Loading live pairs…</small>}
          {!positionsQuery.isLoading && activePairs.map((activePair) => <button type="button" key={activePair} className={normalizePair(selectedPair) === activePair ? 'active' : ''} onClick={() => setPair(availablePairs.find((item) => normalizePair(item) === activePair) ?? activePair)}>↗ {activePair}</button>)}
          {!positionsQuery.isLoading && !activePairs.length && <small>📭 No open pair</small>}
        </div>
        {!availablePairs.length && <p className="risk-helper">No trading pairs are configured. Add at least one pair in Setup to view risk controls.</p>}
        <p className="risk-helper">🎯 Choose a level, then drag its colored horizontal guide across the chart to set the exact price. Use Arrow Up/Down when the guide is keyboard-focused.</p>
        {saveFeedback && <p className="risk-helper" role="status">{saveFeedback}</p>}
        <div className="chart-controls risk-click-controls"><button type="button" className={`risk-guide-stop${selection === 'stopLoss' ? ' selected' : ''}`} onClick={() => setSelection('stopLoss')}>🛑 Set stop loss</button><button type="button" className={`risk-guide-target${selection === 'takeProfit' ? ' selected' : ''}`} onClick={() => setSelection('takeProfit')}>🎯 Set take profit</button><button type="button" className={`risk-guide-average${selection === 'averageEntry' ? ' selected' : ''}`} onClick={() => setSelection('averageEntry')}>⚖️ Set average entry</button></div>
        {chartQuery.isLoading && <p>Loading OANDA chart…</p>}
        {chartQuery.isError && <p role="alert">{chartQuery.error instanceof Error ? chartQuery.error.message : 'Risk chart data unavailable from OANDA.'}</p>}
        {form?.side === 'AUTO' && autoSideAnalysisMatchesDraft && autoSideQuery.data && <div className="auto-side-chart-legend" aria-label="Auto side chart legend">
          <span><i className="auto-side-chart-swatch hourly" aria-hidden="true" /> Hourly condition</span>
          <span><i className="auto-side-chart-swatch daily" aria-hidden="true" /> Daily condition</span>
          <span><i className="auto-side-chart-swatch daily-neutral" aria-hidden="true" /> Daily no-trend / neutral</span>
          <span><i className="auto-side-chart-swatch approved" aria-hidden="true" /> Both conditions met</span>
          <small>Amber marks a NEUTRAL trend or overlapping position intervals; mixed Daily/Hourly trends block entries.</small>
        </div>}
        {chartQuery.data && <ForexChart
          data={chartQuery.data}
          activePriceGuide={selection ?? undefined}
          priceGuides={priceGuides}
          approvalZones={form?.side === 'AUTO' && autoSideAnalysisMatchesDraft ? autoSideQuery.data?.permissionZones : []}
          dailyPermissionZones={form?.side === 'AUTO' && autoSideAnalysisMatchesDraft ? autoSideQuery.data?.dailyPermissionZones : []}
          dailyNeutralZones={form?.side === 'AUTO' && autoSideAnalysisMatchesDraft ? autoSideQuery.data?.dailyNeutralZones : []}
          hourlyPermissionZones={form?.side === 'AUTO' && autoSideAnalysisMatchesDraft ? autoSideQuery.data?.hourlyPermissionZones : []}
          autoSideThresholds={form?.side === 'AUTO' ? autoSideThresholds : undefined}
          autoSidePositions={form?.side === 'AUTO' && autoSideAnalysisMatchesDraft && autoSideQuery.data
            ? {
              daily: autoSideQuery.data.dailyPositionPercent,
              hourly: autoSideQuery.data.hourlyPositionPercent,
              approvedSide: autoSideQuery.data.approvedSide,
              dailyNeutral: autoSideQuery.data.dailyIsNeutral,
              hourlyNeutral: autoSideQuery.data.hourlyIsNeutral,
            }
            : undefined}
          onAutoSideThresholdChange={form?.side === 'AUTO' ? updateAutoSideThreshold : undefined}
          onAutoSideCalculate={form?.side === 'AUTO' ? calculateAutoSideThresholds : undefined}
          onAutoSideApplySuggestion={form?.side === 'AUTO' && autoSideSuggestion
            ? () => applyAutoSideThresholds(autoSideSuggestion)
            : undefined}
          autoSideSuggestionApplied={autoSideSuggestionApplied}
          autoSideCalculation={form?.side === 'AUTO' ? autoSideCalculation : undefined}
          volatilityPositionHistory={form?.side === 'AUTO' && autoSideAnalysisMatchesDraft
            ? autoSideQuery.data?.positionHistory
            : undefined}
          height={546}
          onPriceGuideChange={(id, price) => setChartPrice(price, id as ProtectedValue)}
        />}
        </>}
      </section>

      <section className="content-grid risk-parent-grid">
        <div className="panel risk-parent-panel risk-parent-panel--policy">
          <div className="panel-header compact"><div><p className="eyebrow">🧭 TRADE WORKFLOW</p><h3>Position &amp; policy</h3></div></div>
          <div className="risk-parent-stack">
            <div className="panel risk-child-panel risk-child-panel--trade">
              <div className="panel-header compact"><div><p className="eyebrow">💹 POST-TRADE · OANDA LIVE</p><h3>{selectedPair} trade status</h3></div><span className={`pill ${trades.length ? 'risk-trade-open-pill' : 'neutral'}`}>{trades.length ? '🟢' : '💤'} {trades.length} open</span></div>
              {positionsQuery.isLoading && <p className="risk-trade-status"><span aria-hidden="true">⏳</span> Loading open trades from OANDA…</p>}
              {positionsQuery.isError && <p className="risk-trade-status risk-trade-status--error" role="alert"><span aria-hidden="true">⚠️</span> {positionsQuery.error instanceof Error ? positionsQuery.error.message : 'Could not load live OANDA trades.'}</p>}
              {!positionsQuery.isLoading && !positionsQuery.isError && !trades.length && <p className="risk-trade-status"><span aria-hidden="true">📭</span> No open OANDA trade for {selectedPair}; live market data remains available.</p>}
              {trades.length > 0 && <>
                {trades.length > 1 && <label className="field-block"><span>🎯 Trade to control</span><select value={selectedTrade?.id ?? ''} onChange={(event) => setSelectedTradeId(event.target.value)}>{trades.map((trade) => <option key={trade.id} value={trade.id}>{trade.id} · {trade.side === 'BUY' ? '🟢 LONG' : '🔴 SHORT'} · {trade.units} units</option>)}</select></label>}
                {selectedTrade && <div className="risk-summary">
                  <div><span>↕️ Side / units</span><strong>{selectedTrade.side === 'BUY' ? '🟢 LONG' : '🔴 SHORT'} · {Number(selectedTrade.units).toLocaleString()}</strong></div>
                  <div><span>🎯 Entry / current</span><strong>{Number(selectedTrade.entryPrice).toFixed(precision)} / {selectedTrade.currentPrice ? Number(selectedTrade.currentPrice).toFixed(precision) : '—'}</strong></div>
                  <div><span>{Number(selectedTrade.pnl) > 0 ? '📈' : Number(selectedTrade.pnl) < 0 ? '📉' : '➖'} Selected trade P/L</span><strong className={Number(selectedTrade.pnl) < 0 ? 'negative' : Number(selectedTrade.pnl) > 0 ? 'positive' : 'risk-pnl-neutral'}>{Number(selectedTrade.pnl) > 0 ? '+' : ''}{selectedTrade.pnl} {accountCurrency}</strong></div>
                  <div><span>{pairProfitLoss > 0 ? '📈' : pairProfitLoss < 0 ? '📉' : '➖'} Pair net P/L</span><strong className={pairProfitLoss < 0 ? 'negative' : pairProfitLoss > 0 ? 'positive' : 'risk-pnl-neutral'}>{pairProfitLoss > 0 ? '+' : ''}{pairProfitLoss.toFixed(2)} {accountCurrency}</strong></div>
                </div>}
              </>}
              <div className="risk-summary">
                <div><span>💱 OANDA bid / ask</span><strong>{quote ? `${Number(quote.bid).toFixed(precision)} / ${Number(quote.ask).toFixed(precision)}` : '—'}</strong></div>
                <div><span>📏 Instrument pip</span><strong>{quote?.pipSize ? `${quote.pipSize} ${quote.quoteCurrency ?? ''}` : 'Unavailable'}</strong></div>
              </div>
              {quoteQuery.isError && <p className="risk-trade-status risk-trade-status--error" role="alert"><span aria-hidden="true">⚠️</span> OANDA live quote unavailable; broker controls are disabled.</p>}
              {quote && <small className="risk-trade-updated">🟢 Quote updated {new Date(quote.time).toLocaleTimeString()} · {quote.environment}</small>}
              <section className="risk-pair-volume" aria-label={`${selectedPair} trade volume`}>
                <div className="risk-pair-volume-heading">
                  <div><span>📊 {selectedPair} volume usage</span><small>Open pair volume compared with remaining OANDA capacity</small></div>
                  {pairVolumeBreakdownAvailable && pairTotalCapacityUnits > 0 && <strong>{pairUsedPercent.toFixed(1)}% used</strong>}
                </div>
                {pairVolumeBreakdownAvailable && pairTotalCapacityUnits > 0 ? (
                  <div className="risk-pair-volume-content">
                    <div
                      className="risk-pair-volume-donut"
                      style={pairVolumeDonutStyle}
                      role="img"
                      aria-label={`${selectedPair}: ${pairUsedUnits.toLocaleString()} units used in open trades; ${pairRemainingUnits.toLocaleString()} units remaining across OANDA long and short capacity`}
                    >
                      <div className="risk-pair-volume-donut-center">
                        <strong>{pairUsedPercent.toFixed(0)}%</strong>
                        <small>used</small>
                      </div>
                    </div>
                    <div className="risk-pair-volume-legend">
                      <div><span className="risk-pair-volume-dot used" /><span>🔴 Open trade volume</span><strong>{pairUsedUnits.toLocaleString()} units</strong></div>
                      <div><span className="risk-pair-volume-dot remaining" /><span>🔵 Remaining OANDA capacity</span><strong>{pairRemainingUnits.toLocaleString()} units</strong></div>
                    </div>
                  </div>
                ) : <p className="risk-trade-status">{positionsQuery.isLoading
                  ? '⏳ Waiting for open trades and OANDA unit limits…'
                  : positionsQuery.isError
                    ? '⚠️ Open trade data is unavailable; volume usage cannot be calculated.'
                    : !quote
                      ? '⏳ Waiting for live OANDA unit limits…'
                      : pairVolumeBreakdownAvailable
                        ? 'ℹ️ OANDA reports no remaining unit capacity for this pair.'
                        : 'ℹ️ OANDA did not return complete LONG/SHORT unit limits; volume usage cannot be calculated.'}</p>}
              </section>
            </div>

            <div className="panel risk-controls-panel risk-child-panel risk-child-panel--policy">
          <div className="panel-header compact">
            <div><p className="eyebrow">🛡️ TRADE WORKFLOW · PER-PAIR POLICY</p><h3>Automatic trade controls</h3><p className="risk-panel-intro">Saved here, these settings apply to automatic entries and open-trade trailing for this pair.</p></div>
            <div className="risk-policy-header-actions">
              <label className="risk-policy-pair">
                <span>Pair</span>
                <select aria-label="Before order policy pair" value={selectedPair} onChange={(event) => setPair(event.target.value)}>
                  {availablePairs.length ? availablePairs.map((item) => <option key={item} value={item}>{item}</option>) : <option value="" disabled>No configured pairs</option>}
                </select>
              </label>
              <span className="pill neutral">🛡️ {form?.source ?? 'default-policy'}</span>
            </div>
          </div>
          {form && <>
            <div className="settings-grid risk-settings-grid">
              <label className="field-block">
                <span>Max exposure</span>
                <div className="value-mode">
                  <input type="number" min="0.01" max={form.maxExposureMode === 'margin_percent' ? '100' : undefined} step="any" inputMode="decimal" value={form.maxExposure} onChange={(event) => update('maxExposure', event.target.value)} />
                  <select aria-label="Maximum exposure mode" value={form.maxExposureMode} onChange={(event) => update('maxExposureMode', event.target.value as RiskConfig['maxExposureMode'])}>
                    <option value="margin_gbp">GBP margin</option>
                    <option value="margin_percent">% available margin</option>
                    <option value="units">Units</option>
                    {(form.maxExposureMode === 'absolute' || form.maxExposureMode === 'percent') && <option value={form.maxExposureMode}>Legacy notional cap</option>}
                  </select>
                </div>
                <small className="risk-field-help">🔒 Units is the per-order ceiling. OANDA also enforces the live maximum order size and remaining maximum position size; a reported maximumPositionSize of 0 is treated as no additional cap.</small>
              </label>
              <div className="field-block risk-exposure-slider">
                <div className="risk-slider-heading"><span>Live OANDA limit selector</span><strong>{exposureSliderMaximum > 0 ? `${Math.min(Number(form.maxExposure), exposureSliderMaximum).toLocaleString(undefined, { maximumFractionDigits: 2 })} / ${exposureSliderMaximum.toLocaleString(undefined, { maximumFractionDigits: 2 })} ${form.maxExposureMode === 'units' ? 'units' : form.maxExposureMode === 'margin_gbp' ? 'GBP' : '%'}` : 'Live limit unavailable'}</strong></div>
                <input
                  type="range"
                  aria-label="Maximum exposure from live OANDA limits"
                  min="0"
                  max={exposureSliderMaximum > 0 ? exposureSliderMaximum : 100}
                  step={exposureSliderStep}
                  value={Math.min(Number(form.maxExposure) || 0, exposureSliderMaximum > 0 ? exposureSliderMaximum : 0)}
                  disabled={exposureSliderMaximum <= 0}
                  onChange={(event) => update('maxExposure', event.target.value)}
                />
                <div className="risk-slider-labels"><small>0</small><small>{form.maxExposureMode === 'units' ? `${liveUnitsLimit.toLocaleString()} units available · order max ${Number.isFinite(maximumOrderUnits) && maximumOrderUnits > 0 ? maximumOrderUnits.toLocaleString() : 'not reported'} · position max ${Number.isFinite(maximumPositionSize) && maximumPositionSize > 0 ? maximumPositionSize.toLocaleString() : 'not limiting'}` : form.maxExposureMode === 'margin_gbp' ? `£${Number.isFinite(liveMarginLimitGbp) ? liveMarginLimitGbp.toLocaleString(undefined, { maximumFractionDigits: 2 }) : '—'} available` : form.maxExposureMode === 'margin_percent' ? '100% available margin' : 'Select one of the live modes to use the slider'}</small></div>
              </div>
              <fieldset className="risk-side-field">
                <legend>Allowed side</legend>
                <div className="risk-side-options" role="radiogroup" aria-label="Allowed side">
                  {([
                    { value: 'BOTH', label: 'Both directions', icon: '↕️', detail: 'LONG + SHORT' },
                    { value: 'LONG', label: 'Long only', icon: '🟢', detail: 'Buy / LONG' },
                    { value: 'SHORT', label: 'Short only', icon: '🔴', detail: 'Sell / SHORT' },
                    { value: 'NONE', label: 'Pause entries', icon: '⏸️', detail: 'No new trades' },
                    { value: 'AUTO', label: 'Auto side', icon: '🧭', detail: 'Daily + hourly trend' },
                  ] as const).map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      role="radio"
                      aria-checked={form.side === option.value}
                      className={`risk-side-option ${form.side === option.value ? 'selected' : ''} risk-side-option--${option.value.toLowerCase()}`}
                      onClick={() => update('side', option.value)}
                    >
                      <span className="risk-side-icon" aria-hidden="true">{option.icon}</span>
                      <span className="risk-side-label">{option.label}</span>
                      <small>{option.detail}</small>
                    </button>
                  ))}
                </div>
              </fieldset>
              {form.side === 'AUTO' && <section className="auto-side-settings" aria-label="Auto side confirmation settings">
                <div className="auto-side-settings-heading">
                  <div>
                    <strong>Daily + hourly trend and volatility filter</strong>
                    <small>Entries require matching non-neutral Daily and Hourly EMA(20) slope/ATR states and matching position intervals. The trend state is UP above +0.25 ATR, DOWN below -0.25 ATR, otherwise NEUTRAL; unavailable history also blocks entry. Hyperopt min/max limit the position cutoffs tested by Calculator.</small>
                  </div>
                  <button
                    type="button"
                    className="auto-side-refresh"
                    onClick={() => autoSideQuery.refetch()}
                    disabled={autoSideQuery.isFetching || !autoSideRequestMatchesDraft}
                  >
                    {autoSideQuery.isFetching ? 'Checking…' : 'Refresh'}
                  </button>
                </div>
                <div className="auto-side-thresholds">
                  <strong className="auto-side-manual-heading">Current cutoffs · manual fine-tuning</strong>
                  {([
                    { key: 'dailyLongMin', label: 'Daily LONG minimum', operator: '>' },
                    { key: 'dailyLongMax', label: 'Daily LONG maximum', operator: '<' },
                    { key: 'dailyShortMin', label: 'Daily SHORT minimum', operator: '>' },
                    { key: 'dailyShortMax', label: 'Daily SHORT maximum', operator: '<' },
                    { key: 'hourlyLongMin', label: 'Hourly LONG minimum', operator: '>' },
                    { key: 'hourlyLongMax', label: 'Hourly LONG maximum', operator: '<' },
                    { key: 'hourlyShortMin', label: 'Hourly SHORT minimum', operator: '>' },
                    { key: 'hourlyShortMax', label: 'Hourly SHORT maximum', operator: '<' },
                  ] as const).map(({ key, label, operator }) => (
                    <div className={`auto-side-cutoff-field ${key.toLowerCase().includes('long') ? 'long' : 'short'}`} key={key}>
                      <label className="field-block auto-side-range-field">
                        <span>{label} <output>{autoSideThresholds[key]}%</output></span>
                        <input type="range" min="0" max="100" step="1" value={autoSideThresholds[key]}
                          aria-label={label}
                          aria-valuetext={`${autoSideThresholds[key]} percent`}
                          onChange={(event) => updateAutoSideThreshold(key, Number(event.target.value))} />
                        <small>{key.startsWith('daily') ? 'Daily' : 'Hourly'} position {operator} {autoSideThresholds[key]}%</small>
                      </label>
                      <div className="auto-side-search-bounds" aria-label={`${label} calculator search bounds`}>
                        <label className="field-block">
                          <span>Hyperopt min</span>
                          <input type="number" min="0" max="100" step="1"
                            value={autoSideThresholdBounds[key].min}
                            aria-label={`${label} Hyperopt search minimum`}
                            onChange={(event) => updateAutoSideThresholdBound(key, 'min', Number(event.target.value))} />
                        </label>
                        <label className="field-block">
                          <span>Hyperopt max</span>
                          <input type="number" min="0" max="100" step="1"
                            value={autoSideThresholdBounds[key].max}
                            aria-label={`${label} Hyperopt search maximum`}
                            onChange={(event) => updateAutoSideThresholdBound(key, 'max', Number(event.target.value))} />
                        </label>
                      </div>
                    </div>
                  ))}
                  <label className="field-block auto-side-range-field auto-side-balance-field">
                    <span>Volatility filter balance <output>{autoSideBalance > 0 ? '+' : ''}{autoSideBalance}%</output></span>
                    <input type="range" min={autoSideBalanceMinimum} max={autoSideBalanceMaximum} step="1"
                      value={autoSideBalance}
                      aria-label="Balance daily and hourly volatility thresholds"
                      aria-valuetext={`${autoSideBalance}% adjustment: daily ${autoSideBalance > 0 ? 'up' : autoSideBalance < 0 ? 'down' : 'unchanged'}, hourly in the opposite direction`}
                      onChange={(event) => updateAutoSideBalance(Number(event.target.value))} />
                    <small>Each +1% raises daily and lowers hourly by 1%; moving left reverses both.</small>
                  </label>
                </div>
                {autoSideThresholds.dailyLongMin === 0
                  && autoSideThresholds.dailyShortMax === 100
                  && autoSideThresholds.hourlyLongMin === 100
                  && autoSideThresholds.hourlyShortMax === 0
                  && <p className="auto-side-status" role="note">At these default thresholds, no side can pass the hourly filter. Adjust the thresholds to allow Auto side entries.</p>}
                {autoSideThresholdsUnsaved && <p className="auto-side-status" role="status">Previewing these cutoff values and search bounds; save the policy to keep them.</p>}
                {!autoSideAnalysisMatchesDraft && !autoSideQuery.isError && <p className="auto-side-status" role="status">Updating the live volatility preview…</p>}
                {autoSideQuery.isLoading && <p className="auto-side-status" role="status">Reading completed D1/H1 candles and the current OANDA quote…</p>}
                {autoSideQuery.isError && autoSideRequestMatchesDraft && <p className="auto-side-status error" role="alert">{autoSideQuery.error instanceof Error ? autoSideQuery.error.message : 'Auto side analysis is unavailable.'}</p>}
                {autoSideQuery.data && autoSideAnalysisMatchesDraft && <div className="auto-side-metrics" aria-live="polite">
                  <div>
                    <strong>Daily trend · position</strong>
                    <span>{autoSideQuery.data.dailyPositionPercent === null
                      ? 'Unavailable'
                      : `${autoSideQuery.data.dailyPositionPercent.toFixed(1)}% · ${autoSideQuery.data.dailyTrendState} trend · ${autoSideQuery.data.dailyIsNeutral
                        ? 'NEUTRAL · trend or overlapping position intervals'
                        : `LONG > ${autoSideThresholds.dailyLongMin}% and < ${autoSideThresholds.dailyLongMax}% / SHORT > ${autoSideThresholds.dailyShortMin}% and < ${autoSideThresholds.dailyShortMax}%`}`}</span>
                    <small>EMA(20) five-bar slope / ATR(14): {autoSideQuery.data.dailyTrendScore === null ? 'unavailable' : autoSideQuery.data.dailyTrendScore.toFixed(3)} · 7 completed D1 candles for position.</small>
                  </div>
                  <div>
                    <strong>Hourly trend · position</strong>
                    <span>{autoSideQuery.data.hourlyPositionPercent === null
                      ? 'Unavailable'
                      : `${autoSideQuery.data.hourlyPositionPercent.toFixed(1)}% · ${autoSideQuery.data.hourlyTrendState} trend · ${autoSideQuery.data.hourlyIsNeutral
                        ? 'NEUTRAL · trend or overlapping position intervals'
                        : `LONG > ${autoSideThresholds.hourlyLongMin}% and < ${autoSideThresholds.hourlyLongMax}% / SHORT > ${autoSideThresholds.hourlyShortMin}% and < ${autoSideThresholds.hourlyShortMax}%`}`}</span>
                    <small>EMA(20) five-bar slope / ATR(14): {autoSideQuery.data.hourlyTrendScore === null ? 'unavailable' : autoSideQuery.data.hourlyTrendScore.toFixed(3)} · position in the H1 EMA(4) high-low band.</small>
                  </div>
                  <p className={`auto-side-consensus${autoSideQuery.data.dailyIsNeutral || autoSideQuery.data.hourlyIsNeutral
                    ? ' neutral'
                    : autoSideQuery.data.approvedSide ? ` ${autoSideQuery.data.approvedSide.toLowerCase()}` : ''}`}>
                    {autoSideQuery.data.dailyIsNeutral
                      ? `NEUTRAL · Daily trend is ${autoSideQuery.data.dailyTrendState}`
                      : autoSideQuery.data.hourlyIsNeutral
                        ? `NEUTRAL · Hourly trend is ${autoSideQuery.data.hourlyTrendState}`
                        : autoSideQuery.data.dailyTrendState !== autoSideQuery.data.hourlyTrendState
                          ? `NO TRADE · Daily ${autoSideQuery.data.dailyTrendState} and Hourly ${autoSideQuery.data.hourlyTrendState} disagree`
                        : autoSideQuery.data.approvedSide
                          ? `${autoSideQuery.data.approvedSide} entries approved`
                          : 'No unique direction passes both trend and position filters'}
                  </p>
                </div>}
              </section>}
            </div>
            <p className="risk-helper">ℹ️ Position sizing uses the risk fraction already configured in Setup. Exposure and direction limits apply before an automatic order; account-wide trailing applies only to open automated trades when approved Hyperopt has trailing enabled.</p>
            <section className="risk-margin-panel" aria-label="OANDA margin usage">
              <div className="risk-margin-heading">
                <div><span>Account margin</span><small>Live OANDA account · {quote?.accountCurrency ?? '—'}</small></div>
                {marginBreakdownAvailable && <strong>{marginUsedPercent.toFixed(1)}% used</strong>}
              </div>
              {marginBreakdownAvailable ? (
                <div className="risk-margin-breakdown">
                  <div
                    className="risk-margin-donut"
                    style={marginDonutStyle}
                    role="img"
                    aria-label={`Margin used ${marginUsedValue.toLocaleString()} ${quote?.accountCurrency ?? ''}; remaining ${marginAvailableValue.toLocaleString()} ${quote?.accountCurrency ?? ''}`}
                  >
                    <div className="risk-margin-donut-center">
                      <strong>{marginUsedPercent.toFixed(0)}%</strong>
                      <small>used</small>
                    </div>
                  </div>
                  <div className="risk-margin-legend">
                    <div><span className="risk-margin-dot used" /><span>Used</span><strong>{marginUsedValue.toLocaleString(undefined, { maximumFractionDigits: 2 })} {quote?.accountCurrency ?? ''}</strong></div>
                    <div><span className="risk-margin-dot remaining" /><span>Remaining</span><strong>{marginAvailableValue.toLocaleString(undefined, { maximumFractionDigits: 2 })} {quote?.accountCurrency ?? ''}</strong></div>
                  </div>
                </div>
              ) : <p className="risk-helper">OANDA margin-used and available values are not both available; the usage chart cannot be calculated.</p>}
            </section>
            <small className="calculated-price">
              Available units and margin are indicative and can change before the order reaches OANDA
              {quote?.time ? ` · quote ${new Date(quote.time).toLocaleTimeString()}` : ''}.
              The % mode caps the share of current available margin; GBP mode limits required margin. Leverage is determined by OANDA.
            </small>
          </>}
          {saveFeedback && <p className="risk-save-feedback" role="status">{saveFeedback}</p>}
          <div className="risk-action-row">
            <button
              type="button"
              className="risk-action-button"
              onClick={() => {
                if (!form) return
                setSaveFeedback(null)
                saveMutation.mutate(form, {
                  onSuccess: () => setSaveFeedback('Risk policy saved and connected to automatic execution.'),
                  onError: (error) => setSaveFeedback(error instanceof Error ? error.message : 'Risk policy was rejected by the backend.'),
                })
              }}
              disabled={!form || saveMutation.isPending}
            >
              {saveMutation.isPending ? '⏳ Saving…' : '💾 Save risk policy'}
            </button>
          </div>
              </div>
          </div>
        </div>

        <div className="panel risk-parent-panel risk-parent-panel--market">
          <div className="panel-header compact"><div><p className="eyebrow">📊 MARKET &amp; EXECUTION</p><h3>Market data &amp; trade actions</h3></div></div>
          <div className="risk-parent-stack">
              <div className="panel risk-child-panel risk-child-panel--market">
                <div className="panel-header compact"><div><p className="eyebrow">🌡️ MARKET RANGE · OANDA</p><h3>Daily volatility estimate</h3></div><span className="pill neutral">D1 · 7 days</span></div>
                {volatilityQuery.isLoading && <p>Loading daily candles from OANDA…</p>}
                {volatilityQuery.isError && <p role="alert">{volatilityQuery.error instanceof Error ? volatilityQuery.error.message : 'Daily OANDA candles unavailable.'}</p>}
                {!volatilityQuery.isLoading && !volatilityQuery.isError && (Number.isFinite(volatilityPercent)
                  ? <>
                    <div
                      className="volatility-range-visual"
                      role="meter"
                      aria-label={`${selectedPair} latest price relative to its seven-day high and low`}
                      aria-valuemin={volatilityLow}
                      aria-valuemax={volatilityHigh}
                      aria-valuenow={Number.isFinite(latestPrice)
                        ? Math.min(volatilityHigh, Math.max(volatilityLow, latestPrice))
                        : undefined}
                      aria-valuetext={`${Number.isFinite(latestPrice) ? latestPrice.toFixed(precision) : 'Price unavailable'}; ${Number.isFinite(latestPrice) ? `${rangeMarkerPosition.toFixed(1)}% of range` : 'Range position unavailable'}; ${priceRangeStatus}`}
                    >
                      <strong className="volatility-range-price" style={{ left: `${rangeLabelPosition}%` }}>
                        {Number.isFinite(latestPrice) ? latestPrice.toFixed(precision) : 'Price unavailable'}
                      </strong>
                      <div className="volatility-range-track">
                        <span className="volatility-range-midpoint" />
                        {Number.isFinite(latestPrice) && <span className="volatility-range-marker" style={{ left: `${rangeMarkerPosition}%` }} />}
                      </div>
                      <div className="volatility-range-labels risk-volatility-range-labels">
                        <span><strong>0%</strong><small>7-day low · {volatilityLow.toFixed(precision)}</small></span>
                        <span><strong>100%</strong><small>7-day high · {volatilityHigh.toFixed(precision)}</small></span>
                      </div>
                      <small className={`volatility-range-status ${pricePositionPercent < 0 || pricePositionPercent > 100 ? 'outside' : ''}`}>
                        {priceRangeStatus} · {Number.isFinite(latestPrice) ? `${rangeMarkerPosition.toFixed(1)}% of range` : 'Range position unavailable'}
                      </small>
                    </div>
                    <div className="risk-summary"><div><span>High-low range</span><strong>{volatilityPercent.toFixed(2)}%</strong></div><div><span>Daily candles</span><strong>{volatilityCandles.length} / 7</strong></div></div>
                  </>
                  : <p>Not enough OANDA daily candles to calculate the 7-day range.</p>)}
              </div>

              <div className="panel risk-child-panel risk-child-panel--market">
                <div className="panel-header compact">
                  <div><p className="eyebrow">🌡️ MARKET RANGE · OANDA</p><h3>Hourly volatility estimate</h3></div>
                  <span className="pill neutral">H1 · EMA(4)</span>
                </div>
                {hourlyVolatilityQuery.isLoading && <p>Loading hourly candles from OANDA…</p>}
                {hourlyVolatilityQuery.isError && <p role="alert">{hourlyVolatilityQuery.error instanceof Error ? hourlyVolatilityQuery.error.message : 'Hourly OANDA candles unavailable.'}</p>}
                {!hourlyVolatilityQuery.isLoading && !hourlyVolatilityQuery.isError && (Number.isFinite(hourlyVolatilityPercent)
                  ? <>
                    <div
                      className="volatility-range-visual hourly-range-visual"
                      role="meter"
                      aria-label={`${selectedPair} live price relative to its one-hour EMA(4) high and low`}
                      aria-valuemin={hourlyEmaLow}
                      aria-valuemax={hourlyEmaHigh}
                      aria-valuenow={Number.isFinite(latestPrice)
                        ? Math.min(hourlyEmaHigh, Math.max(hourlyEmaLow, latestPrice))
                        : undefined}
                      aria-valuetext={`${Number.isFinite(latestPrice) ? latestPrice.toFixed(precision) : 'Price unavailable'}; ${Number.isFinite(latestPrice) ? `${hourlyMarkerPosition.toFixed(1)}% of range` : 'Range position unavailable'}; ${hourlyPriceStatus}`}
                    >
                      <strong className="volatility-range-price" style={{ left: `${hourlyLabelPosition}%` }}>
                        {Number.isFinite(latestPrice) ? latestPrice.toFixed(precision) : 'Price unavailable'}
                      </strong>
                      <div className="volatility-range-track">
                        <span className="volatility-range-midpoint" />
                        {Number.isFinite(latestPrice) && <span className="volatility-range-marker" style={{ left: `${hourlyMarkerPosition}%` }} />}
                      </div>
                      <div className="volatility-range-labels risk-volatility-range-labels">
                        <span><strong>0%</strong><small>EMA(4) low · {hourlyEmaLow.toFixed(precision)}</small></span>
                        <span><strong>100%</strong><small>EMA(4) high · {hourlyEmaHigh.toFixed(precision)}</small></span>
                      </div>
                      <small className={`volatility-range-status ${hourlyPositionPercent < 0 || hourlyPositionPercent > 100 ? 'outside' : ''}`}>
                        {hourlyPriceStatus} · {Number.isFinite(latestPrice) ? `${hourlyMarkerPosition.toFixed(1)}% of range` : 'Range position unavailable'}
                      </small>
                    </div>
                    <div className="risk-summary">
                      <div><span>EMA band width</span><strong>{hourlyVolatilityPercent.toFixed(3)}%</strong></div>
                      <div><span>Hourly candles</span><strong>{hourlyCandles.length} / 30</strong></div>
                    </div>
                    <small className="hourly-range-note">EMA boundaries use H1 candle highs and lows; the marker uses the live OANDA midpoint.</small>
                  </>
                  : <p>Not enough valid hourly OANDA candles to calculate the EMA(4) range.</p>)}
              </div>

              <div className="panel risk-child-panel risk-child-panel--average">
                <div className="panel-header compact">
                  <div><p className="eyebrow">➕ POST-TRADE · AVERAGE ENTRY</p><h3>Place average-entry limit on OANDA</h3></div>
                  <span className="pill neutral">Separate order</span>
                </div>
                <p className="risk-helper">This creates a separate linked limit order; only populated stop-loss and take-profit values are attached to it.</p>
                {form && <>
                  <div className="settings-grid">
                    <label className="field-block">
                      <span>Average-entry target</span>
                      <div className="value-mode"><input value={form.averageEntry ?? ''} placeholder="Chart or value" onChange={(event) => update('averageEntry', event.target.value || null)} />{modeOptions(form.averageEntryMode, (value) => update('averageEntryMode', value))}</div>
                      {renderValues(averageValues)}
                      <small className="risk-hyperopt-reference">Average-entry targets are not tuned by Hyperopt for this pair.</small>
                    </label>
                    <label className="field-block">
                      <span>Average-entry order units</span>
                      <input type="number" min="1" step="1" value={averageUnits} onChange={(event) => selectedTrade && setAverageUnitsByTrade((current) => ({ ...current, [selectedTrade.id]: event.target.value }))} />
                      <small className="calculated-price">Suggested from the selected open trade; editable independently.</small>
                    </label>
                    <label className="field-block">
                      <span>Max averaging adds</span>
                      <input value={form.maxAdds} onChange={(event) => update('maxAdds', event.target.value)} />
                      <small className="risk-hyperopt-reference">Averaging-add limits are not tuned by Hyperopt.</small>
                    </label>
                  </div>
                  <div className="risk-action-row">
                    <button type="button" onClick={() => {
                      if (!selectedTrade || !averagePrice) {
                        setExecutionFeedback({ message: 'Select an open trade and enter a valid average-entry target.', error: true, kind: 'average' })
                        return
                      }
                      if (averageEntryInvalid || stopLossInvalid || takeProfitInvalid) {
                        setExecutionFeedback({ message: 'Enter valid average-entry, stop-loss, and take-profit values in the selected units.', error: true, kind: 'average' })
                        return
                      }
                      if (!/^[1-9]\d*$/.test(averageUnits)) {
                        setExecutionFeedback({ message: 'Average-entry order units must be a positive whole number.', error: true, kind: 'average' })
                        return
                      }
                      setExecutionFeedback(null)
                      averageMutation.mutate({
                        tradeId: selectedTrade.id,
                        payload: {
                          units: averageUnits,
                          price: averagePrice,
                          ...(stopPrice ? { stopLoss: stopPrice } : {}),
                          ...(takeProfitPrice ? { takeProfit: takeProfitPrice } : {}),
                        },
                      })
                    }} className="risk-action-button" disabled={!selectedTrade || !quote?.tradeable || averageMutation.isPending}>{averageMutation.isPending ? '⏳ Placing order…' : '➕ Place average-entry order'}</button>
                  </div>
                  {averageActionDisabledMessage && <p className="risk-action-prerequisite" role="status">{averageActionDisabledMessage}</p>}
                </>}
                {executionFeedback?.kind === 'average' && <p className="risk-save-feedback" role={executionFeedback.error ? 'alert' : 'status'}>{executionFeedback.message}</p>}
              </div>

              <div className="panel risk-child-panel risk-child-panel--protection">
          <div className="panel-header compact">
              <div><p className="eyebrow">🔐 POST-TRADE · LIVE PROTECTION</p><h3>Apply protections on OANDA</h3></div>
              <span className="pill neutral">{selectedTrade ? `${selectedTrade.side} · ${selectedTrade.id}` : 'No open trade'}</span>
          </div>
          <p className="risk-helper">Only protection fields with values are sent to the selected open trade. Blank fields are left unchanged.</p>
          {setupQuery.isError && <p className="risk-helper" role="alert">Could not load the configured strategy for Hyperopt comparison: {setupQuery.error instanceof Error ? setupQuery.error.message : 'setup unavailable'}</p>}
          {hyperoptReviewQuery.isError && <p className="risk-helper" role="alert">Could not load approved Hyperopt values: {hyperoptReviewQuery.error instanceof Error ? hyperoptReviewQuery.error.message : 'review unavailable'}</p>}
          {revision && !revisionMatches && <p className="risk-helper">The approved Hyperopt result does not match the currently configured strategy and timeframe for {selectedPair}.</p>}
          {revisionMatches && !approvedHyperopt && <p className="risk-helper">The approved strategy revision has no Hyperopt values available for {selectedPair}.</p>}
          {!revision && !hyperoptReviewQuery.isLoading && !hyperoptReviewQuery.isError && pairStrategy && pairTimeframe && <p className="risk-helper">No approved Hyperopt result is available for {selectedPair}.</p>}
          {approvedHyperopt && <details className="risk-hyperopt-summary">
            <summary>Approved strategy parameters used for this pair</summary>
            <p>{hyperoptParametersSummary(approvedHyperopt)}</p>
          </details>}
          {form && <>
            <div className="settings-grid">
              <label className="field-block">
                <span>Stop loss</span>
                <div className="value-mode"><input value={form.stopLoss ?? ''} placeholder="Chart or value" onChange={(event) => update('stopLoss', event.target.value || null)} />{modeOptions(form.stopLossMode, (value) => update('stopLossMode', value))}</div>
                {renderValues(stopValues)}
                {form.stopLossSource === 'approved-hyperopt' && (
                  <small className="risk-field-help">
                    Using the approved Hyperopt stop loss by default. Changing this value and saving creates a per-pair Risk controls override.
                  </small>
                )}
                {form.stopLossIssue && <small className="inline-error" role="alert">{form.stopLossIssue}</small>}
                <small className="risk-hyperopt-reference">{hyperoptStopLossSummary(approvedHyperopt)}</small>
              </label>
              <label className="field-block">
                <span>Take profit</span>
                <div className="value-mode"><input value={form.takeProfit ?? ''} placeholder="Chart or value" onChange={(event) => update('takeProfit', event.target.value || null)} />{modeOptions(form.takeProfitMode, (value) => update('takeProfitMode', value))}</div>
                {renderValues(takeProfitValues)}
                <small className="risk-hyperopt-reference">{hyperoptRoiSummary(approvedHyperopt)}</small>
                <small className="risk-field-help">{form.takeProfit?.trim()
                  ? 'With a fixed take profit, the OANDA target handles exits; strategy-exit signals and Hyperopt ROI are ignored. Opposite entry signals can still reverse a position.'
                  : 'Without a fixed take profit, automatic strategy-exit signals and Hyperopt ROI exits remain active.'}</small>
              </label>
              <label className="field-block">
                <span>Trailing stop loss (pips)</span>
                <input type="number" min="0.1" step="0.1" value={trailingStopPips} onChange={(event) => setTrailingStopPips(event.target.value)} />
                <small className="calculated-price">Price distance: {trailingDistance ?? '—'} {quote?.quoteCurrency ?? ''} · 1 pip = {quote?.pipSize ?? '—'}</small>
                <small className="risk-hyperopt-reference">Approved Hyperopt trailing stop: {approvedHyperopt?.trailingStopLoss === true ? 'enabled' : approvedHyperopt?.trailingStopLoss === false ? 'disabled' : 'not specified'}{approvedHyperopt?.stopLoss ? ` · distance: ${approvedHyperopt.stopLoss.value} ${approvedHyperopt.stopLoss.unit ?? approvedHyperopt.stopLoss.mode}` : ''}</small>
              </label>
            </div>
            <div className="risk-action-row">
              <button type="button" onClick={() => {
                if (!selectedTrade) return
                if (trailingStopPips.trim() && stopLossConfigured) {
                  setExecutionFeedback({ message: 'Choose either a fixed stop-loss price or trailing stop, not both.', error: true, kind: 'protection' })
                  return
                }
                if (trailingStopPips.trim() && !trailingDistance) {
                  setExecutionFeedback({ message: 'Enter a valid trailing-stop pip distance and wait for the live instrument pip size.', error: true, kind: 'protection' })
                  return
                }
                if (stopLossInvalid || takeProfitInvalid) {
                  setExecutionFeedback({ message: 'Enter valid stop-loss and take-profit values in the selected units.', error: true, kind: 'protection' })
                  return
                }
                if (!stopPrice && !takeProfitPrice && !trailingDistance) {
                  setExecutionFeedback({ message: 'Set a stop loss, take profit, or trailing stop before applying.', error: true, kind: 'protection' })
                  return
                }
                setExecutionFeedback(null)
                protectionMutation.mutate({
                  tradeId: selectedTrade.id,
                  payload: {
                    ...(!trailingDistance && stopPrice ? { stopLoss: stopPrice } : {}),
                    ...(takeProfitPrice ? { takeProfit: takeProfitPrice } : {}),
                    ...(trailingDistance ? { trailingStopLossDistance: trailingDistance } : {}),
                  },
                })
              }} className="risk-action-button" disabled={!selectedTrade || !quote?.tradeable || protectionMutation.isPending}>{protectionMutation.isPending ? '⏳ Updating OANDA…' : '🔐 Apply protections on OANDA'}</button>
            </div>
            {protectionActionDisabledMessage && <p className="risk-action-prerequisite" role="status">{protectionActionDisabledMessage}</p>}
          </>}
          {executionFeedback?.kind === 'protection' && <p className="risk-save-feedback" role={executionFeedback.error ? 'alert' : 'status'}>{executionFeedback.message}</p>}
            </div>
          </div>
        </div>
      </section>

      {configQuery.isError && <div className="panel page-panel"><p role="alert">Risk config could not be loaded from the backend.</p></div>}
      {isLoading && <div className="panel page-panel"><p>Loading risk data from backend…</p></div>}
      {isError && <div className="panel page-panel"><p role="alert">{error instanceof Error ? error.message : 'Live account risk summary unavailable. Check the server connection and try again.'}</p></div>}
    </>
  )
}
