import { create } from 'zustand'
import { persist, createJSONStorage } from 'zustand/middleware'

type ExecutionMode = 'Dry-run' | 'Practice' | 'Live' | 'Backtest'
type UserRole = 'viewer' | 'operator' | 'admin'
type AlertLevel = 'info' | 'warning' | 'critical'
export type UiColorPalette = 'ocean' | 'forest' | 'violet'
export type UiColorMode = 'dark' | 'light'

type UiAlert = {
  id: string
  title: string
  detail: string
  level: AlertLevel
  time: string
}

type MarketFeed = {
  instruments: Array<{ pair: string; bid: number; ask: number; spread: number; change: string }>
  strategySignals: Array<{ name: string; mode: ExecutionMode; status: string; signal: string; quality: string }>
  alerts: Array<{ title: string; detail: string }>
}

type AccountFeed = {
  equity: string
  exposure: string
  netPnl: string
  marginUsed: string
  dailyRisk: string
  drawdown: string
}

type OrdersFeed = Array<{
  id: string
  symbol: string
  side: 'BUY' | 'SELL'
  volume: string
  status: 'Pending' | 'Filled' | 'Cancelled' | 'Rejected'
  createdAt: string
  risk: string
}>

const DEFAULT_INSTRUMENTS: string[] = []

const normalizeInstrumentValue = (value: string) => {
  const cleaned = String(value ?? '').trim().toUpperCase()
  if (!cleaned) return null
  return cleaned.includes('/') ? cleaned : cleaned.replace(/_/g, '/')
}

const normalizeInstrumentList = (items: string[]) => {
  const picked = new Set<string>()
  for (const item of items) {
    const normalized = normalizeInstrumentValue(item)
    if (normalized) picked.add(normalized)
  }
  return Array.from(picked)
}

type UiState = {
  connectionState: 'online' | 'reconnecting' | 'offline'
  userRole: UserRole
  alerts: UiAlert[]
  marketFeed: MarketFeed | null
  accountFeed: AccountFeed | null
  ordersFeed: OrdersFeed | null
  selectedInstruments: string[]
  colorPalette: UiColorPalette
  colorMode: UiColorMode
  setConnectionState: (state: UiState['connectionState']) => void
  setUserRole: (role: UserRole) => void
  setColorPalette: (palette: UiColorPalette) => void
  setColorMode: (mode: UiColorMode) => void
  addAlert: (alert: Omit<UiAlert, 'id' | 'time'>) => void
  setMarketFeed: (snapshot: MarketFeed) => void
  setAccountFeed: (snapshot: AccountFeed) => void
  setOrdersFeed: (snapshot: OrdersFeed) => void
  setSelectedInstruments: (instruments: string[]) => void
  addSelectedInstrument: (instrument: string) => void
  removeSelectedInstrument: (instrument: string) => void
}

const safeStorage = {
  getItem: (name: string) => {
    try {
      return typeof window !== 'undefined' ? window.localStorage.getItem(name) : null
    } catch {
      return null
    }
  },
  setItem: (name: string, value: string) => {
    try {
      if (typeof window !== 'undefined') {
        window.localStorage.setItem(name, value)
      }
    } catch {
      // Storage is unavailable or blocked; fail safely without exposing secrets.
    }
  },
  removeItem: (name: string) => {
    try {
      if (typeof window !== 'undefined') {
        window.localStorage.removeItem(name)
      }
    } catch {
      // Ignore storage errors silently.
    }
  },
}

export const useUiStore = create<UiState>()(
  persist(
    (set) => ({
      connectionState: 'online',
      userRole: 'viewer',
      alerts: [
        {
          id: 'system-ready',
          title: 'System ready',
          detail: 'Environment is reporting healthy status and live monitoring is active.',
          level: 'info',
          time: new Date().toISOString(),
        },
      ],
      marketFeed: null,
      accountFeed: null,
      ordersFeed: null,
      selectedInstruments: DEFAULT_INSTRUMENTS,
      colorPalette: 'ocean',
      colorMode: 'dark',
      setConnectionState: (state) => set({ connectionState: state }),
      setUserRole: (role) => set({ userRole: role }),
      setColorPalette: (palette) => set({ colorPalette: palette }),
      setColorMode: (mode) => set({ colorMode: mode }),
      addAlert: (alert) =>
        set((state) => ({
          alerts: [{ id: `${alert.title}-${Date.now()}`, time: new Date().toISOString(), ...alert }, ...state.alerts].slice(0, 8),
        })),
      setMarketFeed: (snapshot) => set({ marketFeed: snapshot }),
      setAccountFeed: (snapshot) => set({ accountFeed: snapshot }),
      setOrdersFeed: (snapshot) => set({ ordersFeed: snapshot }),
      setSelectedInstruments: (instruments) => set({ selectedInstruments: normalizeInstrumentList(instruments) }),
      addSelectedInstrument: (instrument) =>
        set((state) => {
          const normalized = normalizeInstrumentValue(instrument)
          if (!normalized || state.selectedInstruments.includes(normalized)) return state
          return { selectedInstruments: [...state.selectedInstruments, normalized] }
        }),
      removeSelectedInstrument: (instrument) =>
        set((state) => {
          const normalized = normalizeInstrumentValue(instrument)
          if (!normalized) return state
          return { selectedInstruments: state.selectedInstruments.filter((item) => item !== normalized) }
        }),
    }),
    {
      name: 'fx-control-ui-preferences',
      storage: createJSONStorage(() => safeStorage),
      partialize: (state) => ({
        selectedInstruments: state.selectedInstruments,
        colorPalette: state.colorPalette,
        colorMode: state.colorMode,
      }),
      version: 1,
    },
  ),
)
