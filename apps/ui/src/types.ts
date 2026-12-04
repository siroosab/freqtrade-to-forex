export type ExecutionMode = 'Dry-run' | 'Practice' | 'Live' | 'Backtest'

export type Metric = {
  label: string
  value: string
  delta: string
  tone: 'positive' | 'negative' | 'neutral'
}

export type WatchItem = {
  pair: string
  bid: number
  ask: number
  spread: number
  change?: string
}

export type Position = {
  symbol: string
  side: 'Long' | 'Short'
  units: string
  entry: string
  stop: string
  tp: string
  pnl: string
}

export type StrategySignal = {
  name: string
  mode: ExecutionMode
  status: string
  signal: string
  quality: string
}

export type AlertItem = {
  title: string
  detail: string
}

export type AccountSummary = {
  equity: string
  netPnl: string
  realizedPnl?: string
  marginUsed: string
  balance?: string
  marginAvailable?: string
  marginUsedPercent?: string
  marginLevel?: string | null
  accountCurrency?: string
  exposure?: string
  dailyRisk?: string | null
  drawdown?: string | null
}

export type MarketSummary = {
  instruments: WatchItem[]
  strategySignals: StrategySignal[]
  alerts: AlertItem[]
}

export type Order = {
  id: string
  symbol: string
  side: 'BUY' | 'SELL'
  volume: string
  status: 'Open' | 'Closed' | 'Filled' | 'Pending' | 'Cancelled' | 'Rejected'
  createdAt: string | null
  risk: string
  pnl: string | null
  pnlCurrency: string
  source: 'trade' | 'order' | 'transaction'
  transactionId?: string
  reason?: string | null
  entrySignalSource?: string | null
  entrySignalTimeframe?: string | null
}

export type RiskSummary = {
  dailyLoss: string
  maxExposure: string
  marginLevel: string
  killSwitch: boolean
  exposureByPair: Array<{ pair: string; value: string }>
  maxOpenTrades?: number
  openTrades?: number
  dailyLossPercent?: number
  dailyLossLimitPercent?: number
  drawdownPercent?: number
  maxDrawdownPercent?: number
  marginUsedPercent?: number
  maxMarginUsagePercent?: number
  stopped?: boolean
  stopReason?: string | null
  violations?: string[]
  updatedAt?: string
}

export type PortfolioSummary = {
  accountCurrency: string
  marginUsed: string
  marginLevel: string | null
  exposureByPair: Array<{
    pair: string
    value: string
    unrealizedPL: string
    units: string
  }>
}

export type AccountPerformancePoint = {
  realizedPnl: string
  finance: string
  netProfit: string
  cumulativeFinance?: string
}

export type AccountPerformanceHistory = {
  accountCurrency: string
  startDate: string
  asOf: string
  daily: Array<AccountPerformancePoint & { date: string }>
  hourly: Array<AccountPerformancePoint & { time: string }>
}

export type AppSettings = {
  environment: 'Development' | 'Practice' | 'Live'
  broker: 'OANDA' | 'Simulation'
  database: 'SQLite' | 'PostgreSQL'
  websocket: 'Connected' | 'Reconnect'
}

export type StrategySummary = {
  id: string
  name: string
  mode: ExecutionMode
  status: string
  signal: string
  confidence: string
  version: string
  warmup: string
  lastCandle: string
  enabled: boolean
}

export type BacktestRun = {
  id: string
  name: string
  pair: string
  timeframe: string
  status: 'Running' | 'Completed' | 'Warning'
  result: string
  netProfit: string
  drawdown: string
  trades: number
  updatedAt: string
}
