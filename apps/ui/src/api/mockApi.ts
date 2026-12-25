import type {
  AccountSummary,
  AccountPerformanceHistory,
  AlertItem,
  AppSettings,
  MarketSummary,
  Order,
  PortfolioSummary,
  RiskSummary,
  StrategySignal,
  WatchItem,
} from '../types'
import type { ForexChartData } from '../components/ForexChart'

export type RiskConfig = {
  pair: string
  leverage: string
  maxExposure: string
  maxExposureMode: 'margin_gbp' | 'margin_percent' | 'units' | 'percent' | 'absolute'
  side: 'LONG' | 'SHORT' | 'BOTH' | 'NONE' | 'AUTO'
  supertrendTimeframe: 'M5' | 'M15' | 'M30' | 'H1' | 'H4' | 'H12' | 'D' | 'W' | 'M'
  globalSignalEnabled: boolean
  globalSignalEma7FilterEnabled: boolean
  globalSignalEntryMomentumFilterEnabled: boolean
  globalSignalLossTrailingEnabled: boolean
  globalSignalPrimaryTimeframe: RiskConfig['supertrendTimeframe']
  globalSignalExtremaOrder: number
  globalSignalExitMode: 'normal' | 'signal' | 'signal_trailing'
  globalSignalEntryMode: 'immediate' | 'trailing'
  globalSignalEntryTrackingSeconds: number
  stopLoss: string | null
  stopLossMode: 'percent' | 'price' | 'pips'
  trailingProfitBufferPips: string
  stopLossOverride?: boolean
  stopLossSource?: string
  stopLossIssue?: string
  takeProfit: string | null
  takeProfitMode: 'percent' | 'price' | 'pips'
  averageEntry: string | null
  averageEntryMode: 'percent' | 'price' | 'pips'
  maxAdds: string
  source: string
  globalSignalConfigWarning?: string
}
export type GlobalSignalApplyInput = Pick<RiskConfig,
  | 'globalSignalEnabled'
  | 'globalSignalEma7FilterEnabled'
  | 'globalSignalEntryMomentumFilterEnabled'
  | 'globalSignalLossTrailingEnabled'
  | 'globalSignalPrimaryTimeframe'
  | 'globalSignalExtremaOrder'
  | 'globalSignalExitMode'
> & { pair: string }
export type GlobalSignalApplyResult = {
  pairCount: number
  pairs: string[]
  settings: Omit<GlobalSignalApplyInput, 'pair'>
}
export type SupertrendAnalysis = {
  pair: string
  timeframe: string
  source?: string
  checkedAt: string
  supertrendTimeframe: RiskConfig['supertrendTimeframe']
  atrPeriod: number
  multiplier: number
  currentSupertrend: number | null
  currentSide: 'LONG' | 'SHORT' | 'NEUTRAL'
  points: Array<{
    time: string
    endTime: string
    supertrend: number | null
    side: 'LONG' | 'SHORT' | 'NEUTRAL'
  }>
  zones: Array<{
    side: 'LONG' | 'SHORT' | 'NEUTRAL'
    startTime: string
    endTime: string
  }>
}
export type PortfolioRiskConfig = { maxOpenTrades: number; maxDrawdownPercent: number; dailyLossLimitPercent: number; maxMarginUsagePercent: number; maxAccountExposurePercent: number; entryPriceSource: 'market' | 'order_book' | 'order_book_level'; orderBookLevel: number; inverseTrailingEntryEnabled: boolean; inverseTrailingEntryWaitMinutes: number; trailingActivationOffsetPips: string; trailingGapPips: string; trailingTimeCycleMinutes: number; trailingParameterMode: 'manual' | 'automatic'; trailingProfitBufferPips: string; trailingTimeCycleHours: number | string; globalStopLossEnabled: boolean; globalStopLossMode: 'fixed_percent' | 'automatic_ema'; globalStopLossPercent: string; globalStopLossScale: string; highRiskFilterEnabled: boolean; maxAggregateStopRiskPercent: string; cancelCorrelatedOrdersOnFill: boolean; stopped: boolean; stopReason: string | null; emailSummaryEnabled: boolean }
export type PortfolioRiskSummary = RiskSummary & { config: PortfolioRiskConfig }
export type AggregateStopRiskSummary = {
  riskAmount: string | null
  limitAmount: string
  utilizationPercent: number | null
  level: 'yellow' | 'orange' | 'red'
  blocked: boolean
  reason: string | null
  unprotectedPositions: number
  accountCurrency: string
  filterEnabled: boolean
  maxRiskPercent: string
  updatedAt: string
}
export type LiquidityLevel = { price: string; units: string }
export type LiveQuote = { pair: string; bid: string; ask: string; spread: string; time: string; tradeable: boolean; environment: string; displayName?: string; instrumentType?: string | null; displayPrecision: number; tradeUnitsPrecision: number; minimumTradeSize: string; maximumOrderUnits?: string | null; maximumPositionSize?: string | null; baseCurrency?: string | null; quoteCurrency?: string | null; pipSize?: string; pipLocation?: number; marginRate?: string | null; bids?: LiquidityLevel[]; asks?: LiquidityLevel[]; unitsAvailable?: Record<string, Record<string, string>> | null; accountCurrency?: string; marginAvailable?: string; marginUsed?: string | null; marginAvailableGbp?: string | null; marginConversionError?: string | null; quoteToAccountRate?: string | null; conversionError?: string | null }
export type RiskStopPreview = {
  pair: string
  side: 'BUY' | 'SELL'
  entryPrice: string
  stopPrice: string
  emergencyStopPrice: string
  pipSize: string
  pipLocation: number
  stopDistancePips: string
  emergencyStopDistancePips: string
  stopPercent: string
  emaRangePercent: string
  emaHigh5Daily: string
  emaLow5Daily: string
  riskFraction: string
  riskBudget: string
  estimatedRisk: string
  accountCurrency: string
  quoteToAccountLossRate: string
  units: string
  sizingStatus: 'sized' | 'below_minimum_trade_size'
  completedDailyCandles: number
}
export type AutomaticTrailingPreview = {
  pair: string
  side: 'BUY' | 'SELL'
  referencePrice: string
  activationOffsetPips: string
  initialGapPips: string
  cycleMinutes: number
  atrM5: string
  atrH1: string
  atrD1: string
  smaHighH4: string
  smaLowH4: string
  channelPositionPercent: string
  directionalMultiplier: string
  pipSize: string
  completedM5Candles: number
  completedH1Candles: number
  completedD1Candles: number
  completedH4Candles: number
}
export type TrailingRecoveryStatus = {
  status: 'starting' | 'waiting_market' | 'waiting_pair' | 'monitoring' | 'extended' | 'completed' | 'closed' | 'failed' | 'interrupted'
  phase: 'monitoring' | 'extended'
  selectedAt: string
  selectionPrice: string
  selectionQuoteTime: string
  selectionPnl: string
  startedAt: string | null
  initialPnl: string | null
  currentPnl: string
  trailingDistance: string | null
  elapsedSeconds: number
  message: string
  trailingStopActive?: boolean
  nextMarketOpenAt?: string | null
  currentPrice?: string | null
  priceChange?: string | null
  priceImproved?: boolean | null
  pnlChange?: string | null
  closedAt?: string
  fillPrice?: string
}
export type TrailingManagementStatus = {
  reasonCode:
    | 'profit_trailing_active'
    | 'profit_trailing_pending'
    | 'profit_waiting_offset'
    | 'loss_trailing_active'
    | 'existing_trailing_active'
    | 'loss_filter_disabled'
    | 'loss_filter_unavailable'
    | 'loss_waiting_approval'
    | 'loss_waiting_reversal'
    | 'loss_limit_exceeded'
    | 'loss_reversal_pending'
    | 'ema_close_loss_trailing_active'
    | 'ema_close_loss_trailing_pending'
    | 'ema_close_loss_trailing_paused'
    | 'virtual_stop_waiting'
    | 'virtual_stop_trailing_pending'
    | 'virtual_stop_trailing_active'
    | 'peak_profit_trailing_active'
    | 'peak_profit_already_protected'
    | 'peak_profit_closed'
    | 'peak_profit_waiting_cycle'
    | 'global_signal_reversal_trailing_active'
    | 'global_signal_reversal_trailing_pending'
    | 'global_signal_loss_trailing_active'
    | 'global_signal_loss_trailing_pending'
    | 'global_signal_loss_trailing_error'
    | 'market_unavailable'
    | 'market_data_unavailable'
    | 'monitor_pending'
    | 'monitor_paused'
    | 'monitor_error'
    | 'monitor_stopped'
    | 'management_error'
  monitorState?: string
  openTradeCount?: number
  bestFavorablePrice?: string
  peakHistoryAvailable?: boolean
  distanceToBestPricePips?: string
  minimumTrailingDistancePips?: string
  closeReason?: string
  tradeSide?: 'LONG' | 'SHORT'
  approvedSide?: 'LONG' | 'SHORT' | null
  filterSource?: string | null
  filterEnabled?: boolean
  filterAvailable?: boolean
  profitPips?: string
  activationOffsetPips?: string
  gapPips?: string
  brokerGapPips?: string | null
  timeMultiplier?: string
  maximumLossPips?: string
  globalSignalLossTrailing?: boolean
  globalSignalLossTrailingPending?: boolean
  globalSignalLossTrailingStatus?: string | null
  globalSignalLossTrailingProtectionState?:
    | 'confirmed'
    | 'unconfirmed'
    | 'last_observed_retained'
    | null
  globalSignalLossTrailingAttemptCount?: number
  globalSignalLossTrailingConfirmedAt?: string | null
  trailingActive?: boolean
  stopLossPrice?: string | null
  virtualStopPrice?: string | null
  virtualStopActivated?: boolean
  stopLossPolicyMode?: 'fixed_percent' | 'automatic_ema'
  lossStopPercent?: string | null
  lossTrailingGapPrice?: string | null
  lossTrailingSource?: 'virtual_stop' | 'ema_close' | null
  emaCloseConditionActive?: boolean
  emaCloseValue?: string | null
  emaCloseTimeframe?: string | null
  emaCloseCandleTime?: string | null
  virtualStopDynamic?: boolean
  virtualStopRefreshed?: boolean
  emergencyStopPrice?: string | null
  updatedAt?: string
  error?: string
}
export type BrokerTrade = { id: string; symbol: string; side: 'BUY' | 'SELL'; units: string; entryPrice: string; currentPrice: string | null; exitPrice: string | null; stopLoss: string | null; stopLossType?: 'fixed' | 'trailing' | 'none'; stopLossExtended?: boolean; virtualStopPrice?: string; virtualStopActivated?: boolean; virtualStopDynamic?: boolean; virtualStopRefreshed?: boolean; emergencyStopPrice?: string | null; trailingStopDistance?: string | null; trailingManagement?: TrailingManagementStatus; trailingProfile?: { mode: 'automatic' | 'manual'; status: 'ready' | 'pending' | 'unavailable'; cycleMinutes: number | null; activationOffsetPips: string | null; initialGapPips: string | null }; takeProfit: string | null; pnl: string; financing?: string | null; trailingRecovery?: TrailingRecoveryStatus; openedAt: string | null; closedAt: string | null; status: 'open' | 'closed'; manual: boolean; source: string; clientOrderId: string | null; entrySignalSource?: string | null; entrySignalTimeframe?: string | null; fastTradeActive?: boolean; fastTradeDueAt?: string | null }
export type TradePriceHistory = {
  pair: string
  granularity: string
  from: string
  to: string
  candles: Array<{ time: string; high: string; low: string; close: string }>
}
export type BrokerPositions = { open: BrokerTrade[]; closed: BrokerTrade[]; accountCurrency?: string; fastTradeEnabled?: boolean }
export type BrokerPendingOrder = { id: string; symbol: string; side: 'BUY' | 'SELL'; volume: string; price: string; status: string; createdAt: string | null; risk: string; manual: boolean }
export type ServerMetrics = {
  cpuPercent: number
  memoryPercent: number
  memoryUsed: number
  memoryTotal: number
  timestamp: string
}
export type ServerExecutionStatus = {
  environment: 'practice' | 'live'
  environmentSource: 'environment' | 'config' | 'default'
  executionMode: 'backtest' | 'hyperopt' | 'dry_run' | 'practice' | 'live'
  executionModeSource: 'environment' | 'config' | 'default'
}
export const EMAIL_NOTIFICATION_EVENT_KEYS = [
  'auto_trade_opened',
  'auto_trade_closed',
  'auto_trade_failed',
  'risk_filter_rejected',
  'auto_execution_error',
  'auto_hyperopt_started',
  'auto_hyperopt_completed',
  'manual_order_submitted',
  'manual_order_failed',
  'manual_trade_closed',
  'trailing_direction_changed',
  'global_stop_loss_extended',
] as const
export type EmailNotificationEvent = (typeof EMAIL_NOTIFICATION_EVENT_KEYS)[number]
export type EmailNotificationSettings = {
  enabled: boolean
  recipientEmail: string
  smtpUsername: string
  smtpHost: string
  smtpPort: number
  appPasswordConfigured: boolean
  events: Record<EmailNotificationEvent, boolean>
}
export type MarketStatus = {
  state: 'open' | 'closed_weekly' | 'broker_closed' | 'unknown'
  isOpen: boolean | null
  scheduledOpen: boolean
  brokerTradeable: boolean | null
  brokerStatusKnown: boolean
  closureReason: 'broker_closed' | 'weekend' | 'holiday' | null
  holidayName?: string | null
  nextTransitionReason?: 'weekly' | 'holiday' | null
  updatedAt: string
  nextTransition: 'open' | 'close' | null
  nextTransitionAt: string | null
  timezone: string
  schedule: string
  source: string
}

const browserOrigin = typeof window !== 'undefined' ? window.location.origin : 'http://127.0.0.1:8090'
const browserWebSocketOrigin = typeof window !== 'undefined'
  ? `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}`
  : 'ws://127.0.0.1:8090'
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? browserOrigin).replace(/\/$/, '')
const WS_BASE_URL = (import.meta.env.VITE_WS_BASE_URL ?? browserWebSocketOrigin).replace(/\/$/, '')
const AUTH_SESSION_STORAGE_KEY = 'fx-control-api-session'

export type AuthSession = {
  username: string
  role: 'viewer' | 'operator' | 'admin'
  sessionToken: string
  csrfToken: string
}

function readAuthSession(storage: Storage): AuthSession | null {
  const serialized = storage.getItem(AUTH_SESSION_STORAGE_KEY)
  if (!serialized) return null

  let parsed: unknown
  try {
    parsed = JSON.parse(serialized)
  } catch {
    storage.removeItem(AUTH_SESSION_STORAGE_KEY)
    return null
  }

  if (typeof parsed !== 'object' || parsed === null) {
    storage.removeItem(AUTH_SESSION_STORAGE_KEY)
    return null
  }
  const session = parsed as Record<string, unknown>
  if (
    typeof session.sessionToken === 'string'
    && typeof session.csrfToken === 'string'
    && typeof session.username === 'string'
    && (session.role === 'viewer' || session.role === 'operator' || session.role === 'admin')
  ) {
    return parsed as AuthSession
  }

  storage.removeItem(AUTH_SESSION_STORAGE_KEY)
  return null
}

export function getStoredAuthSession(): AuthSession | null {
  return readAuthSession(window.localStorage) ?? readAuthSession(window.sessionStorage)
}

function saveAuthSession(session: AuthSession | null, rememberMe = false): void {
  if (session) {
    const targetStorage = rememberMe ? window.localStorage : window.sessionStorage
    const otherStorage = rememberMe ? window.sessionStorage : window.localStorage
    targetStorage.setItem(AUTH_SESSION_STORAGE_KEY, JSON.stringify(session))
    otherStorage.removeItem(AUTH_SESSION_STORAGE_KEY)
    return
  }
  window.localStorage.removeItem(AUTH_SESSION_STORAGE_KEY)
  window.sessionStorage.removeItem(AUTH_SESSION_STORAGE_KEY)
}

async function fetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers)
  const session = getStoredAuthSession()
  if (session) {
    headers.set('X-Session-Token', session.sessionToken)
    headers.set('X-User-Role', session.role)
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes((init.method ?? 'GET').toUpperCase())) {
      headers.set('X-CSRF-Token', session.csrfToken)
    }
  }
  const response = await globalThis.fetch(input, { ...init, headers })
  if (response.status === 401 && session) {
    saveAuthSession(null)
    window.dispatchEvent(new Event('fx-auth-expired'))
  }
  return response
}

export async function loginUser(
  username: string,
  password: string,
  rememberMe = false,
): Promise<AuthSession> {
  const response = await globalThis.fetch(buildApiUrl('/api/v1/auth/login'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  })
  if (!response.ok) {
    if (response.status === 404) {
      throw new Error(
        'Login service not found. Check that the app is connected to the Forex API server and that VITE_API_BASE_URL is correct.',
      )
    }
    let detail = `HTTP ${response.status}`
    try {
      const payload = await response.json() as { detail?: unknown }
      if (typeof payload.detail === 'string') detail = payload.detail
    } catch {
      // The status still explains why authentication failed.
    }
    throw new Error(`Login failed: ${detail}`)
  }
  const payload = await response.json() as {
    user: { username: string; role: AuthSession['role'] }
    sessionToken: string
    csrfToken: string
  }
  const session: AuthSession = {
    username: payload.user.username,
    role: payload.user.role,
    sessionToken: payload.sessionToken,
    csrfToken: payload.csrfToken,
  }
  saveAuthSession(session, rememberMe)
  return session
}

export async function getAuthSession(): Promise<AuthSession> {
  const stored = getStoredAuthSession()
  if (!stored) throw new Error('No authenticated session')
  const response = await fetch(buildApiUrl('/api/v1/auth/session'))
  if (!response.ok) throw new Error('Session is invalid or has expired')
  const payload = await response.json() as { username: string; role: AuthSession['role'] }
  return { ...stored, username: payload.username, role: payload.role }
}

export async function logoutUser(): Promise<void> {
  try {
    const response = await fetch(buildApiUrl('/api/v1/auth/logout'), { method: 'POST' })
    if (!response.ok) throw new Error('Logout failed')
  } finally {
    saveAuthSession(null)
  }
}

export type StrategyReview = {
  status: 'pending' | 'approved' | 'rejected'
  strategyClass: string
  pair: string
  timeframe: string
  notes: string
  lastUpdated: string
  approvedRevision?: {
    pair: string
    timeframe: string
    strategyClass: string
    approvedAt: string
    hyperopt?: Record<string, unknown> & {
      dataRevision?: string
      parameters?: Record<string, string | number | boolean>
      bestParameters?: Record<string, string | number | boolean>
      minimal_roi?: Record<string, number>
      bestMinimalRoi?: Record<string, number>
      trailingStopLoss?: boolean
      optimizeRoi?: boolean
      mtfFilter?: MtfFilterSettings
      runSettings?: {
        analyzePerEpoch?: boolean
        mtfFilter?: MtfFilterSettings
      }
      stopLoss?: {
        mode: 'pips' | 'percent' | 'money'
        value: string
        unit?: string
        optimized: boolean
      }
    }
  } | null
}

export type MtfFilterTimeframe = 'M30' | 'H1' | 'H4'

export type MtfFilterSettings = {
  enabled: boolean
  timeframes: MtfFilterTimeframe[]
}

export type HyperoptCandidateRow = {
  rank: number
  trailingStopLoss?: boolean
  optimizeRoi?: boolean
  useExitSignal?: boolean
  mtfFilter?: MtfFilterSettings
  parameters: Record<string, string | number | boolean>
  minimal_roi?: Record<string, number>
  stopLoss?: {
    mode: 'pips' | 'percent' | 'money'
    value: string
    unit?: string
    optimized: boolean
  }
  objective: string
  trainNetPl: string
  validationNetPl: string
  validationDrawdown: string
  validationTrades: number
  validationWinRate?: string
  validationProfitPercent?: string
}

export type HyperoptReport = {
  hyperoptId?: string
  executedAt?: string
  candleCount?: number
  startDate?: string
  endDate?: string
  pair: string
  timeframe: string
  status: string
  strategy: string
  strategyClass?: string
  dataSource: string
  dataRevision: string
  dataHash: string
  candidatesTested: number
  attemptsRequested: number
  hyperoptLoss: string
  costSettings?: {
    spread: string
    slippage: string
    financingRatePerDayPercent: string
    commissionRatePercent: string
  }
  stopLoss?: {
    mode: 'pips' | 'percent' | 'money'
    value: string
    unit: string
    optimized: boolean
  }
  trailingStopLoss?: boolean
  optimizeRoi?: boolean
  useExitSignal?: boolean
  mtfFilter?: MtfFilterSettings
  runSettings?: {
    analyzePerEpoch?: boolean
    mtfFilter?: MtfFilterSettings
  }
  positionSizing?: {
    mode: 'risk' | 'units' | 'account_amount'
    value: string | null
    unit: string
    accountCurrency: string
    riskFraction: string
    stopPips: string
    quoteToAccountRate: string
  }
  historyMode: 'candles' | 'days' | 'date_range'
  historyValue: number
  steps: number
  trainCandles: number
  validationCandles: number
  bestParameters: Record<string, string | number | boolean>
  bestMinimalRoi?: Record<string, number>
  objective: string
  train: { netPl: string; drawdown: string; trades: number }
  validation: {
    netPl: string
    drawdown: string
    trades: number
    winRate?: string
    profitPercent?: string
  }
  candidates: HyperoptCandidateRow[]
  reportText: string
}

export type HyperoptReportHistoryEntry = {
  completedAt: string
  report: HyperoptReport
}

export type HyperoptStatus = {
  pair: string
  timeframe?: string
  strategyClass?: string
  phase?: string
  status: 'idle' | 'running' | 'completed' | 'stopped' | 'failed'
  attemptsCompleted: number
  attemptsTotal: number
  workers?: number
  availableWorkers: number
  startedAt?: string
  error?: string | null
  report?: HyperoptReport | null
  hasLastReport?: boolean
}

export type ManualHyperoptWorkflow = {
  status: 'idle' | 'queued' | 'running' | 'completed' | 'failed' | 'stopped' | 'interrupted'
  mode?: 'objective' | 'pairs' | null
  pairs?: Array<{ pair: string; timeframe: string; strategyClass: string }>
  results: Array<{
    pair: string
    objective?: string
    status: string
    error?: string | null
    netPl?: string | null
    completedAt?: string
  }>
  position?: number
  total?: number
  currentPair?: string
  currentObjective?: string
  phase?: string
  launchStatus?: string
  launchError?: string | null
  cancelRequested?: boolean
  startedAt?: string
  completedAt?: string
  message?: string
}

export type AutoHyperoptPair = {
  pair: string
  timeframe: string
  strategyClass: string
}

export type AutoHyperoptResult = {
  status: 'running' | 'completed' | 'failed' | 'stopped' | 'interrupted'
  completedAt?: string | null
  error?: string | null
  netPl?: string | null
}

export type AutoHyperoptSchedule = {
  enabled: boolean
  weekdays: number[]
  time: string
  approvalMode: 'automatic' | 'manual'
  workers: number
  availableWorkers: number
  timezone: 'server-local'
  pairs: AutoHyperoptPair[]
  availablePairs: Array<AutoHyperoptPair & {
    approvedAt?: string | null
    settings?: {
      attempts?: number | null
      analyzePerEpoch?: boolean
      optimizeRoi?: boolean
      stopDistanceMode?: string
    }
    selected: boolean
    lastHyperopt?: AutoHyperoptResult | null
  }>
  queue: {
    status: 'idle' | 'queued' | 'running' | 'completed' | 'failed' | 'interrupted'
    startedAt?: string
    completedAt?: string
    scheduledAt?: string
    activePair?: string | null
    position?: number
    total?: number
    launchStatus?: 'preparing' | 'submitting' | 'started' | 'failed'
    launchRequestedAt?: string
    hyperoptStartedAt?: string
    launchFailedAt?: string
    launchError?: string | null
    message?: string
  }
  scheduler: {
    running: boolean
    serverNow?: string
    serverTimezone?: string
    nextRunAt?: string | null
    lastCheckedAt?: string | null
    lastTriggeredDate?: string | null
    scheduleDue?: boolean
    lastDecision?: string
  }
}

export type CandleCacheInventory = {
  instrument: string
  timeframe: string
  cachedRanges: number
  candles: number
  from: string | null
  to: string | null
  ranges: Array<{
    key: string
    kind: 'latest' | 'range'
    requestedStart: string | null
    requestedEnd: string | null
    candles: number
    from: string | null
    to: string | null
  }>
}

export type BacktestRunResult = {
  id: string
  status: string
  phase?: string
  pair?: string
  timeframe?: string
  steps?: number
  message: string
  historyProgress?: number
  backtestProgress?: number
  netPl?: string
  trades?: number
  startingBalance?: string
  endingBalance?: string
  winRate?: string
  maxDrawdown?: string
  strategy?: string
  backtestWindow?: string
  dataSource?: string
  warning?: string
  execution?: {
    riskFraction: string
    spread: string
    slippage: string
    financingRatePerDayPercent: string
    commissionRatePercent: string
    positionSizeMode: 'risk' | 'units' | 'account_amount'
    positionSize: string | null
    positionSizeUnit: string
    accountCurrency: string
    quoteToAccountRate: string
    stopLossMode: 'pips' | 'percent' | 'money'
    stopLossValue: string
    stopLossUnit: string
    stopLossOptimized: boolean
    trailingStopLoss: boolean
    useRoi: boolean
    useExitSignal: boolean
    mtfFilter: MtfFilterSettings
    configSource: 'approved-hyperopt' | 'default'
  }
  tradeDetails?: Array<Record<string, string | number | null | boolean>>
  summary?: Record<string, string | number | null>
  result?: BacktestRunResult
}
export type AutoExecutionResult = {
  pair: string
  timeframe: string
  signal?: 'long' | 'short' | 'flat' | string
  candleTime?: string
  generatedAt?: string
  signalPrice?: string
  status: string
  reason?: string
  orderId?: string
  transactionId?: string
  fillPrice?: string
  units?: number | string
  clientOrderId?: string
  row?: number
  entryPrice?: string
  fallbackPrice?: boolean
  nextAttemptAt?: string
  finalMarketOrder?: boolean
  signalSource?: 'global' | 'strategy' | string
  signalTimeframe?: string
  entryTracking?: GlobalSignalEntryTracking
}

export type GlobalSignalEntryTracking = {
  pair: string
  instrument: string
  side: 'LONG' | 'SHORT'
  signalTime: string
  pivotTime?: string | null
  status: 'tracking' | 'triggered' | 'expired' | 'cancelled'
  startedAt: string
  expiresAt?: string
  completedAt?: string
  quoteTime: string
  currentPrice: string
  bestPrice: string
  bestPriceTime?: string
  entrySpread?: string
  triggerPrice: string
  pipSize: string
  displayPrecision: number
  trackingSeconds?: number
  adaptiveDistance?: string
  currentSupertrend?: string | null
  supertrendSide?: 'LONG' | 'SHORT' | 'NEUTRAL'
  supertrendAtrPeriod?: number
  supertrendMultiplier?: number
  supertrendCandlesRequired?: number
  supertrendCandlesConfirmed?: number
  supertrendCandlesRemaining?: number
  entryTrigger?: 'sharp_momentum' | 'confirmed_pullback' | 'supertrend_1m'
  entryOrderStatus?: string
  algorithmVersion?: string
  replacementRequested?: boolean
  replacementCount?: number
  fallbackEntryAttempted?: boolean
  cancelReason?: string
  breakevenEstimate?: {
    status: 'reached' | 'not_reached' | 'unavailable'
    reachedAt?: string | null
    elapsedSeconds?: number | null
    targetPrice?: string
    checkedAt?: string
    reason?: string
  }
  minuteHistory?: Array<{ time: string; high: string; low: string; close?: string; supertrend?: string; side?: string }>
  samples: Array<{
    time: string
    price: string
    bestPrice: string
    triggerPrice: string
    adaptiveDistance?: string
    supertrend?: string
    supertrendSide?: string
  }>
}

export type AutoExecutionPairStatus = {
  pair: string
  ready: boolean
  status: 'running' | 'stopped'
  reasons: string[]
}

export type AutoExecutionStatus = {
  enabled: boolean
  preCloseProtectionEnabled: boolean
  marketOpenProtectionEnabled: boolean
  fastTradeEnabled?: boolean
  marketOpenCooldown?: {
    active: boolean
    openedAt: string | null
    cooldownUntil: string | null
  }
  pendingStart?: boolean
  workerRunning: boolean
  environment: string
  lastCycleAt?: string | null
  lastError?: string | null
  pairStatuses: AutoExecutionPairStatus[]
  results: AutoExecutionResult[]
  globalSignalEntryTracking?: Record<string, GlobalSignalEntryTracking>
  globalSignalEntryTrackingHistory?: GlobalSignalEntryTracking[]
  globalSignalEntryBreakeven?: {
    sampleCount: number
    totalElapsedSeconds: number
    averageElapsedSeconds: number
    updatedAt: string | null
  }
}

export type RecentStrategySignal = {
  pair: string
  timeframe: string
  signal: 'long' | 'short' | 'flat'
  signalPrice?: string
  candleTime?: string
  candlesBack?: number
  searchedCandles?: number
  currentPrice?: string
  quoteTime?: string
}

export async function getAutoExecutionStatus(): Promise<AutoExecutionStatus> {
  const response = await fetch(buildApiUrl('/api/v1/strategy/auto-execution'))
  if (!response.ok) throw new Error('Automatic strategy execution status unavailable')
  return response.json() as Promise<AutoExecutionStatus>
}

export async function findRecentStrategySignal(pair: string): Promise<RecentStrategySignal> {
  const response = await fetch(buildApiUrl(`/api/v1/strategy/recent-signal?pair=${encodeURIComponent(pair)}`))
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Could not search recent strategy signals')
  }
  return response.json() as Promise<RecentStrategySignal>
}

export async function setAutoExecution(
  enabled: boolean,
  deferUntilReady = false,
  preCloseProtectionEnabled?: boolean,
  marketOpenProtectionEnabled?: boolean,
): Promise<AutoExecutionStatus> {
  const response = await fetch(buildApiUrl('/api/v1/strategy/auto-execution'), {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ enabled, deferUntilReady, preCloseProtectionEnabled, marketOpenProtectionEnabled }),
  })
  if (!response.ok) {
    let detail = 'Automatic strategy execution update rejected'
    try {
      detail = ((await response.json()) as { detail?: string }).detail ?? detail
    } catch {
      // Keep the explicit status-based error when the body is not JSON.
    }
    throw new Error(detail)
  }
  return response.json() as Promise<AutoExecutionStatus>
}

export async function setFastTrade(enabled: boolean): Promise<{ fastTradeEnabled: boolean }> {
  const response = await fetch(buildApiUrl('/api/v1/strategy/fast-trade'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  })
  if (!response.ok) {
    let detail = 'Fast Trade update rejected'
    try {
      detail = ((await response.json()) as { detail?: string }).detail ?? detail
    } catch {
      // Keep the default message when the body is not JSON.
    }
    throw new Error(detail)
  }
  return response.json() as Promise<{ fastTradeEnabled: boolean }>
}

async function throwApiError(response: Response, message: string): Promise<never> {
  let detail = `HTTP ${response.status}`
  try {
    detail = ((await response.json()) as { detail?: string }).detail ?? detail
  } catch {
    // Preserve the HTTP status when the API did not return JSON.
  }
  throw new Error(`${message}: ${detail}`)
}

export async function startHyperopt(payload: { pair: string; timeframe: string; strategyClass: string; steps: number; attempts: number; workers: number; resetPrevious?: boolean; historyMode?: 'candles' | 'days' | 'date_range'; historyValue?: number; startDate?: string; endDate?: string; hyperoptLoss?: string; spread?: string; slippage?: string; financingRatePerDayPercent?: string; commissionRatePercent?: string; positionSizeMode?: 'risk' | 'units' | 'account_amount'; positionSize?: string; stopDistanceMode?: 'static' | 'automatic'; stopLossMode?: 'pips' | 'percent' | 'money'; stopLossValue?: string; trailingStopLoss?: boolean; optimizeRoi?: boolean; analyzePerEpoch?: boolean; mtfFilter?: MtfFilterSettings }): Promise<{ pair: string; status: string; attemptsTotal: number; workers: number }> {
  const response = await fetch(buildApiUrl('/api/v1/hyperopt/start'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ resetPrevious: true, ...payload }),
  })
  if (!response.ok) return throwApiError(response, 'Hyperopt request rejected')
  return response.json() as Promise<{ pair: string; status: string; attemptsTotal: number; workers: number }>
}

export async function getHyperoptStatus(pair: string, strategyClass: string, timeframe: string): Promise<HyperoptStatus> {
  const params = new URLSearchParams({ pair, strategy_class: strategyClass, timeframe })
  const response = await fetch(buildApiUrl(`/api/v1/hyperopt/status?${params.toString()}`))
  if (!response.ok) return throwApiError(response, 'Hyperopt status unavailable')
  return response.json() as Promise<HyperoptStatus>
}

export async function stopHyperopt(pair: string, strategyClass: string, timeframe: string): Promise<{ pair: string; status: string }> {
  const response = await fetch(buildApiUrl('/api/v1/hyperopt/stop'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ pair, strategyClass, timeframe }),
  })
  if (!response.ok) return throwApiError(response, 'Hyperopt stop request rejected')
  return response.json() as Promise<{ pair: string; status: string }>
}

export async function getHyperoptReport(pair: string, strategyClass: string, timeframe: string): Promise<{ pair: string; available: boolean; completedAt?: string; report?: HyperoptReport }> {
  const params = new URLSearchParams({ pair, strategy_class: strategyClass, timeframe })
  const response = await fetch(buildApiUrl(`/api/v1/hyperopt/report?${params.toString()}`))
  if (!response.ok) return throwApiError(response, 'Hyperopt report unavailable')
  return response.json() as Promise<{ pair: string; available: boolean; completedAt?: string; report?: HyperoptReport }>
}

export type HyperoptSavedScope = { pair: string; strategyClass: string; timeframe: string }

export async function getHyperoptSavedScopes(): Promise<HyperoptSavedScope[]> {
  const response = await fetch(buildApiUrl('/api/v1/hyperopt/saved-pairs'))
  if (!response.ok) return throwApiError(response, 'Saved Hyperopt results unavailable')
  return ((await response.json()) as { scopes: HyperoptSavedScope[] }).scopes
}

export async function getHyperoptReports(pair: string, strategyClass: string, timeframe: string): Promise<{ pair: string; reports: HyperoptReportHistoryEntry[] }> {
  const params = new URLSearchParams({ pair, strategy_class: strategyClass, timeframe })
  const response = await fetch(buildApiUrl(`/api/v1/hyperopt/reports?${params.toString()}`))
  if (!response.ok) return throwApiError(response, 'Hyperopt history unavailable')
  return response.json() as Promise<{ pair: string; reports: HyperoptReportHistoryEntry[] }>
}

export async function deleteHyperoptReport(payload: {
  pair: string
  strategyClass: string
  timeframe: string
  dataRevision: string
}): Promise<{ pair: string; dataRevision: string; deleted: boolean }> {
  const params = new URLSearchParams({
    pair: payload.pair,
    strategy_class: payload.strategyClass,
    timeframe: payload.timeframe,
    data_revision: payload.dataRevision,
  })
  const response = await fetch(buildApiUrl(`/api/v1/hyperopt/reports?${params.toString()}`), {
    method: 'DELETE',
  })
  if (!response.ok) return throwApiError(response, 'Hyperopt result deletion rejected')
  return response.json() as Promise<{ pair: string; dataRevision: string; deleted: boolean }>
}

export async function getHyperoptLossFunctions(): Promise<{ default: string; options: string[] }> {
  const response = await fetch(buildApiUrl('/api/v1/hyperopt/loss-functions'))
  if (!response.ok) return throwApiError(response, 'Hyperopt loss functions unavailable')
  return response.json() as Promise<{ default: string; options: string[] }>
}

export async function getManualHyperoptWorkflow(): Promise<ManualHyperoptWorkflow> {
  const response = await fetchWorkflowEndpoint('/api/v1/hyperopt/manual-workflow', { method: 'GET' })
  if (!response.ok) return throwApiError(response, 'Hyperopt workflow status unavailable')
  return response.json() as Promise<ManualHyperoptWorkflow>
}

export async function startManualHyperoptWorkflow(
  payload: Record<string, unknown>,
): Promise<ManualHyperoptWorkflow> {
  const response = await fetchWorkflowEndpoint('/api/v1/hyperopt/manual-workflow/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) return throwApiError(response, 'Hyperopt workflow start rejected')
  return response.json() as Promise<ManualHyperoptWorkflow>
}

export async function stopManualHyperoptWorkflow(): Promise<ManualHyperoptWorkflow> {
  const response = await fetchWorkflowEndpoint('/api/v1/hyperopt/manual-workflow/stop', {
    method: 'POST',
  })
  if (!response.ok) return throwApiError(response, 'Hyperopt workflow stop rejected')
  return response.json() as Promise<ManualHyperoptWorkflow>
}

export async function getAutoHyperoptSchedule(): Promise<AutoHyperoptSchedule> {
  const response = await fetch(buildApiUrl('/api/v1/auto-hyperopt'))
  if (!response.ok) return throwApiError(response, 'Automatic Hyperopt schedule unavailable')
  return response.json() as Promise<AutoHyperoptSchedule>
}

export async function saveAutoHyperoptSchedule(schedule: {
  enabled: boolean
  weekdays: number[]
  time: string
  approvalMode: 'automatic' | 'manual'
  workers: number
  pairs: AutoHyperoptPair[]
}): Promise<AutoHyperoptSchedule> {
  const response = await fetch(buildApiUrl('/api/v1/auto-hyperopt'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(schedule),
  })
  if (!response.ok) return throwApiError(response, 'Automatic Hyperopt schedule update rejected')
  return response.json() as Promise<AutoHyperoptSchedule>
}

export async function getCandleCacheInventory(
  pair: string,
  timeframe: string,
): Promise<CandleCacheInventory> {
  const params = new URLSearchParams({ pair, timeframe })
  const response = await fetch(buildApiUrl(`/api/v1/hyperopt/data-cache?${params.toString()}`))
  if (!response.ok) return throwApiError(response, 'Cached candle inventory unavailable')
  return response.json() as Promise<CandleCacheInventory>
}

export async function clearCandleCache(
  pair: string,
  timeframe: string,
): Promise<{ pair: string; timeframe: string; removedRanges: number }> {
  const params = new URLSearchParams({ pair, timeframe })
  const response = await fetch(buildApiUrl(`/api/v1/hyperopt/data-cache?${params.toString()}`), {
    method: 'DELETE',
  })
  if (!response.ok) return throwApiError(response, 'Candle cache clear rejected')
  return response.json() as Promise<{ pair: string; timeframe: string; removedRanges: number }>
}

export async function downloadCandleDateRange(payload: {
  pair: string
  timeframe: string
  startDate: string
  endDate: string
}): Promise<{
  pair: string
  timeframe: string
  startDate: string
  endDate: string
  effectiveEnd: string
  candles: number
  from: string | null
  to: string | null
  cache: CandleCacheInventory
}> {
  const response = await fetch(buildApiUrl('/api/v1/hyperopt/data-download'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) return throwApiError(response, 'Historical candle download rejected')
  return response.json() as Promise<{
    pair: string
    timeframe: string
    startDate: string
    endDate: string
    effectiveEnd: string
    candles: number
    from: string | null
    to: string | null
    cache: CandleCacheInventory
  }>
}
const fallbackData = {
  account: {
    equity: '$184,260.48',
    exposure: '$32,420.00',
    netPnl: '$8,972.18',
    marginUsed: '31.4%',
    dailyRisk: '0.72%',
    drawdown: '4.10%',
  } satisfies AccountSummary,
  market: {
    instruments: [
      { pair: 'EUR/USD', bid: 1.0906, ask: 1.0908, spread: 0.0002, change: '+0.42%' },
      { pair: 'GBP/USD', bid: 1.2794, ask: 1.2797, spread: 0.0003, change: '+0.18%' },
      { pair: 'USD/JPY', bid: 148.68, ask: 148.72, spread: 0.04, change: '-0.27%' },
      { pair: 'AUD/USD', bid: 0.6648, ask: 0.6651, spread: 0.0003, change: '+0.32%' },
    ] satisfies WatchItem[],
    strategySignals: [
      { name: 'FX Trend Pulse', mode: 'Practice', status: 'Running', signal: 'Buy bias', quality: '84%' },
      { name: 'Breakout Guard', mode: 'Dry-run', status: 'Watching', signal: 'Neutral', quality: '76%' },
      { name: 'Carry Edge', mode: 'Backtest', status: 'Validated', signal: 'Short bias', quality: '91%' },
    ] satisfies StrategySignal[],
    alerts: [
      { title: 'Risk check passed', detail: 'Daily loss remains within policy threshold.' },
      { title: 'Session rollover', detail: 'London close overlap is active for EUR/USD.' },
      { title: 'Order validation', detail: 'Client order ID confirmed and idempotency check passed.' },
    ] satisfies AlertItem[],
  } satisfies MarketSummary,
  settings: {
    environment: 'Practice',
    broker: 'OANDA',
    database: 'SQLite',
    websocket: 'Connected',
  } satisfies AppSettings,
  strategies: [
    {
      id: 'fx-trend-pulse',
      name: 'FX Trend Pulse',
      mode: 'Practice',
      status: 'Running',
      signal: 'Buy bias',
      confidence: '84%',
      version: 'v2.8.1',
      warmup: '96 candles',
      lastCandle: 'M5 • 09:35',
      enabled: true,
    },
    {
      id: 'breakout-guard',
      name: 'Breakout Guard',
      mode: 'Dry-run',
      status: 'Watching',
      signal: 'Neutral',
      confidence: '76%',
      version: 'v1.4.9',
      warmup: '72 candles',
      lastCandle: 'M15 • 09:20',
      enabled: false,
    },
    {
      id: 'carry-edge',
      name: 'Carry Edge',
      mode: 'Backtest',
      status: 'Validated',
      signal: 'Short bias',
      confidence: '91%',
      version: 'v3.0.2',
      warmup: '120 candles',
      lastCandle: 'H1 • 08:00',
      enabled: true,
    },
  ],
  backtests: [
    {
      id: 'bt-2026-09-18-01',
      name: 'EUR/USD Multi-Session',
      pair: 'EUR/USD',
      timeframe: 'M15',
      status: 'Completed',
      result: '+4.61%',
      netProfit: '+$8,420.10',
      drawdown: '5.20%',
      trades: 62,
      updatedAt: '2026-09-18T09:42:00Z',
    },
    {
      id: 'bt-2026-09-18-02',
      name: 'GBP/JPY Volatility',
      pair: 'GBP/JPY',
      timeframe: 'H1',
      status: 'Running',
      result: 'Processing',
      netProfit: '+$2,960.40',
      drawdown: '3.10%',
      trades: 28,
      updatedAt: '2026-09-18T09:26:00Z',
    },
    {
      id: 'bt-2026-09-18-03',
      name: 'USD/CHF Carry Filter',
      pair: 'USD/CHF',
      timeframe: 'H4',
      status: 'Warning',
      result: '+1.08%',
      netProfit: '+$1,640.90',
      drawdown: '8.40%',
      trades: 17,
      updatedAt: '2026-09-18T08:42:00Z',
    },
  ],
}

export function buildApiUrl(path: string) {
  return `${API_BASE_URL}${path}`
}

function buildWorkflowApiUrlCandidates(path: string): string[] {
  const candidates = [buildApiUrl(path)]
  if (typeof window !== 'undefined') {
    const hostname = window.location.hostname || '127.0.0.1'
    const alternateOrigin = `${window.location.protocol}//${hostname}:8090`
    const alternateUrl = `${alternateOrigin}${path}`
    if (!candidates.includes(alternateUrl)) candidates.push(alternateUrl)
  }
  return candidates
}

async function fetchWorkflowEndpoint(path: string, init: RequestInit): Promise<Response> {
  let lastResponse: Response | null = null
  for (const url of buildWorkflowApiUrlCandidates(path)) {
    const response = await fetch(url, init)
    if (response.ok || response.status !== 404) return response
    lastResponse = response
  }
  return lastResponse ?? fetch(buildApiUrl(path), init)
}

export function createManualClientOrderId() {
  const cryptoApi = globalThis.crypto
  if (typeof cryptoApi?.randomUUID === 'function') {
    return `manual-ui-${cryptoApi.randomUUID()}`
  }

  if (typeof cryptoApi?.getRandomValues === 'function') {
    const values = cryptoApi.getRandomValues(new Uint32Array(4))
    const suffix = Array.from(values, (value) => value.toString(16).padStart(8, '0')).join('')
    return `manual-ui-${Date.now()}-${suffix}`
  }

  return `manual-ui-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

export function buildSocketUrl(path: string) {
  const base = WS_BASE_URL.replace(/^ws:/, 'ws:').replace(/^wss:/, 'wss:')
  return `${base}${path}`
}

async function safeFetchWithFallback<T>(path: string, fallbackKey: keyof typeof fallbackData): Promise<T> {
  try {
    const response = await fetch(buildApiUrl(path))
    if (!response.ok) {
      throw new Error('Backend unavailable')
    }
    return (await response.json()) as T
  } catch {
    return fallbackData[fallbackKey] as T
  }
}

export async function getAccountSummary(): Promise<AccountSummary> {
  const response = await fetch(buildApiUrl('/api/v1/account/summary'))
  if (!response.ok) throw new Error('Live account summary unavailable')
  return response.json() as Promise<AccountSummary>
}

export async function getServerMetrics(): Promise<ServerMetrics> {
  const response = await fetch(buildApiUrl('/api/v1/system/metrics'))
  if (!response.ok) throw new Error('Server metrics unavailable')
  return response.json() as Promise<ServerMetrics>
}

export async function getServerExecutionStatus(): Promise<ServerExecutionStatus> {
  const response = await fetch(buildApiUrl('/api/v1/system/execution-status'))
  if (!response.ok) throw new Error('Server execution status unavailable')
  return response.json() as Promise<ServerExecutionStatus>
}

export async function getMarketSummary(): Promise<MarketSummary> {
  const response = await fetch(buildApiUrl('/api/v1/markets/summary'))
  if (!response.ok) throw new Error('Live market data unavailable')
  return response.json() as Promise<MarketSummary>
}

export async function getMarketStatus(): Promise<MarketStatus> {
  const response = await fetch(buildApiUrl('/api/v1/markets/status'))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Market status unavailable: ${detail}`)
  }
  return response.json() as Promise<MarketStatus>
}

export async function getMarketQuote(pair: string): Promise<LiveQuote> {
  const response = await fetch(buildApiUrl(`/api/v1/markets/quote?pair=${encodeURIComponent(pair)}`))
  if (!response.ok) throw new Error('Live broker quote unavailable')
  return response.json() as Promise<LiveQuote>
}

export type GlobalSignalEmaBand = {
  pair: string
  timeframe: string
  points: Array<{
    time: string
    emaHigh: string | null
    emaLow: string | null
    emaClose: string | null
  }>
}

export async function getGlobalSignalEmaBand(
  pair: string,
  timeframe: string,
  count: number,
): Promise<GlobalSignalEmaBand> {
  const query = new URLSearchParams({ pair, timeframe, count: String(count) })
  const response = await fetch(buildApiUrl(`/api/v1/markets/global-signal-ema-band?${query}`))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Global Signal EMA band unavailable: ${detail}`)
  }
  return response.json() as Promise<GlobalSignalEmaBand>
}

export async function getRiskStopPreview(
  pair: string,
  side: 'BUY' | 'SELL',
): Promise<RiskStopPreview> {
  const query = new URLSearchParams({ pair, side })
  const response = await fetch(buildApiUrl(`/api/v1/account/risk/stop-preview?${query}`))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Risk preview unavailable: ${detail}`)
  }
  return response.json() as Promise<RiskStopPreview>
}

export async function getAutomaticTrailingPreview(
  pair: string,
  side: 'BUY' | 'SELL',
): Promise<AutomaticTrailingPreview> {
  const query = new URLSearchParams({ pair, side })
  const response = await fetch(buildApiUrl(`/api/v1/account/risk/trailing-preview?${query}`))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Automatic trailing preview unavailable: ${detail}`)
  }
  return response.json() as Promise<AutomaticTrailingPreview>
}

export async function getBrokerPositions(): Promise<BrokerPositions> {
  const response = await fetch(buildApiUrl('/api/v1/positions'))
  if (!response.ok) throw new Error('Broker positions unavailable')
  return response.json() as Promise<BrokerPositions>
}

export async function getTradePriceHistory(
  pair: string,
  openedAt: string,
  closedAt?: string,
): Promise<TradePriceHistory> {
  const params = new URLSearchParams({ pair, opened_at: openedAt })
  if (closedAt) params.set('closed_at', closedAt)
  const response = await fetch(buildApiUrl(`/api/v1/markets/trade-history?${params.toString()}`))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Trade price history unavailable: ${detail}`)
  }
  return response.json() as Promise<TradePriceHistory>
}

export async function getBrokerPendingOrders(): Promise<BrokerPendingOrder[]> {
  const response = await fetch(buildApiUrl('/api/v1/orders/pending'))
  if (!response.ok) throw new Error('Broker pending orders unavailable')
  return response.json() as Promise<BrokerPendingOrder[]>
}

export async function closeManualPosition(tradeId: string) {
  const response = await fetch(buildApiUrl(`/api/v1/positions/${encodeURIComponent(tradeId)}/close`), {
    method: 'POST',
  })
  if (!response.ok) {
    let detail = 'Position close rejected by broker'
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* keep default detail */ }
    throw new Error(detail)
  }
  return response.json() as Promise<{ status: string; tradeId: string; transactionId?: string; fillPrice?: string; environment?: string }>
}

export async function startTrailingRecovery(tradeId: string) {
  const response = await fetch(buildApiUrl(`/api/v1/positions/${encodeURIComponent(tradeId)}/trailing-recovery`), {
    method: 'POST',
  })
  if (!response.ok) {
    let detail = 'Trailing recovery could not be started'
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* keep default detail */ }
    throw new Error(detail)
  }
  return response.json() as Promise<TrailingRecoveryStatus & { tradeId: string }>
}

export async function modifyManualPosition(
  tradeId: string,
  prices: { stopLoss: string; takeProfit: string },
) {
  const response = await fetch(buildApiUrl(`/api/v1/positions/${encodeURIComponent(tradeId)}/modify`), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      stopLoss: prices.stopLoss || null,
      takeProfit: prices.takeProfit || null,
    }),
  })
  if (!response.ok) {
    let detail = 'Position modification rejected by broker'
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* keep default detail */ }
    throw new Error(detail)
  }
  return response.json() as Promise<{ status: string; tradeId: string; transactionId?: string }>
}

async function brokerAction<T>(path: string, payload: Record<string, string | null | undefined>): Promise<T> {
  const response = await fetch(buildApiUrl(path), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    let detail = 'OANDA rejected the risk control'
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(detail)
  }
  return response.json() as Promise<T>
}

export function applyBrokerRiskProtection(
  tradeId: string,
  payload: Partial<{ stopLoss: string; takeProfit: string }>,
) {
  return brokerAction<{ status: string; tradeId: string; transactionId?: string }>(
    `/api/v1/positions/${encodeURIComponent(tradeId)}/risk-protection`,
    payload,
  )
}

export function createAverageEntryOrder(
  tradeId: string,
  payload: { units: string; price: string; stopLoss?: string; takeProfit?: string },
) {
  return brokerAction<{ status: string; tradeId: string; orderId: string; transactionId?: string }>(
    `/api/v1/positions/${encodeURIComponent(tradeId)}/average-entry`,
    payload,
  )
}

export async function modifyPendingOrder(
  orderId: string,
  details: { price: string; units: string },
) {
  const response = await fetch(buildApiUrl(`/api/v1/orders/${encodeURIComponent(orderId)}/modify`), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(details),
  })
  if (!response.ok) {
    let detail = 'Pending order modification rejected by broker'
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* keep default detail */ }
    throw new Error(detail)
  }
  return response.json() as Promise<{ status: string; orderId: string; transactionId?: string }>
}

export async function cancelPendingOrder(orderId: string) {
  const response = await fetch(buildApiUrl(`/api/v1/orders/${encodeURIComponent(orderId)}`), {
    method: 'DELETE',
  })
  if (!response.ok) {
    let detail = 'Pending order cancellation rejected by broker'
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* keep default detail */ }
    throw new Error(detail)
  }
  return response.json() as Promise<{ status: string; orderId: string; transactionId?: string }>
}

export type OrderHistoryStatus = 'all' | 'open' | 'closed' | 'profitable' | 'losing' | 'filled' | 'pending' | 'cancelled' | 'rejected'
export type OrderHistory = {
  orders: Order[]
  total: number
  limit: number
  status: OrderHistoryStatus
  asOf: string
  historyDays: number
}

export async function getOrders(status: OrderHistoryStatus, limit: number): Promise<OrderHistory> {
  const params = new URLSearchParams({ status, limit: String(limit) })
  const response = await fetch(buildApiUrl(`/api/v1/orders?${params.toString()}`))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Live order history unavailable: ${detail}`)
  }
  return response.json() as Promise<OrderHistory>
}

export async function getOrdersChart(pair = 'EUR/USD', timeframe = 'M15', count = 500): Promise<ForexChartData> {
  const response = await fetch(buildApiUrl(`/api/v1/orders/chart?pair=${encodeURIComponent(pair)}&timeframe=${encodeURIComponent(timeframe)}&count=${count}`))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Chart data unavailable: ${detail}`)
  }
  return response.json() as Promise<ForexChartData>
}

export async function getRiskSummary(): Promise<RiskSummary> {
  const response = await fetch(buildApiUrl('/api/v1/account/risk'))
  if (!response.ok) throw new Error('Live account risk summary unavailable')
  return response.json() as Promise<RiskSummary>
}

export async function getPortfolioSummary(): Promise<PortfolioSummary> {
  const response = await fetch(buildApiUrl('/api/v1/account/portfolio-summary'))
  if (!response.ok) throw new Error('Live portfolio allocation unavailable')
  return response.json() as Promise<PortfolioSummary>
}

export async function getAccountPerformanceHistory(): Promise<AccountPerformanceHistory> {
  const response = await fetch(buildApiUrl('/api/v1/account/performance-history'))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Live account performance history unavailable: ${detail}`)
  }
  return response.json() as Promise<AccountPerformanceHistory>
}

export async function getPortfolioRiskConfig(): Promise<PortfolioRiskConfig> {
  const response = await fetch(buildApiUrl('/api/v1/account/risk/portfolio/config'))
  if (!response.ok) throw new Error('Portfolio risk configuration unavailable')
  return response.json() as Promise<PortfolioRiskConfig>
}
export async function savePortfolioRiskConfig(config: Partial<PortfolioRiskConfig>): Promise<PortfolioRiskConfig> {
  const response = await fetch(buildApiUrl('/api/v1/account/risk/portfolio/config'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(config) })
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail ?? 'Portfolio risk configuration rejected')
  return response.json() as Promise<PortfolioRiskConfig>
}
export async function getPortfolioRiskSummary(): Promise<PortfolioRiskSummary> {
  const response = await fetch(buildApiUrl('/api/v1/account/risk/portfolio'))
  if (!response.ok) throw new Error('Live portfolio risk unavailable')
  return response.json() as Promise<PortfolioRiskSummary>
}
export async function getAggregateStopRiskSummary(): Promise<AggregateStopRiskSummary> {
  const response = await fetch(buildApiUrl('/api/v1/account/risk/aggregate-stop-risk'))
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Aggregate stop risk unavailable: ${detail}`)
  }
  return response.json() as Promise<AggregateStopRiskSummary>
}
export async function getRiskConfig(pair = 'EUR/USD'): Promise<RiskConfig> {
  const response = await fetch(buildApiUrl(`/api/v1/account/risk/config?pair=${encodeURIComponent(pair)}`))
  if (!response.ok) throw new Error('Risk config unavailable')
  return response.json() as Promise<RiskConfig>
}

export async function getSupertrendAnalysis(
  pair: string,
  timeframe: string,
  count: number,
  supertrendTimeframe: RiskConfig['supertrendTimeframe'],
): Promise<SupertrendAnalysis> {
  const params = new URLSearchParams({
    pair,
    timeframe,
    count: String(count),
    supertrend_timeframe: supertrendTimeframe,
  })
  const response = await fetch(buildApiUrl(`/api/v1/account/risk/supertrend-filter?${params.toString()}`))
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Supertrend analysis is unavailable')
  }
  return response.json() as Promise<SupertrendAnalysis>
}

export async function saveRiskConfig(config: RiskConfig): Promise<RiskConfig> {
  const response = await fetch(buildApiUrl('/api/v1/account/risk/config'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(config) })
  if (!response.ok) throw new Error('Risk config rejected')
  return response.json() as Promise<RiskConfig>
}

export async function applyGlobalSignalToAllPairs(
  config: GlobalSignalApplyInput,
): Promise<GlobalSignalApplyResult> {
  const response = await fetch(buildApiUrl('/api/v1/account/risk/config/apply-global-signal'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string }
    throw new Error(body.detail ?? 'Global Signal settings could not be applied to all pairs.')
  }
  return response.json() as Promise<GlobalSignalApplyResult>
}

export async function getSettings(): Promise<AppSettings> {
  return safeFetchWithFallback<AppSettings>('/api/v1/settings', 'settings')
}

export async function getEmailNotificationSettings(): Promise<EmailNotificationSettings> {
  const response = await fetch(buildApiUrl('/api/v1/notifications/email'))
  if (!response.ok) throw new Error('Email notification settings are unavailable')
  return response.json() as Promise<EmailNotificationSettings>
}

export async function saveEmailNotificationSettings(
  settings: {
    enabled: boolean
    recipientEmail: string
    smtpUsername: string
    appPassword: string
    clearAppPassword?: boolean
    events: Record<EmailNotificationEvent, boolean>
  },
): Promise<EmailNotificationSettings> {
  const response = await fetch(buildApiUrl('/api/v1/notifications/email'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings),
  })
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Could not save email notifications: ${detail}`)
  }
  return response.json() as Promise<EmailNotificationSettings>
}

export type MarketCalendarDocument = {
  schemaVersion: number
  source: string
  generatedAt: string | null
  validFrom: string | null
  validUntil: string | null
  closuresTimezone: string
  weekly: Record<string, { timezone: string; days: string[]; open: string; close: string }>
  closures: Array<{ group: string; name: string; start: string; end: string }>
}
export type MarketCalendarSummary = {
  status: 'built_in' | 'active' | 'expiring' | 'expired'
  message: string
  source: string
  validFrom: string | null
  validUntil: string | null
  daysRemaining: number | null
  uploadedAt: string | null
  closureCount: number
  warnings: string[]
  calendar: MarketCalendarDocument | null
  validateOnly?: boolean
}

async function readCalendarError(response: Response): Promise<string[]> {
  try {
    const body = (await response.json()) as { detail?: string | { message?: string; issues?: string[] } }
    if (typeof body.detail === 'string') return [body.detail]
    if (body.detail?.issues?.length) return body.detail.issues
    if (body.detail?.message) return [body.detail.message]
  } catch { /* fall through to the status */ }
  return [`HTTP ${response.status}`]
}

export class MarketCalendarRequestError extends Error {
  issues: string[]
  constructor(issues: string[]) {
    super(issues.join('; '))
    this.issues = issues
  }
}

export async function getMarketCalendar(): Promise<MarketCalendarSummary> {
  const response = await fetch(buildApiUrl('/api/v1/markets/calendar'))
  if (!response.ok) throw new MarketCalendarRequestError(await readCalendarError(response))
  return response.json() as Promise<MarketCalendarSummary>
}

export async function submitMarketCalendar(content: string, validateOnly: boolean): Promise<MarketCalendarSummary> {
  const response = await fetch(buildApiUrl('/api/v1/markets/calendar'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, validateOnly }),
  })
  if (!response.ok) throw new MarketCalendarRequestError(await readCalendarError(response))
  return response.json() as Promise<MarketCalendarSummary>
}

export async function resetMarketCalendar(): Promise<MarketCalendarSummary> {
  const response = await fetch(buildApiUrl('/api/v1/markets/calendar'), { method: 'DELETE' })
  if (!response.ok) throw new MarketCalendarRequestError(await readCalendarError(response))
  return response.json() as Promise<MarketCalendarSummary>
}

export async function sendGmailSmtpTestEmail(settings: {
  recipientEmail: string
  smtpUsername: string
  appPassword: string
}): Promise<{ sent: boolean; message: string }> {
  const response = await fetch(buildApiUrl('/api/v1/notifications/email/test'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings),
  })
  if (!response.ok) {
    let detail = `HTTP ${response.status}`
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* status is enough */ }
    throw new Error(`Gmail SMTP test failed: ${detail}`)
  }
  return response.json() as Promise<{ sent: boolean; message: string }>
}

export type SetupStatus = {
  configured: boolean
  environment: 'practice' | 'live'
  executionMode: 'dry_run' | 'practice' | 'live'
  liveTradingApproved: boolean
  showPortfolioCockpit: boolean
  instruments: string[]
  pairTimeframes: Record<string, string>
  pairStrategies: Record<string, string>
  riskFraction: string
  accountIdConfigured: boolean
  tokenConfigured: boolean
  strategyFile?: string
  configFile?: string
}

export type SetupPayload = {
  token: string
  accountId: string
  accountTypeCode: '002' | '003' | 'PRACTICE' | ''
  accountConfirmed: boolean
  liveConfirmed: boolean
  environment: 'practice' | 'live'
  instruments: string[]
}

export type SetupInstrument = {
  name: string
  displayName: string
  baseCurrency?: string | null
  quoteCurrency?: string | null
  priority: 'high' | 'medium' | 'standard'
  volume?: number
}

export type SetupAccount = {
  accountId: string
  accountTypeCode: '002' | '003' | 'PRACTICE'
  accountType: 'CFD' | 'Spread Betting' | 'Practice / V20'
  tags: string[]
  summary: {
    alias?: string
    currency?: string
    balance?: string
    NAV?: string
    marginAvailable?: string
  } | null
  summaryAccessible: boolean
  instrumentCount?: number | null
}

export type SetupDiscovery = {
  environment: 'practice' | 'live'
  accounts: SetupAccount[]
  excludedAccountCount: number
}

export async function getSetupStatus(): Promise<SetupStatus> {
  const response = await fetch(buildApiUrl('/api/v1/setup/status'))
  if (!response.ok) throw new Error('Setup status unavailable')
  return response.json() as Promise<SetupStatus>
}

export async function setPortfolioCockpitVisibility(
  showPortfolioCockpit: boolean,
): Promise<{ showPortfolioCockpit: boolean }> {
  const response = await fetch(buildApiUrl('/api/v1/setup/dashboard'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ showPortfolioCockpit }),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Dashboard preference could not be saved')
  }
  return response.json() as Promise<{ showPortfolioCockpit: boolean }>
}

export async function getSetupInstruments(payload: {
  token?: string
  accountId?: string
  environment: 'practice' | 'live'
}): Promise<{ environment: 'practice' | 'live'; accountId: string; instruments: SetupInstrument[] }> {
  const params = new URLSearchParams({ environment: payload.environment })
  if (payload.token && payload.accountId) {
    params.set('token', payload.token)
    params.set('account_id', payload.accountId)
  }
  const response = await fetch(buildApiUrl(`/api/v1/setup/instruments?${params.toString()}`))
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Instrument list unavailable')
  }
  return response.json() as Promise<{ environment: 'practice' | 'live'; accountId: string; instruments: SetupInstrument[] }>
}

export async function discoverSetupAccounts(payload: {
  token: string
  environment: 'practice' | 'live'
}): Promise<SetupDiscovery> {
  const response = await fetch(buildApiUrl('/api/v1/setup/discover'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'OANDA account discovery failed')
  }
  return response.json() as Promise<SetupDiscovery>
}

export async function saveSetup(payload: SetupPayload): Promise<SetupStatus> {
  const response = await fetch(buildApiUrl('/api/v1/setup'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Setup was rejected')
  }
  return response.json() as Promise<SetupStatus>
}

export async function saveSetupInstruments(
  instruments: string[],
): Promise<{ environment: 'practice' | 'live'; instruments: string[] }> {
  const response = await fetch(buildApiUrl('/api/v1/setup/pairs'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ instruments }),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Trading pairs could not be saved')
  }
  return response.json() as Promise<{ environment: 'practice' | 'live'; instruments: string[] }>
}

export type RuntimeStatus = {
  state: 'running' | 'paused' | 'stopped'
  reloadPending: boolean
  message: string
  updatedAt?: string
}

export async function getRuntimeStatus(): Promise<RuntimeStatus> {
  const response = await fetch(buildApiUrl('/api/v1/setup/runtime'))
  if (!response.ok) throw new Error('Runtime status unavailable')
  return response.json() as Promise<RuntimeStatus>
}

export async function controlRuntime(action: 'reload' | 'resume' | 'pause' | 'stop'): Promise<RuntimeStatus> {
  const response = await fetch(buildApiUrl('/api/v1/setup/runtime'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Runtime action was rejected')
  }
  return response.json() as Promise<RuntimeStatus>
}

export type SystemdServiceStatus = {
  supported: boolean
  serviceName: string
  message?: string
  loadState?: string
  activeState?: string
  subState?: string
  unitFileState?: string
  logs: string[]
}

export type SystemdServiceAction =
  | 'daemon-reload'
  | 'start'
  | 'stop'
  | 'restart'
  | 'enable'
  | 'disable'
  | 'enable-now'
  | 'disable-now'

export async function getSystemdServiceStatus(): Promise<SystemdServiceStatus> {
  const response = await fetch(buildApiUrl('/api/v1/setup/service'))
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Systemd service status unavailable')
  }
  return response.json() as Promise<SystemdServiceStatus>
}

export async function controlSystemdService(
  action: SystemdServiceAction,
): Promise<{ action: SystemdServiceAction; serviceName: string; queued: boolean; message: string }> {
  const response = await fetch(buildApiUrl('/api/v1/setup/service'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Systemd service action was rejected')
  }
  return response.json() as Promise<{
    action: SystemdServiceAction
    serviceName: string
    queued: boolean
    message: string
  }>
}

export type SetupUpdateStatus = {
  supported: boolean
  repoRoot?: string
  message?: string
  branch?: string
  currentCommit?: string
  remoteCommit?: string
  remoteUrl?: string
  hasLocalChanges?: boolean
  localChanges?: string[]
  updateAvailable?: boolean
  commitsBehind?: number
  commitsAhead?: number
  applied?: boolean
  restartRequired?: boolean
}

export async function getSetupUpdateStatus(): Promise<SetupUpdateStatus> {
  const response = await fetch(buildApiUrl('/api/v1/setup/update'))
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Update status unavailable')
  }
  return response.json() as Promise<SetupUpdateStatus>
}

export async function controlSetupUpdate(action: 'check' | 'apply' | 'rollback' | 'restore-lockfile'): Promise<SetupUpdateStatus> {
  const response = await fetch(buildApiUrl('/api/v1/setup/update'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Update operation was rejected')
  }
  return response.json() as Promise<SetupUpdateStatus>
}

export async function uploadSetupFile(fileKind: 'config' | 'strategy', file: File): Promise<{ uploaded: boolean; reloadRequired: boolean; strategyNames?: string[]; autoExecutionStopped?: boolean; liveTradingApprovalRevoked?: boolean }> {
  const content = await file.text()
  const response = await fetch(buildApiUrl(`/api/v1/setup/files/${fileKind}`), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, fileName: file.name }),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? `${fileKind} upload was rejected`)
  }
  return response.json() as Promise<{ uploaded: boolean; reloadRequired: boolean; strategyNames?: string[]; autoExecutionStopped?: boolean; liveTradingApprovalRevoked?: boolean }>
}

export function getSetupHyperoptBackupUrl(): string {
  return buildApiUrl('/api/v1/setup/hyperopt-backup')
}

export async function restoreSetupHyperoptBackup(file: File): Promise<{
  restored: boolean
  restoredEntries: number
  skippedMissingStrategies: number
  skippedDuplicates: number
  activeScopesRequiringApproval: string[]
  reloadRequired: boolean
  autoExecutionStopped: boolean
}> {
  const content = await file.text()
  const response = await fetch(buildApiUrl('/api/v1/setup/hyperopt-backup'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, fileName: file.name }),
  })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Hyperopt backup restore was rejected')
  }
  return response.json() as Promise<{
    restored: boolean
    restoredEntries: number
    skippedMissingStrategies: number
    skippedDuplicates: number
    activeScopesRequiringApproval: string[]
    reloadRequired: boolean
    autoExecutionStopped: boolean
  }>
}

export async function clearHyperoptDatabase(): Promise<{
  cleared: boolean
  reportsDeleted: number
  historyEntriesDeleted: number
}> {
  const confirmation = encodeURIComponent('DELETE_ALL_HYPEROPT_RESULTS')
  const response = await fetch(
    buildApiUrl(`/api/v1/setup/hyperopt-backup?confirmation=${confirmation}`),
    { method: 'DELETE' },
  )
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail ?? 'Hyperopt database clear was rejected')
  }
  return response.json() as Promise<{
    cleared: boolean
    reportsDeleted: number
    historyEntriesDeleted: number
  }>
}

export type StrategyOption = { name: string; fileName: string; builtin: boolean }

export async function getAvailableStrategies(): Promise<StrategyOption[]> {
  const response = await fetch(buildApiUrl('/api/v1/strategies/available'))
  if (!response.ok) throw new Error('Strategy catalog unavailable')
  return response.json() as Promise<StrategyOption[]>
}

export function getSetupFileUrl(fileKind: 'config' | 'strategy', strategyName?: string): string {
  const query = strategyName ? `?strategy_name=${encodeURIComponent(strategyName)}` : ''
  return buildApiUrl(`/api/v1/setup/files/${fileKind}${query}`)
}

export async function getStrategySummary(): Promise<Array<{
  id: string
  name: string
  mode: 'Dry-run' | 'Practice' | 'Live' | 'Backtest'
  status: string
  signal: string
  confidence: string
  version: string
  warmup: string
  lastCandle: string
  enabled: boolean
}>> {
  return safeFetchWithFallback<Array<{
    id: string
    name: string
    mode: 'Dry-run' | 'Practice' | 'Live' | 'Backtest'
    status: string
    signal: string
    confidence: string
    version: string
    warmup: string
    lastCandle: string
    enabled: boolean
  }>>('/api/v1/strategies', 'strategies')
}

export async function getBacktestSummary(): Promise<Array<{
  id: string
  name: string
  pair: string
  timeframe: string
  strategy?: string
  status: 'Running' | 'Completed' | 'Warning'
  result: string
  netProfit: string
  drawdown: string
  trades: number
  updatedAt: string
}>> {
  return safeFetchWithFallback<Array<{
    id: string
    name: string
    pair: string
    timeframe: string
    strategy?: string
    status: 'Running' | 'Completed' | 'Warning'
    result: string
    netProfit: string
    drawdown: string
    trades: number
    updatedAt: string
  }>>('/api/v1/backtests', 'backtests')
}

export async function getStrategyReview(pair: string, timeframe: string, strategyClass: string): Promise<StrategyReview> {
  const params = new URLSearchParams({ pair, timeframe, strategy_class: strategyClass })
  const response = await fetch(buildApiUrl(`/api/v1/strategy/review?${params.toString()}`))
  if (!response.ok) return throwApiError(response, 'Strategy approval status unavailable')
  return response.json() as Promise<StrategyReview>
}

export async function saveStrategyReview(review: { status: 'approved' | 'rejected'; pair: string; timeframe: string; strategyClass: string; requireOptimization: true; notes: string; dataRevision?: string }): Promise<StrategyReview> {
  const response = await fetch(buildApiUrl('/api/v1/strategy/review'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(review),
  })
  if (!response.ok) return throwApiError(response, 'Strategy approval update rejected')
  return response.json() as Promise<StrategyReview>
}

export async function getBacktestJob(jobId: string): Promise<BacktestRunResult> {
  const response = await fetch(buildApiUrl(`/api/v1/backtests/${jobId}`))
  if (!response.ok) return throwApiError(response, 'Backtest job unavailable')
  return response.json() as Promise<BacktestRunResult>
}

export async function runBacktest(payload: { pair: string; timeframe: string; strategyClass: string; steps: number; historyMode?: 'candles' | 'days' | 'date_range'; historyValue?: number; startDate?: string; endDate?: string; spread?: string; slippage?: string; financingRatePerDayPercent?: string; commissionRatePercent?: string; positionSizeMode?: 'risk' | 'units' | 'account_amount'; positionSize?: string | null; stopLossMode?: 'pips' | 'percent' | 'money'; stopLossValue?: string; mtfFilter?: MtfFilterSettings }): Promise<BacktestRunResult> {
  const response = await fetch(buildApiUrl('/api/v1/backtests/run'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...payload, trackProgress: true }),
  })
  if (!response.ok) return throwApiError(response, 'Backtest request rejected')
  return response.json() as Promise<BacktestRunResult>
}
export async function submitMarketOrder(
  order: {
    symbol: string
    side: 'BUY' | 'SELL'
    volume: number | string
    stopLoss?: string
    takeProfit?: string
    units?: number | string
    clientOrderId?: string
    riskPercent?: number
  },
) {
  const payload = {
    ...order,
    units: order.units ?? order.volume,
    clientOrderId: order.clientOrderId ?? `ui-${Date.now()}`,
    stopLoss: order.stopLoss,
    takeProfit: order.takeProfit,
  }

  const response = await fetch(buildApiUrl('/api/v1/orders/market'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })

  if (!response.ok) {
    let detail = 'Order submission rejected by backend'
    try {
      const errorPayload = await response.json() as { detail?: string }
      detail = errorPayload.detail ?? detail
    } catch {
      // keep default detail if backend returned a non-JSON error body
    }
    throw new Error(detail)
  }

  return response.json() as Promise<{ status: string; symbol: string; side: string; volume: string; orderId?: string; transactionId?: string; fillPrice?: string | null; environment?: string; executionMode?: string; reason?: string | null; cancelReason?: string | null }>
}

export async function submitLimitOrder(
  order: {
    symbol: string
    side: 'BUY' | 'SELL'
    units: number | string
    price: string
    stopLoss?: string
    takeProfit?: string
    clientOrderId?: string
  },
) {
  const response = await fetch(buildApiUrl('/api/v1/orders/limit'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      ...order,
      clientOrderId: order.clientOrderId ?? createManualClientOrderId(),
    }),
  })
  if (!response.ok) {
    let detail = 'Limit order submission rejected by backend'
    try { detail = ((await response.json()) as { detail?: string }).detail ?? detail } catch { /* keep default detail */ }
    throw new Error(detail)
  }
  return response.json() as Promise<{ status: string; symbol: string; side: string; volume: string; orderId?: string; transactionId?: string; price?: string; environment?: string }>
}

export { fallbackData }
