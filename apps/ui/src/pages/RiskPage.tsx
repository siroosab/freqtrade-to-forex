import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { ForexChart } from '../components/ForexChart'
import { ChartDataControls } from '../components/ChartDataControls'
import { chartCandleCount, chartTimeframeFromStrategy } from '../components/chartOptions'
import {
  applyBrokerRiskProtection,
  createAverageEntryOrder,
  getGlobalSignalEmaBand,
  getAutomaticTrailingPreview,
  getBrokerPositions,
  getMarketQuote,
  getRiskStopPreview,
  getAggregateStopRiskSummary,
  getOrdersChart,
  getSupertrendAnalysis,
  getRiskConfig,
  getRiskSummary,
  getPortfolioRiskConfig,
  getPortfolioRiskSummary,
  savePortfolioRiskConfig,
  getSetupStatus,
  type PortfolioRiskConfig,
  type AggregateStopRiskSummary,
  applyGlobalSignalToAllPairs,
  saveRiskConfig,
  getStrategyReview,
  type LiveQuote,
  type RiskStopPreview,
  type RiskConfig,
  type StrategyReview,
} from '../api/mockApi'
import { useUiStore } from '../store/useUiStore'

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
const GLOBAL_SIGNAL_TIMEFRAMES = ['M5', 'M15', 'M30', 'H1', 'H4', 'H12', 'D', 'W', 'M'] as const
const GLOBAL_SIGNAL_TIMEFRAME_LABELS: Record<RiskConfig['supertrendTimeframe'], string> = {
  M5: '5 minutes',
  M15: '15 minutes',
  M30: '30 minutes',
  H1: '1 hour',
  H4: '4 hours',
  H12: '12 hours',
  D: '1 day',
  W: '1 week',
  M: '1 month',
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

function normalizePair(pair: string): string {
  return pair.replace(/_/g, '/').toUpperCase()
}

function normalizeTimeframe(timeframe: string): string {
  const normalized = timeframe.trim().toUpperCase()
  const unitFirst = normalized.match(/^([MHDW])(\d+)$/)
  return unitFirst ? `${unitFirst[2]}${unitFirst[1]}` : normalized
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
  const aggregateRiskQuery = useQuery({
    queryKey: ['aggregate-stop-risk'],
    queryFn: getAggregateStopRiskSummary,
    refetchInterval: 30000,
    retry: false,
  })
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
  const aggregateRiskSettingsValid = Boolean(portfolioConfig
    && Number.isFinite(Number(portfolioConfig.maxAggregateStopRiskPercent))
    && Number(portfolioConfig.maxAggregateStopRiskPercent) >= 0.1
    && Number(portfolioConfig.maxAggregateStopRiskPercent) <= 100)
  const inverseEntrySettingsValid = Boolean(portfolioConfig
    && Number.isInteger(portfolioConfig.inverseTrailingEntryWaitMinutes)
    && portfolioConfig.inverseTrailingEntryWaitMinutes >= 1
    && portfolioConfig.inverseTrailingEntryWaitMinutes <= 60)
  const globalStopSettingsValid = Boolean(portfolioConfig && (
    portfolioConfig.globalStopLossMode === 'fixed_percent'
      ? Number.isFinite(Number(portfolioConfig.globalStopLossPercent))
        && Number(portfolioConfig.globalStopLossPercent) >= 0.01
        && Number(portfolioConfig.globalStopLossPercent) <= 30
      : Number.isFinite(Number(portfolioConfig.globalStopLossScale))
        && Number(portfolioConfig.globalStopLossScale) >= 0.25
        && Number(portfolioConfig.globalStopLossScale) <= 3
        && Number.isInteger(Number(portfolioConfig.globalStopLossScale) * 20)
  ))
  const portfolioSettingsValid = trailingSettingsValid
    && aggregateRiskSettingsValid
    && inverseEntrySettingsValid
    && globalStopSettingsValid
  const portfolioMutation = useMutation({
    mutationFn: savePortfolioRiskConfig,
    onSuccess: async (saved) => {
      setPortfolioDraft(saved)
      queryClient.setQueryData(['portfolio-risk-config'], saved)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['portfolio-risk-summary'] }),
        queryClient.invalidateQueries({ queryKey: ['risk-stop-preview'] }),
      ])
      await queryClient.invalidateQueries({ queryKey: ['aggregate-stop-risk'] })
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
  const [riskPreviewSide, setRiskPreviewSide] = useState<'BUY' | 'SELL'>('BUY')
  const [trailingPreviewSide, setTrailingPreviewSide] = useState<'BUY' | 'SELL'>('BUY')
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
  const configQuery = useQuery({ queryKey: ['risk-config', selectedPair], queryFn: () => getRiskConfig(selectedPair), enabled: Boolean(selectedPair) })
  const [formDrafts, setFormDrafts] = useState<Record<string, RiskConfig>>({})
  const pairConfig = configQuery.data?.pair.replace('_', '/').toUpperCase() === selectedPair.toUpperCase()
    ? configQuery.data
    : null
  const form = formDrafts[selectedPair] ?? pairConfig
  const update = <Key extends keyof RiskConfig,>(key: Key, value: RiskConfig[Key]) => setFormDrafts((current) => {
    const config = current[selectedPair] ?? form ?? configQuery.data
    return config ? { ...current, [selectedPair]: { ...config, [key]: value } } : current
  })
  const [timeframeOverride, setTimeframeOverride] = useState<string | null>(null)
  const timeframe = timeframeOverride
    ?? (form?.globalSignalEnabled
      ? form.globalSignalPrimaryTimeframe
      : chartTimeframeFromStrategy(pairTimeframe, 'M15'))
  const [countMultiplier, setCountMultiplier] = useState(1)
  const chartQuery = useQuery({
    queryKey: ['risk-chart', selectedPair, timeframe, countMultiplier],
    queryFn: () => getOrdersChart(selectedPair, timeframe, chartCandleCount(countMultiplier)),
    refetchInterval: 30000,
    enabled: !setupQuery.isLoading && Boolean(selectedPair),
  })
  const quoteQuery = useQuery({
    queryKey: ['risk-live-quote', selectedPair],
    queryFn: () => getMarketQuote(selectedPair),
    refetchInterval: 3000,
    retry: false,
    enabled: Boolean(selectedPair && form?.globalSignalEnabled),
  })
  const riskStopPreviewQuery = useQuery({
    queryKey: ['risk-stop-preview', selectedPair, riskPreviewSide],
    queryFn: () => getRiskStopPreview(selectedPair, riskPreviewSide),
    staleTime: 30000,
    refetchInterval: 60000,
    retry: false,
  })
  const globalSignalEmaBandQuery = useQuery({
    queryKey: ['global-signal-ema-band', selectedPair, timeframe, countMultiplier],
    queryFn: () => getGlobalSignalEmaBand(
      selectedPair,
      timeframe,
      chartCandleCount(countMultiplier),
    ),
    staleTime: 30000,
    refetchInterval: 60000,
    retry: false,
    enabled: Boolean(selectedPair),
  })
  const automaticTrailingPreviewQuery = useQuery({
    queryKey: ['automatic-trailing-preview', selectedPair, trailingPreviewSide],
    queryFn: () => getAutomaticTrailingPreview(selectedPair, trailingPreviewSide),
    staleTime: 30000,
    refetchInterval: 60000,
    retry: false,
    enabled: Boolean(selectedPair && portfolioConfig?.trailingParameterMode === 'automatic'),
  })
  const positionsQuery = useQuery({
    queryKey: ['broker-positions'],
    queryFn: getBrokerPositions,
    refetchInterval: 3000,
    retry: false,
  })
  const [portfolioControlsExpanded, setPortfolioControlsExpanded] = useState(false)
  const saveMutation = useMutation({
    mutationFn: saveRiskConfig,
    onSuccess: async (savedConfig) => {
      setFormDrafts((current) => ({ ...current, [savedConfig.pair]: savedConfig }))
      queryClient.setQueryData(['risk-config', savedConfig.pair], savedConfig)
      await queryClient.invalidateQueries({
        queryKey: ['risk-config', savedConfig.pair],
      })
      await queryClient.invalidateQueries({
        queryKey: ['risk-supertrend', savedConfig.pair],
      })
      await queryClient.invalidateQueries({
        queryKey: ['risk-chart', savedConfig.pair],
      })
    },
  })
  const [applyAllFeedback, setApplyAllFeedback] = useState<{
    message: string
    error: boolean
  } | null>(null)
  const applyGlobalSignalMutation = useMutation({
    mutationFn: applyGlobalSignalToAllPairs,
    onSuccess: async (result) => {
      setFormDrafts((current) => Object.fromEntries(
        Object.entries(current).map(([draftPair, draft]) => [
          draftPair,
          { ...draft, ...result.settings },
        ]),
      ))
      setApplyAllFeedback({
        message: `✅ Applied these Global Signal settings to ${result.pairCount} configured ${result.pairCount === 1 ? 'pair' : 'pairs'}.`,
        error: false,
      })
      await queryClient.invalidateQueries({ queryKey: ['risk-config'] })
    },
    onError: (error) => setApplyAllFeedback({
      message: error instanceof Error
        ? error.message
        : 'Global Signal settings could not be applied to all pairs.',
      error: true,
    }),
  })
  const protectionMutation = useMutation({
    mutationFn: ({ tradeId, payload }: {
      tradeId: string
      payload: Partial<{ stopLoss: string; takeProfit: string }>
    }) => applyBrokerRiskProtection(tradeId, payload),
    onSuccess: async () => {
      setExecutionFeedback({ message: 'Bot stop trigger and broker target settings updated.', error: false, kind: 'protection' })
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
  const [saveFeedback, setSaveFeedback] = useState<string | null>(null)
  const [executionFeedback, setExecutionFeedback] = useState<{
    message: string
    error: boolean
    kind: 'protection' | 'average'
  } | null>(null)

  const supertrendTimeframe = form?.supertrendTimeframe ?? 'H1'
  const analysisPrimaryTimeframe = timeframe
  const analysisSupertrendTimeframe = supertrendTimeframe
  const supertrendQuery = useQuery({
    queryKey: [
      'risk-supertrend',
      selectedPair,
      analysisPrimaryTimeframe,
      countMultiplier,
      analysisSupertrendTimeframe,
    ],
    queryFn: () => getSupertrendAnalysis(
      selectedPair,
      analysisPrimaryTimeframe,
      chartCandleCount(countMultiplier),
      analysisSupertrendTimeframe,
    ),
    enabled: Boolean(selectedPair && form),
    refetchInterval: 60000,
    staleTime: 15000,
    retry: false,
  })
  const supertrendAnalysisMatchesDraft = supertrendQuery.data !== undefined
    && normalizeTimeframe(supertrendQuery.data.timeframe) === normalizeTimeframe(analysisPrimaryTimeframe)
    && supertrendQuery.data.supertrendTimeframe === analysisSupertrendTimeframe
  const supertrendSettingsUnsaved = Boolean(pairConfig && form
    && pairConfig.supertrendTimeframe !== form.supertrendTimeframe)
  const globalSignalSettingsUnsaved = Boolean(pairConfig && form && (
    pairConfig.globalSignalEnabled !== form.globalSignalEnabled
    || pairConfig.globalSignalEma7FilterEnabled
      !== form.globalSignalEma7FilterEnabled
    || pairConfig.globalSignalEntryMomentumFilterEnabled
      !== form.globalSignalEntryMomentumFilterEnabled
    || pairConfig.globalSignalLossTrailingEnabled
      !== form.globalSignalLossTrailingEnabled
    || pairConfig.globalSignalPrimaryTimeframe !== form.globalSignalPrimaryTimeframe
    || pairConfig.globalSignalExtremaOrder !== form.globalSignalExtremaOrder
    || pairConfig.globalSignalExitMode !== form.globalSignalExitMode
  ))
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
  const riskStopPreview: RiskStopPreview | undefined = riskStopPreviewQuery.data
  const aggregateRisk: AggregateStopRiskSummary | undefined = aggregateRiskQuery.data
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
  const latestPrice = quote ? (Number(quote.bid) + Number(quote.ask)) / 2 : Number.NaN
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
        ? 'Bot stop trigger must be below the BUY entry price.'
        : side === 'SELL' && price <= entry
          ? 'Bot stop trigger must be above the SELL entry price.'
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
    setSaveFeedback(`✅ ${valueKind === 'stopLoss' ? 'Bot stop trigger' : valueKind === 'takeProfit' ? 'Take profit' : 'Average entry'} set exactly to ${price.toFixed(precision)}`)
  }

  const priceGuides = chartQuery.data ? [
    { id: 'stopLoss', label: 'BOT TRIGGER', value: stopPrice ? Number(stopPrice) : entryReference > 0 ? entryReference * 0.995 : latestPrice, color: '#fb7185' },
    { id: 'takeProfit', label: '🎯 TARGET', value: takeProfitPrice ? Number(takeProfitPrice) : entryReference > 0 ? entryReference * 1.01 : latestPrice, color: '#34d399' },
    { id: 'averageEntry', label: '⚖️ AVERAGE', value: averagePrice ? Number(averagePrice) : latestPrice, color: '#60a5fa' },
  ].filter((guide) => Number.isFinite(guide.value) && guide.value > 0) : []
  const dailyEmaClose = globalSignalEmaBandQuery.data?.points.map((point) => {
    const emaClose = point.emaClose === null ? Number.NaN : Number(point.emaClose)
    return {
      time: point.time,
      emaClose: Number.isFinite(emaClose) ? emaClose : null,
    }
  }) ?? []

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

  const saveRiskPolicy = () => {
    if (!form) return
    setSaveFeedback(null)
    saveMutation.mutate(form, {
      onSuccess: () => setSaveFeedback('Risk policy saved and connected to automatic execution.'),
      onError: (error) => setSaveFeedback(
        error instanceof Error ? error.message : 'Risk policy was rejected by the backend.',
      ),
    })
  }

  const applyGlobalSignalPolicyToAllPairs = () => {
    if (!form) return
    setApplyAllFeedback(null)
    applyGlobalSignalMutation.mutate({
      pair: selectedPair,
      globalSignalEnabled: form.globalSignalEnabled,
      globalSignalEma7FilterEnabled: form.globalSignalEma7FilterEnabled,
      globalSignalEntryMomentumFilterEnabled:
        form.globalSignalEntryMomentumFilterEnabled,
      globalSignalLossTrailingEnabled: form.globalSignalLossTrailingEnabled,
      globalSignalPrimaryTimeframe: form.globalSignalPrimaryTimeframe,
      globalSignalExtremaOrder: form.globalSignalExtremaOrder,
      globalSignalExitMode: form.globalSignalExitMode,
    })
  }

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
          <div
            className={`aggregate-risk-light aggregate-risk-light--${aggregateRisk?.level ?? 'red'}`}
            role={aggregateRiskQuery.isError ? 'alert' : 'status'}
            aria-live="polite"
            aria-label="Aggregate stop risk status"
          >
            <span className="aggregate-risk-light__indicator" aria-hidden="true" />
            <div className="aggregate-risk-light__content">
              <strong>
                {aggregateRiskQuery.isError
                  ? 'Risk status unavailable'
                  : aggregateRiskQuery.isLoading
                    ? 'Checking aggregate stop risk'
                    : `${aggregateRisk?.level.toUpperCase()} risk`}
              </strong>
              <span>
                {aggregateRiskQuery.isError
                  ? aggregateRiskQuery.error instanceof Error
                    ? aggregateRiskQuery.error.message
                    : 'Current stop risk could not be verified.'
                  : aggregateRisk?.riskAmount === null
                    ? aggregateRisk.reason ?? 'One or more positions have no valid protective stop.'
                    : aggregateRisk
                      ? `${Number(aggregateRisk.riskAmount).toFixed(2)} ${aggregateRisk.accountCurrency} of ${Number(aggregateRisk.limitAmount).toFixed(2)} ${aggregateRisk.accountCurrency} · ${Number(aggregateRisk.utilizationPercent ?? 0).toFixed(0)}% of limit`
                      : 'Waiting for broker risk data.'}
              </span>
              {aggregateRisk && <small>
                {aggregateRisk.filterEnabled
                  ? aggregateRisk.blocked
                    ? 'New entries are blocked until projected stop risk is within the limit.'
                    : 'Entries above the account-wide limit are blocked; yellow ≤70%, orange >70–100%, red >100%.'
                  : 'Monitoring only; the high-risk entry filter is disabled.'}
                {aggregateRisk.unprotectedPositions > 0
                  ? ` ${aggregateRisk.unprotectedPositions} position(s) or pending order(s) have unbounded risk.`
                  : ''}
              </small>}
            </div>
            <span className="aggregate-risk-light__level">
              {aggregateRiskQuery.isError ? 'RED · UNVERIFIED' : aggregateRisk?.level.toUpperCase() ?? 'CHECKING'}
            </span>
          </div>
          {portfolioConfig && <>
            <div className="portfolio-risk-settings-strip" aria-label="Current account-wide settings">
              <div><span>Account exposure</span><strong>{portfolioConfig.maxAccountExposurePercent}%</strong></div>
              <div><span>Global stop</span><strong>{portfolioConfig.globalStopLossMode === 'fixed_percent'
                ? `Fixed · ${portfolioConfig.globalStopLossPercent}%`
                : `Automatic · ${portfolioConfig.globalStopLossScale}× EMA range`}</strong></div>
              <div><span>Aggregate stop-risk cap</span><strong>
                {portfolioConfig.highRiskFilterEnabled
                  ? `${portfolioConfig.maxAggregateStopRiskPercent}% NAV`
                  : 'Monitor only'}
              </strong></div>
              <div>
                <span>Entry reference</span>
                <strong>{portfolioConfig.entryPriceSource === 'order_book_level'
                  ? `Book row · ${portfolioConfig.orderBookLevel}`
                  : ENTRY_PRICE_SOURCES.find((source) => source.value === portfolioConfig.entryPriceSource)?.label ?? 'Not set'}</strong>
              </div>
              <div>
                <span>Inverse entry · all pairs</span>
                <strong>{portfolioConfig.inverseTrailingEntryEnabled
                  ? `Enabled · ${portfolioConfig.inverseTrailingEntryWaitMinutes} min`
                  : 'Disabled'}</strong>
              </div>
              <div><span>Trailing policy · all pairs</span><strong>{portfolioConfig.trailingParameterMode === 'automatic'
                ? 'Automatic volatility + SMA channel'
                : `Manual · ${portfolioConfig.trailingTimeCycleMinutes} min / ${portfolioConfig.trailingActivationOffsetPips} / ${portfolioConfig.trailingGapPips} pips`}</strong></div>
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
                  <p>Choose the bot trigger distance for every pair. Broker trailing starts only after that trigger is reached.</p>
                </div>
              </div>
              <label className="portfolio-risk-global-stop-mode" htmlFor="account-global-stop-mode">
                <span>Stop policy · all pairs</span>
                <select
                  id="account-global-stop-mode"
                  aria-describedby="account-global-stop-mode-help"
                  value={portfolioConfig.globalStopLossMode}
                  onChange={(event) => {
                    const mode = event.target.value as PortfolioRiskConfig['globalStopLossMode']
                    setPortfolioDraft({
                      ...portfolioConfig,
                      globalStopLossMode: mode,
                      globalStopLossEnabled: true,
                    })
                  }}
                >
                  <option value="fixed_percent">Fixed percentage</option>
                  <option value="automatic_ema">Automatic · daily EMA(5) range</option>
                </select>
                <small id="account-global-stop-mode-help">
                  Both policies measure loss as a percentage of entry price. The EMA(5) high/low range for the selected pair is always shown below.
                </small>
              </label>
              {portfolioConfig.globalStopLossMode === 'fixed_percent' && <label className="portfolio-risk-global-stop-distance" htmlFor="account-global-stop-percent">
                <span>Fixed loss distance</span>
                <span className="portfolio-risk-global-stop-input">
                  <input
                    id="account-global-stop-percent"
                    aria-label="Global stop loss percentage"
                    type="number"
                    min="0.01"
                    max="30"
                    step="0.01"
                    value={portfolioConfig.globalStopLossPercent}
                    onChange={(event) => setPortfolioDraft({
                      ...portfolioConfig,
                      globalStopLossPercent: event.target.value,
                    })}
                  />
                  <span>%</span>
                </span>
              </label>}
              {portfolioConfig.globalStopLossMode === 'automatic_ema' && <label className="portfolio-risk-global-stop-distance" htmlFor="account-global-stop-scale">
                <span>EMA range multiplier · {portfolioConfig.globalStopLossScale}×</span>
                <input
                  id="account-global-stop-scale"
                  aria-label="Daily EMA stop percentage multiplier"
                  type="range"
                  min="0.25"
                  max="3"
                  step="0.05"
                  value={portfolioConfig.globalStopLossScale}
                  onChange={(event) => setPortfolioDraft({
                    ...portfolioConfig,
                    globalStopLossScale: event.target.value,
                  })}
                />
              </label>}
              <p className="portfolio-risk-global-stop-note">
                {portfolioConfig.globalStopLossMode === 'automatic_ema'
                  ? `For each new trade, the selected pair's completed D1 EMA(5) high/low range is multiplied by ${portfolioConfig.globalStopLossScale}× to set the virtual loss trigger. The broker emergency stop is 3× farther away; EMA Close can activate or pause loss-side broker trailing before that trigger.`
                  : 'A fixed percentage of entry price sets the virtual loss trigger for every pair. The broker emergency stop is 3× farther away; EMA Close can activate or pause loss-side broker trailing before that trigger.'}
              </p>
              <section
                className="risk-stop-preview"
                aria-labelledby="risk-stop-preview-heading"
                aria-busy={riskStopPreviewQuery.isFetching}
              >
                <div className="risk-stop-preview-header">
                  <div>
                    <h4 id="risk-stop-preview-heading">EMA range, stop trigger &amp; size preview</h4>
                    <p>EMA range is always calculated for the selected pair. The stop preview reflects the saved policy and does not place an order.</p>
                  </div>
                  <label>
                    <span>Trade direction</span>
                    <select
                      aria-label="Risk preview trade direction"
                      value={riskPreviewSide}
                      onChange={(event) => setRiskPreviewSide(event.target.value as 'BUY' | 'SELL')}
                    >
                      <option value="BUY">Buy / long</option>
                      <option value="SELL">Sell / short</option>
                    </select>
                  </label>
                  <button
                    type="button"
                    className="secondary-action"
                    disabled={riskStopPreviewQuery.isFetching}
                    onClick={() => void riskStopPreviewQuery.refetch()}
                  >
                    {riskStopPreviewQuery.isFetching ? 'Updating…' : 'Refresh'}
                  </button>
                </div>
                {riskStopPreviewQuery.isLoading && <p className="risk-helper" role="status">Loading completed daily candles and account risk data…</p>}
                {riskStopPreviewQuery.isError && <p className="risk-preview-warning" role="alert">
                  {riskStopPreviewQuery.error instanceof Error
                    ? riskStopPreviewQuery.error.message
                    : 'Risk preview data is unavailable.'}
                </p>}
                {riskStopPreview && !riskStopPreviewQuery.isError && <div className="risk-stop-preview-content">
                  <dl className="risk-stop-preview-values">
                    <div><dt>Market entry estimate</dt><dd>{Number(riskStopPreview.entryPrice).toFixed(precision)}</dd></div>
                    <div><dt>EMA(5) high · D1</dt><dd>{Number(riskStopPreview.emaHigh5Daily).toFixed(precision)}</dd></div>
                    <div><dt>EMA(5) low · D1</dt><dd>{Number(riskStopPreview.emaLow5Daily).toFixed(precision)}</dd></div>
                    <div><dt>EMA band range</dt><dd>{Number(riskStopPreview.emaRangePercent).toFixed(3)}%</dd></div>
                    <div><dt>Applied stop percentage</dt><dd>{Number(riskStopPreview.stopPercent).toFixed(3)}%</dd></div>
                    <div><dt>Virtual loss trigger</dt><dd>{Number(riskStopPreview.stopPrice).toFixed(precision)}</dd></div>
                    <div><dt>Emergency broker stop · 3×</dt><dd>{Number(riskStopPreview.emergencyStopPrice).toFixed(precision)}</dd></div>
                    <div><dt>Stop distance</dt><dd>{Number(riskStopPreview.stopDistancePips).toFixed(1)} pips</dd></div>
                    <div><dt>Emergency distance</dt><dd>{Number(riskStopPreview.emergencyStopDistancePips).toFixed(1)} pips</dd></div>
                    <div><dt>Suggested units</dt><dd>{Number(riskStopPreview.units).toLocaleString()}</dd></div>
                    <div><dt>Risk budget</dt><dd>{Number(riskStopPreview.riskBudget).toLocaleString(undefined, { maximumFractionDigits: 2 })} {riskStopPreview.accountCurrency}</dd></div>
                    <div><dt>Estimated stop risk</dt><dd>{Number(riskStopPreview.estimatedRisk).toLocaleString(undefined, { maximumFractionDigits: 2 })} {riskStopPreview.accountCurrency}</dd></div>
                    <div>
                      <dt>Quote loss conversion</dt>
                      <dd>1 {quote?.quoteCurrency ?? 'quote'} = {riskStopPreview.quoteToAccountLossRate} {riskStopPreview.accountCurrency}</dd>
                    </div>
                  </dl>
                  {riskStopPreview.sizingStatus === 'below_minimum_trade_size' && <p className="risk-preview-warning" role="status">
                    The risk budget supports less than OANDA&apos;s minimum trade size; no valid unit suggestion is available.
                  </p>}
                  <p className="risk-stop-preview-method">
                    Based on {riskStopPreview.completedDailyCandles} completed D1 candles,
                    EMA(5) high/low range is (EMA high − EMA low) ÷ EMA low × 100.
                    The broker emergency stop is 3× the virtual trigger distance. Size uses the
                    configured {(Number(riskStopPreview.riskFraction) * 100).toFixed(2)}% risk
                    budget against the emergency stop and OANDA&apos;s account-loss conversion; the live order may be capped
                    further by exposure, margin, liquidity, or open-position limits.
                  </p>
                </div>}
              </section>
            </section>
            <section className="portfolio-risk-filter-control" aria-labelledby="aggregate-risk-filter-heading">
              <div className="portfolio-risk-global-stop-intro">
                <span className="portfolio-risk-global-stop-mark" aria-hidden="true">◉</span>
                <div>
                  <h4 id="aggregate-risk-filter-heading">High-risk entry filter</h4>
                  <p>Sum remaining stop risk across open trades, pending entries, and the proposed order.</p>
                </div>
              </div>
              <label className="portfolio-risk-global-stop-toggle">
                <input
                  type="checkbox"
                  checked={portfolioConfig.highRiskFilterEnabled}
                  onChange={(event) => setPortfolioDraft({
                    ...portfolioConfig,
                    highRiskFilterEnabled: event.target.checked,
                  })}
                />
                <span className="portfolio-risk-global-stop-switch" aria-hidden="true" />
                <span className="portfolio-risk-global-stop-toggle-copy">
                  <strong>{portfolioConfig.highRiskFilterEnabled ? 'Blocking enabled' : 'Monitoring only'}</strong>
                  <small>Applies to manual and automatic entries; unknown stop risk blocks when enabled.</small>
                </span>
              </label>
              <label className="portfolio-risk-filter-limit" htmlFor="aggregate-stop-risk-limit">
                <span>Maximum aggregate risk · % NAV</span>
                <span className="portfolio-risk-global-stop-input">
                  <input
                    id="aggregate-stop-risk-limit"
                    aria-describedby="aggregate-stop-risk-help"
                    type="number"
                    min="0.1"
                    max="100"
                    step="0.1"
                    value={portfolioConfig.maxAggregateStopRiskPercent}
                    disabled={!portfolioConfig.highRiskFilterEnabled}
                    onChange={(event) => setPortfolioDraft({
                      ...portfolioConfig,
                      maxAggregateStopRiskPercent: event.target.value,
                    })}
                  />
                  <span>% NAV</span>
                </span>
              </label>
              <p className="portfolio-risk-filter-note" id="aggregate-stop-risk-help">
                Yellow ≤70%, orange &gt;70–100%, red &gt;100%. A red projected level blocks a new entry. Risk is measured from current executable quotes to broker stops; missing stops or conversion data fail closed.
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
            <section
              className="portfolio-risk-global-stop-control"
              aria-labelledby="account-inverse-entry-heading"
            >
              <div className="portfolio-risk-global-stop-intro">
                <span className="portfolio-risk-global-stop-mark" aria-hidden="true">⌁</span>
                <div>
                  <h4 id="account-inverse-entry-heading">Inverse trailing entry · all pairs</h4>
                  <p>One account-wide confirmation window for Global Signal entries.</p>
                </div>
              </div>
              <label className="portfolio-risk-global-stop-toggle">
                <input
                  type="checkbox"
                  checked={portfolioConfig.inverseTrailingEntryEnabled}
                  disabled={portfolioMutation.isPending}
                  onChange={(event) => setPortfolioDraft({
                    ...portfolioConfig,
                    inverseTrailingEntryEnabled: event.target.checked,
                  })}
                  aria-describedby="account-inverse-entry-help"
                />
                <span className="portfolio-risk-global-stop-switch" aria-hidden="true" />
                <span className="portfolio-risk-global-stop-toggle-copy">
                  <strong>{portfolioConfig.inverseTrailingEntryEnabled ? 'Enabled' : 'Disabled'}</strong>
                  <small id="account-inverse-entry-help">
                    Confirm entries only with completed 1-minute Supertrend candles (ATR 10, ×3.2; standard is ×3). Confirmed entries use the account-wide entry price reference above.
                  </small>
                </span>
              </label>
              <label className="portfolio-risk-global-stop-distance" htmlFor="account-inverse-entry-wait">
                <span>Maximum wait</span>
                <span className="portfolio-risk-global-stop-input">
                  <input
                    id="account-inverse-entry-wait"
                    type="number"
                    min="1"
                    max="60"
                    step="1"
                    value={portfolioConfig.inverseTrailingEntryWaitMinutes}
                    disabled={!portfolioConfig.inverseTrailingEntryEnabled || portfolioMutation.isPending}
                    onChange={(event) => setPortfolioDraft({
                      ...portfolioConfig,
                      inverseTrailingEntryWaitMinutes: Number(event.target.value),
                    })}
                  />
                  <span>minutes</span>
                </span>
              </label>
              <p className="portfolio-risk-global-stop-note">
                If 1-minute Supertrend does not confirm within this window, the entry expires without an order. This applies to every configured pair; save portfolio settings to activate changes.
              </p>
            </section>
            <section className="portfolio-risk-trailing-control" aria-labelledby="account-trailing-profile-heading">
              <div className="portfolio-risk-trailing-heading">
                <div>
                  <h4 id="account-trailing-profile-heading">Trailing profile · all pairs</h4>
                  <p>Choose one account-wide mode for the cycle, activation offset and initial gap.</p>
                </div>
                <label htmlFor="account-trailing-parameter-mode">
                  <span>Trailing parameter mode</span>
                  <select
                    id="account-trailing-parameter-mode"
                    value={portfolioConfig.trailingParameterMode}
                    onChange={(event) => setPortfolioDraft({
                      ...portfolioConfig,
                      trailingParameterMode: event.target.value as PortfolioRiskConfig['trailingParameterMode'],
                    })}
                    aria-describedby="account-trailing-parameter-mode-help"
                  >
                    <option value="manual">Manual · account-wide values</option>
                    <option value="automatic">Automatic volatility + SMA channel profile · all pairs</option>
                  </select>
                </label>
              </div>
              <small id="account-trailing-parameter-mode-help">
                Changes take effect for the whole account after saving Portfolio settings. Trades already open when Automatic is enabled keep their current behavior.
              </small>
              {portfolioConfig.trailingParameterMode === 'manual' ? <>
                <div className="portfolio-risk-trailing-manual-fields">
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
                      The activation offset and initial gap decrease continuously toward zero over this cycle. Use 15-minute steps (15–4320 minutes).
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
                      Initial favorable move required before profit trailing activates.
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
                      The active broker gap also responds to profit and M5 ATR and respects OANDA's minimum distance.
                    </small>
                  </div>
                </div>
              </> : <>
                <strong className="portfolio-risk-trailing-scope">Automatic profile is shared by every configured pair. Preview reference: {selectedPair}.</strong>
                <label className="portfolio-risk-trailing-preview-side" htmlFor="account-trailing-preview-side">
                  <span>Preview direction</span>
                  <select
                    id="account-trailing-preview-side"
                    value={trailingPreviewSide}
                    onChange={(event) => setTrailingPreviewSide(event.target.value as 'BUY' | 'SELL')}
                  >
                    <option value="BUY">Buy / long</option>
                    <option value="SELL">Sell / short</option>
                  </select>
                </label>
                {automaticTrailingPreviewQuery.isLoading && <p className="risk-helper" role="status">Loading completed M5, H1, D1 and H4 candles for {selectedPair}…</p>}
                {automaticTrailingPreviewQuery.isError && <p className="risk-preview-warning" role="alert">
                  {automaticTrailingPreviewQuery.error instanceof Error
                    ? automaticTrailingPreviewQuery.error.message
                    : 'Automatic trailing preview is unavailable.'}
                  {' '}
                  <button
                    type="button"
                    className="risk-action-button"
                    onClick={() => void automaticTrailingPreviewQuery.refetch()}
                    disabled={automaticTrailingPreviewQuery.isFetching}
                  >
                    {automaticTrailingPreviewQuery.isFetching ? 'Retrying…' : 'Retry preview'}
                  </button>
                </p>}
                {automaticTrailingPreviewQuery.data && <dl className="risk-trailing-profile-values">
                  <div><dt>Trailing activation offset</dt><dd>{Number(automaticTrailingPreviewQuery.data.activationOffsetPips).toFixed(1)} pips</dd></div>
                  <div><dt>Initial trailing gap (base)</dt><dd>{Number(automaticTrailingPreviewQuery.data.initialGapPips).toFixed(1)} pips</dd></div>
                  <div><dt>Trailing distance time cycle</dt><dd>{automaticTrailingPreviewQuery.data.cycleMinutes} min</dd></div>
                  <div><dt>H4 SMA channel position</dt><dd>{Number(automaticTrailingPreviewQuery.data.channelPositionPercent).toFixed(1)}% from SMA Low</dd></div>
                  <div><dt>Direction-adjusted scale</dt><dd>{Number(automaticTrailingPreviewQuery.data.directionalMultiplier).toFixed(2)}×</dd></div>
                </dl>}
                {automaticTrailingPreviewQuery.data && <p className="risk-field-help">
                  ATR(14) quote-price inputs: M5 {Number(automaticTrailingPreviewQuery.data.atrM5).toPrecision(5)},
                  H1 {Number(automaticTrailingPreviewQuery.data.atrH1).toPrecision(5)},
                  D1 {Number(automaticTrailingPreviewQuery.data.atrD1).toPrecision(5)} · pip size {automaticTrailingPreviewQuery.data.pipSize}.
                  H4 SMA(6) High {Number(automaticTrailingPreviewQuery.data.smaHighH4).toPrecision(6)} /
                  Low {Number(automaticTrailingPreviewQuery.data.smaLowH4).toPrecision(6)} ·
                  reference {automaticTrailingPreviewQuery.data.referencePrice} ({automaticTrailingPreviewQuery.data.side === 'BUY' ? 'long' : 'short'}).
                </p>}
                <p className="risk-field-help">
                  Heuristic, not backtested or a profitability guarantee: activation = 1× H1 ATR(14);
                  base gap = 2× M5 ATR(14), bounded by OANDA's minimum and maximum trailing distances.
                  Both are scaled linearly from 0.5× to 1.5× by the current price's position between
                  the last 6 completed H4 SMA(6) High/Low values. Near SMA High this tightens long
                  trades and widens short trades; near SMA Low it does the reverse. Cycle = D1 ATR(14)
                  ÷ H1 ATR(14) × 60, rounded to 15-minute steps and bounded to 15–4320 minutes.
                  Existing adaptive ATR and profit-lock rules still determine the submitted stop distance.
                  New trades opened during Automatic mode snapshot their side-specific profile once, when completed candles are available; existing trades are unchanged.
                </p>
              </>}
            </section>
            <div className="portfolio-risk-actions">
              <button className="secondary-action" type="button" disabled={portfolioMutation.isPending || correlatedProtectionMutation.isPending || !portfolioSettingsValid} onClick={() => portfolioMutation.mutate(portfolioConfig)}>{portfolioMutation.isPending ? 'Saving…' : '💾 Save portfolio settings'}</button>
              <button className={portfolioConfig.stopped ? 'primary-action' : 'risk-emergency-button'} type="button" disabled={portfolioMutation.isPending || correlatedProtectionMutation.isPending || !portfolioSettingsValid} onClick={() => portfolioMutation.mutate({ ...portfolioConfig, stopped: !portfolioConfig.stopped, stopReason: !portfolioConfig.stopped ? 'Manually stopped from the portfolio risk panel' : null })}>{portfolioConfig.stopped ? '▶ Resume trading' : '⛔ Stop new trades'}</button>
            </div>
            {!trailingSettingsValid && <small className="portfolio-risk-feedback negative" role="alert">Use positive trailing pip distances and a 15-minute cycle between 15 and 4320 minutes.</small>}
            {!aggregateRiskSettingsValid && <small className="portfolio-risk-feedback negative" role="alert">Set the aggregate risk limit between 0.1% and 100% of NAV.</small>}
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
        <div className="chart-controls risk-click-controls"><button type="button" className={`risk-guide-stop${selection === 'stopLoss' ? ' selected' : ''}`} onClick={() => setSelection('stopLoss')}>🛑 Set bot stop trigger</button><button type="button" className={`risk-guide-target${selection === 'takeProfit' ? ' selected' : ''}`} onClick={() => setSelection('takeProfit')}>🎯 Set take profit</button><button type="button" className={`risk-guide-average${selection === 'averageEntry' ? ' selected' : ''}`} onClick={() => setSelection('averageEntry')}>⚖️ Set average entry</button></div>
        {chartQuery.isLoading && <p>Loading OANDA chart…</p>}
        {chartQuery.isError && <p role="alert">{chartQuery.error instanceof Error ? chartQuery.error.message : 'Risk chart data unavailable from OANDA.'}</p>}
        {form && supertrendQuery.isLoading && <p className="risk-helper" role="status">Loading completed candles for Supertrend…</p>}
        {form && supertrendQuery.isError && <p className="risk-helper risk-trade-status--error" role="alert">{supertrendQuery.error instanceof Error ? supertrendQuery.error.message : 'Supertrend analysis is unavailable.'}</p>}
        {chartQuery.data && <ForexChart
          data={chartQuery.data}
          activePriceGuide={selection ?? undefined}
          priceGuides={priceGuides}
          dailyEmaClose={dailyEmaClose}
          supertrend={form
            ? {
              timeframe: analysisSupertrendTimeframe,
              atrPeriod: supertrendQuery.data?.atrPeriod ?? 10,
              multiplier: supertrendQuery.data?.multiplier ?? 3,
              currentSupertrend: supertrendAnalysisMatchesDraft ? supertrendQuery.data?.currentSupertrend ?? null : null,
              currentSide: supertrendAnalysisMatchesDraft ? supertrendQuery.data?.currentSide ?? 'NEUTRAL' : 'NEUTRAL',
              points: supertrendAnalysisMatchesDraft ? supertrendQuery.data?.points ?? [] : [],
              zones: supertrendAnalysisMatchesDraft ? supertrendQuery.data?.zones ?? [] : [],
            }
            : undefined}
          onSupertrendTimeframeChange={(value) => update('supertrendTimeframe', value)}
          height={546}
          onPriceGuideChange={(id, price) => setChartPrice(price, id as ProtectedValue)}
        />}
        {supertrendSettingsUnsaved && <small className="supertrend-unsaved" role="status">Supertrend chart timeframe is not saved yet. Save the Risk policy to persist this chart-only setting.</small>}
        </>}
        {form && <section
          className={`global-signal-panel global-signal-panel--chart${form.globalSignalEnabled ? ' is-enabled' : ''}`}
          aria-label="Global Signal settings"
        >
          <div className="global-signal-heading">
            <div>
              <strong>Global Signal</strong>
              <small>Use confirmed local extrema of the selected primary-timeframe close.</small>
            </div>
            <label className={`global-signal-toggle${form.globalSignalEnabled ? ' is-enabled' : ''}`}>
              <input
                type="checkbox"
                checked={form.globalSignalEnabled}
                onChange={(event) => {
                  setTimeframeOverride(null)
                  update('globalSignalEnabled', event.target.checked)
                }}
              />
              <span>{form.globalSignalEnabled ? 'Enabled' : 'Off'}</span>
            </label>
          </div>
          {pairConfig?.globalSignalConfigWarning && (
            <p className="risk-trade-status--error" role="alert">
              ⚠️ {pairConfig.globalSignalConfigWarning}
            </p>
          )}
          {form.globalSignalEnabled && <>
            <div className="global-signal-fields">
              <label className="field-block">
                <span>Primary timeframe</span>
                <select
                  value={form.globalSignalPrimaryTimeframe}
                  onChange={(event) => {
                    setTimeframeOverride(null)
                    update('globalSignalPrimaryTimeframe', event.target.value as RiskConfig['supertrendTimeframe'])
                  }}
                >
                  {GLOBAL_SIGNAL_TIMEFRAMES.map((option) => (
                    <option key={option} value={option}>
                      {GLOBAL_SIGNAL_TIMEFRAME_LABELS[option]}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field-block">
                <span>Extrema order (before pivot)</span>
                <input
                  type="number"
                  min={1}
                  max={100}
                  step={1}
                  value={Number.isInteger(form.globalSignalExtremaOrder)
                    ? form.globalSignalExtremaOrder
                    : ''}
                  onChange={(event) => update(
                    'globalSignalExtremaOrder',
                    event.currentTarget.valueAsNumber,
                  )}
                  aria-describedby="global-signal-extrema-order-help"
                />
                <small id="global-signal-extrema-order-help">
                  Checks this many completed candles before and one quarter
                  (rounded up) after each Close; order 20 means 20 before and 5
                  after. Shared by LONG and SHORT.
                </small>
              </label>
              <div className="global-signal-filter-setting">
                <label className={`global-signal-toggle${form.globalSignalEma7FilterEnabled ? ' is-enabled' : ''}`}>
                  <input
                    type="checkbox"
                    checked={form.globalSignalEma7FilterEnabled}
                    aria-describedby="global-signal-ema7-filter-help"
                    onChange={(event) => update(
                      'globalSignalEma7FilterEnabled',
                      event.target.checked,
                    )}
                  />
                  <span>
                    EMA7 BLOCK {form.globalSignalEma7FilterEnabled ? 'On' : 'Off'}
                  </span>
                </label>
                <small id="global-signal-ema7-filter-help">
                  When enabled, LONG entries must close above Daily EMA(7) and
                  SHORT entries below. Reversal exits and protective trailing
                  are unaffected.
                </small>
              </div>
              <div className="global-signal-filter-setting">
                <label className={`global-signal-toggle${form.globalSignalEntryMomentumFilterEnabled ? ' is-enabled' : ''}`}>
                  <input
                    type="checkbox"
                    checked={form.globalSignalEntryMomentumFilterEnabled}
                    aria-describedby="global-signal-entry-momentum-help"
                    onChange={(event) => update(
                      'globalSignalEntryMomentumFilterEnabled',
                      event.target.checked,
                    )}
                  />
                  <span>
                    Primary-timeframe momentum {form.globalSignalEntryMomentumFilterEnabled ? 'On' : 'Off'}
                  </span>
                </label>
                <small id="global-signal-entry-momentum-help">
                  Optional entry-only filter: the latest three completed primary-timeframe
                  closes must advance in the proposed direction. Off by default pending replay.
                  Reversal exits are unaffected.
                </small>
              </div>
              <div className="global-signal-filter-setting">
                <label className={`global-signal-toggle${form.globalSignalLossTrailingEnabled ? ' is-enabled' : ''}`}>
                  <input
                    type="checkbox"
                    checked={form.globalSignalLossTrailingEnabled}
                    aria-describedby="global-signal-loss-trailing-help"
                    onChange={(event) => update(
                      'globalSignalLossTrailingEnabled',
                      event.target.checked,
                    )}
                  />
                  <span>
                    Loss-side reversal trailing {form.globalSignalLossTrailingEnabled ? 'On' : 'Off'}
                  </span>
                </label>
                <small id="global-signal-loss-trailing-help">
                  Optional per-pair protection: a completed adverse Global Signal reversal
                  may request a safely tighter trailing stop for a losing trade; it never
                  closes the position. Off by default.
                </small>
              </div>
              <label className="field-block">
                <span>Exit method</span>
                <select
                  value={form.globalSignalExitMode}
                  onChange={(event) => update(
                    'globalSignalExitMode',
                    event.target.value as RiskConfig['globalSignalExitMode'],
                  )}
                >
                  <option value="normal">Normal strategy / ROI exit</option>
                  <option value="signal">Global reversal signal (profit only)</option>
                  <option value="signal_trailing">
                    Global reversal signal → account-wide trailing stop
                  </option>
                </select>
              </label>
            </div>
            <p className="global-signal-rule">
              A strict local close minimum creates LONG and a strict local maximum creates SHORT. The configured order counts completed candles before the pivot; one quarter that many (rounded up) must complete after it to confirm. Entry and exit decisions use the confirmation time, not the historical pivot price. When EMA7 BLOCK is enabled, new LONG entries require the confirmation candle close above Daily EMA(7), and SHORT entries below; equality blocks both. Green/orange markers show the pivot; the yellow diamond and dashed connector show the later confirmation candle. These Global Signal chart markers show signals, not broker fills. The optional momentum filter applies only to new Global Signal entries; protective exits are unaffected.
              {form.globalSignalExitMode === 'signal'
                ? ' An opposite confirmed extremum closes only profitable positions; losing positions remain under the fixed broker stop. '
                : form.globalSignalExitMode === 'signal_trailing'
                  ? ' An opposite confirmed extremum requests account-wide trailing protection for non-losing positions; losing positions remain under their existing stop. '
                  : ' Normal strategy and ROI exits remain in control. '}
              {' '}Entry confirmation is controlled account-wide in Portfolio risk. When enabled, a completed 1-minute Supertrend direction must agree with the signal before an order is submitted.
            </p>
          </>}
          {globalSignalEmaBandQuery.isLoading && (
            <small className="global-signal-band-status" role="status">
              Loading completed daily EMA(7) Close values…
            </small>
          )}
          {globalSignalEmaBandQuery.isError && (
            <small className="risk-trade-status--error" role="alert">
              {globalSignalEmaBandQuery.error instanceof Error
                ? globalSignalEmaBandQuery.error.message
                : 'Daily EMA(7) Close chart overlay is unavailable. Extrema signals are unaffected.'}
            </small>
          )}
          <small className="global-signal-save-note">
            Global Signal changes are applied to automatic entries after saving the Risk policy.
          </small>
          {globalSignalSettingsUnsaved && (
            <small className="supertrend-unsaved" role="status">
              Global Signal changes are not active yet. Save the Risk policy or apply them to all pairs.
            </small>
          )}
          {saveFeedback && <p className="risk-save-feedback" role="status">{saveFeedback}</p>}
          {applyAllFeedback && (
            <p
              className={applyAllFeedback.error ? 'risk-trade-status--error' : 'risk-save-feedback'}
              role={applyAllFeedback.error ? 'alert' : 'status'}
            >
              {applyAllFeedback.message}
            </p>
          )}
          <small className="global-signal-save-note">
            🌐 Copies these per-pair Global Signal settings to configured pairs. Pair exposure, volume usage, and other risk settings stay unchanged.
          </small>
          <div className="risk-action-row global-signal-action-row">
            <button
              type="button"
              className="secondary-button"
              onClick={applyGlobalSignalPolicyToAllPairs}
              disabled={
                !form
                || !selectedPair
                || applyGlobalSignalMutation.isPending
                || saveMutation.isPending
              }
            >
              {applyGlobalSignalMutation.isPending
                ? '⏳ Applying…'
                : '🌐 Apply Global Signal to all pairs'}
            </button>
            <button
              type="button"
              className="risk-action-button"
              onClick={saveRiskPolicy}
              disabled={
                !form
                || saveMutation.isPending
                || applyGlobalSignalMutation.isPending
              }
            >
              {saveMutation.isPending ? '⏳ Saving…' : '💾 Save risk policy'}
            </button>
          </div>
        </section>}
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
                    { value: 'AUTO', label: 'Signal-directed', icon: '🧭', detail: 'No Supertrend direction gate' },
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
            </div>
            <p className="risk-helper">ℹ️ Position sizing uses the risk fraction already configured in Setup. Allowed side and account exposure limits apply before an automatic order; AUTO no longer adds a Supertrend direction gate. Profit trailing uses the account-wide activation and gap settings. Loss-side Global Signal trailing is a separate optional per-pair control above, default Off; when enabled, it may request a tighter broker trailing stop after an adverse confirmed reversal, but does not close a losing trade. The plotted Supertrend and counter-trend markers are display-only; inverse entry confirmation still uses its separate account-wide 1-minute setting.</p>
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
          <div className="risk-action-row">
            <button
              type="button"
              className="risk-action-button"
              onClick={saveRiskPolicy}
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
              <div><p className="eyebrow">POST-TRADE · BOT TRIGGER</p><h3>Set stop trigger and target</h3></div>
              <span className="pill neutral">{selectedTrade ? `${selectedTrade.side} · ${selectedTrade.id}` : 'No open trade'}</span>
          </div>
          <p className="risk-helper">The stop price is a bot-managed trigger, not a broker fixed stop. When the adverse price reaches it, the account-wide trailing profile starts at the broker. Any existing broker stop is left unchanged; take profit is still sent to OANDA.</p>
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
                <span>Bot stop trigger</span>
                <div className="value-mode"><input value={form.stopLoss ?? ''} placeholder="Chart or value" onChange={(event) => update('stopLoss', event.target.value || null)} />{modeOptions(form.stopLossMode, (value) => update('stopLossMode', value))}</div>
                {renderValues(stopValues)}
                <small className="risk-field-help">On a new trade, a broker emergency stop is placed three times farther from entry. The bot switches to account-wide trailing only when this trigger is reached.</small>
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
            </div>
            <div className="risk-action-row">
              <button type="button" onClick={() => {
                if (!selectedTrade) return
                if (stopLossInvalid || takeProfitInvalid) {
                  setExecutionFeedback({ message: 'Enter valid stop-loss and take-profit values in the selected units.', error: true, kind: 'protection' })
                  return
                }
                if (!stopPrice && !takeProfitPrice) {
                  setExecutionFeedback({ message: 'Set a stop trigger or take profit before applying.', error: true, kind: 'protection' })
                  return
                }
                setExecutionFeedback(null)
                protectionMutation.mutate({
                  tradeId: selectedTrade.id,
                  payload: {
                    ...(stopPrice ? { stopLoss: stopPrice } : {}),
                    ...(takeProfitPrice ? { takeProfit: takeProfitPrice } : {}),
                  },
                })
              }} className="risk-action-button" disabled={!selectedTrade || !quote?.tradeable || protectionMutation.isPending}>{protectionMutation.isPending ? 'Saving…' : 'Save trigger and target'}</button>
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
