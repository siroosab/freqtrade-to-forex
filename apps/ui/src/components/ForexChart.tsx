import { useId, useMemo, useRef, useState } from 'react'
import type {
  AutoSideOptimizationProgress,
  AutoSideOptimizationResult,
  AutoSideThresholdKey,
  AutoSideThresholds,
} from '../utils/autoSideCalculator'

const MAX_ZOOM_LEVEL = 9

type ChartCandle = { time: string; open: number; high: number; low: number; close: number; volume?: number; complete?: boolean }
type ChartSignalType = 'entry_long' | 'entry_short' | 'exit_long' | 'exit_short'
type ChartSignal = {
  time: string
  signalTime?: string
  side: 'BUY' | 'SELL'
  price: number
  sourceTimeframe: string
  signalType: ChartSignalType
  repeat?: boolean
}
type ChartTrade = { time?: string; createdAt?: string; side: 'BUY' | 'SELL'; price?: number; pnl?: string; source?: string; markerType: 'entry' | 'exit' }
type ChartApprovalZone = {
  side: 'LONG' | 'SHORT'
  startTime: string
  endTime: string
}
type ChartNeutralZone = {
  side: 'NEUTRAL'
  startTime: string
  endTime: string
}
export type StrategyChartIndicator = { panel: 'overlay' | 'lower'; values: Array<number | null> }
export type PriceGuide = { id: string; label: string; value: number; color: string }
export type VolatilityPosition = {
  time: string
  dailyPositionPercent: number | null
  hourlyPositionPercent: number | null
  dailyTrendState: 'UP' | 'DOWN' | 'NEUTRAL'
  dailyTrendScore: number | null
  hourlyTrendState: 'UP' | 'DOWN' | 'NEUTRAL'
  hourlyTrendScore: number | null
}

export type ForexChartData = {
  pair: string
  timeframe: string
  approvedTimeframe: string
  approvedStrategy: string
  candles: ChartCandle[]
  signals: ChartSignal[]
  trades: ChartTrade[]
  indicators: { ema: number[]; strategy?: Record<string, StrategyChartIndicator> }
}

class ChartIndicatorSet {
  static ema(values: number[], period: number) {
    if (!values.length) return []
    const multiplier = 2 / (period + 1)
    const output = [values[0]]
    for (let index = 1; index < values.length; index += 1) {
      output.push((values[index] - output[index - 1]) * multiplier + output[index - 1])
    }
    return output
  }
}

const STRATEGY_INDICATOR_COLORS = ['#22d3ee', '#f472b6', '#a3e635', '#fb923c', '#818cf8', '#2dd4bf', '#e879f9']

function indicatorPath(
  values: Array<number | null>,
  startIndex: number,
  scaleX: (index: number) => number,
  scaleY: (value: number) => number,
) {
  let path = ''
  let segmentOpen = false
  values.forEach((value, offset) => {
    if (value === null || !Number.isFinite(value)) {
      segmentOpen = false
      return
    }
    path += `${segmentOpen ? 'L' : 'M'}${scaleX(startIndex + offset)},${scaleY(value)} `
    segmentOpen = true
  })
  return path
}

export function ForexChart({
  data,
  onPriceSelect,
  selectedIndicators = [],
  large = false,
  priceGuides = [],
  approvalZones = [],
  dailyPermissionZones = [],
  dailyNeutralZones = [],
  hourlyPermissionZones = [],
  autoSideThresholds,
  autoSidePositions,
  volatilityPositionHistory,
  onAutoSideThresholdChange,
  onAutoSideCalculate,
  onAutoSideApplySuggestion,
  autoSideSuggestionApplied = false,
  autoSideCalculation,
  activePriceGuide,
  onPriceGuideChange,
  height: chartHeight,
}: {
  data: ForexChartData
  onPriceSelect?: (price: number) => void
  selectedIndicators?: string[]
  large?: boolean
  priceGuides?: PriceGuide[]
  approvalZones?: ChartApprovalZone[]
  dailyPermissionZones?: ChartApprovalZone[]
  dailyNeutralZones?: ChartNeutralZone[]
  hourlyPermissionZones?: ChartApprovalZone[]
  autoSideThresholds?: AutoSideThresholds
  autoSidePositions?: {
    daily: number | null
    hourly: number | null
    approvedSide: 'LONG' | 'SHORT' | null
    dailyNeutral?: boolean
    hourlyNeutral?: boolean
  }
  volatilityPositionHistory?: VolatilityPosition[]
  onAutoSideThresholdChange?: (key: AutoSideThresholdKey, threshold: number) => void
  onAutoSideCalculate?: () => void
  onAutoSideApplySuggestion?: () => void
  autoSideSuggestionApplied?: boolean
  autoSideCalculation?: {
    isPending: boolean
    result?: AutoSideOptimizationResult
    roundTripSpreadPercent?: number
    error?: string
    progress?: AutoSideOptimizationProgress
  }
  activePriceGuide?: string
  onPriceGuideChange?: (id: string, price: number) => void
  height?: number
}) {
  const width = 960
  const height = chartHeight ?? (large ? 520 : 390)
  const padding = 28
  const plotRight = width - 78
  const plotWidth = plotRight - padding
  const [visible, setVisible] = useState({ candles: true, close: false, ema20: false, ema50: false, ema100: false, buy: false, sell: false, exitLong: false, exitShort: false, trades: false })
  const autoSideControlId = useId()
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null)
  const [zoomLevel, setZoomLevel] = useState(0)
  const [panOffset, setPanOffset] = useState(0)
  const [isPanning, setIsPanning] = useState(false)
  const [panelHeights, setPanelHeights] = useState<Record<string, number>>({})
  const [collapsedPanels, setCollapsedPanels] = useState<Record<string, boolean>>({})
  const dataKey = `${data.pair}:${data.timeframe}`
  const [reference, setReference] = useState(() => ({
    key: dataKey,
    price: data.candles[Math.floor(data.candles.length / 2)]?.close ?? data.candles[0]?.close ?? 1,
  }))
  const isReferenceDragging = useRef(false)
  const activeGuideDragging = useRef<string | null>(null)
  const panStart = useRef<{ pointerId: number; x: number; offset: number; moved: boolean } | null>(null)
  const panelResizeStart = useRef<{ name: string; pointerId: number; y: number; height: number } | null>(null)
  const suppressClick = useRef(false)
  const visibleReferencePrice = reference.key === dataKey
    ? reference.price
    : data.candles[Math.floor(data.candles.length / 2)]?.close ?? data.candles[0]?.close ?? 1
  const visibleCount = Math.max(1, Math.ceil(data.candles.length / (1.5 ** zoomLevel)))
  const maxPanOffset = Math.max(0, data.candles.length - visibleCount)
  const visibleStartIndex = Math.max(0, data.candles.length - visibleCount - Math.min(panOffset, maxPanOffset))
  const visibleEndIndex = Math.max(visibleStartIndex, Math.min(data.candles.length - 1, visibleStartIndex + visibleCount - 1))
  const chart = useMemo(() => {
    const closes = data.candles.map((candle) => candle.close)
    const visibleCandles = data.candles.slice(visibleStartIndex, visibleEndIndex + 1)
    const values = visibleCandles.flatMap((candle) => [candle.high, candle.low])
    const ema20 = data.indicators.ema.length === closes.length ? data.indicators.ema : ChartIndicatorSet.ema(closes, 20)
    const ema50 = ChartIndicatorSet.ema(closes, 50)
    const ema100 = ChartIndicatorSet.ema(closes, 100)
    const selectedSeries = selectedIndicators
      .map((name) => ({ name, ...data.indicators.strategy?.[name] }))
      .filter((indicator): indicator is { name: string; panel: 'overlay' | 'lower'; values: Array<number | null> } => Boolean(indicator.panel && indicator.values))
    const overlaySeries = selectedSeries.filter((indicator) => indicator.panel === 'overlay')
    const lowerSeries = selectedSeries.filter((indicator) => indicator.panel === 'lower')
    const scaleX = (index: number) => padding + ((index - visibleStartIndex) / Math.max(visibleEndIndex - visibleStartIndex, 1)) * plotWidth
    const startTime = Date.parse(visibleCandles[0]?.time ?? '')
    const endTime = Date.parse(visibleCandles[visibleCandles.length - 1]?.time ?? '')
    const visibleSignals = data.signals.filter((signal) => {
      const time = Date.parse(signal.time)
      return time >= startTime && time <= endTime
    })
    const visibleTrades = data.trades.filter((trade) => {
      const time = Date.parse(trade.time ?? trade.createdAt ?? '')
      return time >= startTime && time <= endTime
    })
    const visibleEntrySignals = visibleSignals.filter((signal) => {
      return signal.signalType === 'entry_long'
        ? visible.buy
        : signal.signalType === 'entry_short' && visible.sell
    })
    const visibleExitSignals = visibleSignals.filter((signal) => {
      return signal.signalType === 'exit_long'
        ? visible.exitLong
        : signal.signalType === 'exit_short' && visible.exitShort
    })
    const allPrices = [
      ...values,
      ...(visible.ema20 ? ema20.slice(visibleStartIndex, visibleEndIndex + 1) : []),
      ...(visible.ema50 ? ema50.slice(visibleStartIndex, visibleEndIndex + 1) : []),
      ...(visible.ema100 ? ema100.slice(visibleStartIndex, visibleEndIndex + 1) : []),
      ...overlaySeries.flatMap((indicator) => indicator.values.slice(visibleStartIndex, visibleEndIndex + 1).filter((value): value is number => value !== null && Number.isFinite(value))),
      ...visibleEntrySignals.map((signal) => signal.price),
      ...visibleExitSignals.map((signal) => signal.price),
      ...(visible.trades ? visibleTrades.map((trade) => trade.price).filter((price): price is number => typeof price === 'number') : []),
    ]
    const min = Math.min(...allPrices)
    const max = Math.max(...allPrices)
    const scaleY = (value: number) => height - padding - ((value - min) / Math.max(max - min, 0.00001)) * (height - padding * 2)
    const priceAtY = (y: number) => max - ((y - padding) / (height - padding * 2)) * (max - min)
    const percentageTicks = Array.from({ length: 7 }, (_, index) => {
      const y = padding + (index / 6) * (height - padding * 2)
      return { y, percent: ((priceAtY(y) / visibleReferencePrice) - 1) * 100 }
    })
    const line = (points: number[], startIndex = 0) => points.map((value, index) => `${scaleX(index + startIndex)},${scaleY(value)}`).join(' ')
    const nearestCandleIndex = (time: string) => {
      const target = Date.parse(time)
      if (!Number.isFinite(target) || !data.candles.length) return -1
      const first = Date.parse(data.candles[0].time)
      const last = Date.parse(data.candles[data.candles.length - 1].time)
      if (target < first || target > last) return -1
      let nearestIndex = 0
      let nearestDistance = Number.POSITIVE_INFINITY
      data.candles.forEach((candle, index) => {
        const distance = Math.abs(Date.parse(candle.time) - target)
        if (distance < nearestDistance) {
          nearestIndex = index
          nearestDistance = distance
        }
      })
      return nearestIndex
    }
    const signalMarkers = visibleSignals.map((signal) => {
      const index = data.candles.findIndex((candle) => candle.time === signal.time)
      return index < 0 ? null : { ...signal, x: scaleX(index), y: scaleY(signal.price) }
    }).filter(Boolean) as Array<ChartSignal & { x: number; y: number }>
    const tradeMarkers = data.trades.map((trade) => {
      const time = trade.time ?? trade.createdAt
      if (!time || (trade.side !== 'BUY' && trade.side !== 'SELL')) return null
      const index = nearestCandleIndex(time)
      if (index < visibleStartIndex || index > visibleEndIndex) return null
      return { ...trade, x: scaleX(index), y: scaleY(trade.price ?? data.candles[index].close) }
    }).filter(Boolean) as Array<ChartTrade & { x: number; y: number }>
    const candleWidth = Math.max(3, Math.min(16, plotWidth / Math.max(visibleCount, 1) * 0.74))
    const lowerPanels = lowerSeries.flatMap((indicator, panelIndex) => {
      const values = indicator.values.slice(visibleStartIndex, visibleEndIndex + 1)
      const finite = values.filter((value): value is number => value !== null && Number.isFinite(value))
      if (!finite.length) return []
      const isRsi = /^rsi(?:_|$)/i.test(indicator.name)
      const dataMin = Math.min(...finite)
      const dataMax = Math.max(...finite)
      const panelPadding = Math.max((dataMax - dataMin) * 0.12, Math.abs(dataMax) * 0.00001, 0.000001)
      const panelMin = isRsi ? 0 : dataMin - panelPadding
      const panelMax = isRsi ? 100 : dataMax + panelPadding
      const scalePanelY = (value: number) => 104 - ((value - panelMin) / Math.max(panelMax - panelMin, 0.000001)) * 80
      const path = indicatorPath(values, visibleStartIndex, scaleX, scalePanelY)
      const selectedIndex = selectedIndicators.indexOf(indicator.name)
      return [{
        name: indicator.name,
        color: STRATEGY_INDICATOR_COLORS[(selectedIndex < 0 ? panelIndex : selectedIndex) % STRATEGY_INDICATOR_COLORS.length],
        path,
        scalePanelY,
        isRsi,
      }]
    })
    return { line, ema20, ema50, ema100, signalMarkers, tradeMarkers, scaleX, scaleY, priceAtY, percentageTicks, min, max, candleWidth, overlaySeries, lowerPanels, nearestCandleIndex }
  }, [data, height, plotWidth, selectedIndicators, visible, visibleCount, visibleEndIndex, visibleReferencePrice, visibleStartIndex])

  const hoveredCandle = hoveredIndex === null ? null : data.candles[hoveredIndex]
  const hoveredVolatilityPosition = useMemo(() => {
    if (!hoveredCandle || !volatilityPositionHistory?.length) return null
    const candleTime = Date.parse(hoveredCandle.time)
    if (!Number.isFinite(candleTime)) return null
    let low = 0
    let high = volatilityPositionHistory.length
    while (low < high) {
      const middle = Math.floor((low + high) / 2)
      if (Date.parse(volatilityPositionHistory[middle].time) <= candleTime) low = middle + 1
      else high = middle
    }
    return low ? volatilityPositionHistory[low - 1] : null
  }, [hoveredCandle, volatilityPositionHistory])
  const hoveredSignal = hoveredCandle ? data.signals.find((signal) => signal.time === hoveredCandle.time) : undefined
  const hoveredIndicatorValues = hoveredIndex === null
    ? []
    : selectedIndicators.flatMap((name) => {
      const value = data.indicators.strategy?.[name]?.values[hoveredIndex]
      const colorIndex = selectedIndicators.indexOf(name)
      return [{ name, value, color: STRATEGY_INDICATOR_COLORS[colorIndex % STRATEGY_INDICATOR_COLORS.length] }]
    })
  const formatValue = (value: number | null | undefined) => (
    value === null || value === undefined || !Number.isFinite(value)
      ? '—'
      : new Intl.NumberFormat(undefined, { maximumSignificantDigits: 7 }).format(value)
  )
  const formatPercent = (value: number | null | undefined, digits: number) => (
    value !== null && value !== undefined && Number.isFinite(value) ? `${value.toFixed(digits)}%` : '—'
  )
  const toggle = (key: keyof typeof visible) => setVisible((current) => ({ ...current, [key]: !current[key] }))
  const zoom = (direction: -1 | 1) => {
    setHoveredIndex(null)
    const nextZoomLevel = Math.max(0, Math.min(MAX_ZOOM_LEVEL, zoomLevel + direction))
    const nextVisibleCount = Math.max(1, Math.ceil(data.candles.length / (1.5 ** nextZoomLevel)))
    setZoomLevel(nextZoomLevel)
    setPanOffset((current) => Math.min(current, Math.max(0, data.candles.length - nextVisibleCount)))
  }
  const resetZoom = () => {
    setZoomLevel(0)
    setPanOffset(0)
    setHoveredIndex(null)
  }
  const pointerPosition = (svg: SVGSVGElement, clientX: number, clientY: number) => {
    const point = svg.createSVGPoint()
    point.x = clientX
    point.y = clientY
    const transform = svg.getScreenCTM()?.inverse()
    return transform ? point.matrixTransform(transform) : point
  }
  const moveReferenceToPointer = (event: React.PointerEvent<SVGSVGElement>) => {
    const position = pointerPosition(event.currentTarget, event.clientX, event.clientY)
    const y = Math.max(padding, Math.min(height - padding, position.y))
    setReference({ key: dataKey, price: chart.priceAtY(y) })
  }
  const moveActiveGuideToPointer = (event: React.PointerEvent<SVGGElement>) => {
    const guideId = activeGuideDragging.current
    if (!guideId) return
    const svg = event.currentTarget.ownerSVGElement
    if (!svg) return
    const position = pointerPosition(svg, event.clientX, event.clientY)
    const y = Math.max(padding, Math.min(height - padding, position.y))
    onPriceGuideChange?.(guideId, chart.priceAtY(y))
  }
  const updateHoveredCandle = (event: React.PointerEvent<SVGSVGElement>) => {
    const chartX = pointerPosition(event.currentTarget, event.clientX, event.clientY).x
    const index = visibleStartIndex + Math.round(((chartX - padding) / plotWidth) * Math.max(visibleEndIndex - visibleStartIndex, 1))
    setHoveredIndex(Math.max(visibleStartIndex, Math.min(visibleEndIndex, index)))
  }
  const visibleZoneBounds = (zone: ChartApprovalZone | ChartNeutralZone) => {
    const startTime = Date.parse(zone.startTime)
    const endTime = Date.parse(zone.endTime)
    const firstVisibleTime = Date.parse(data.candles[visibleStartIndex]?.time ?? '')
    const lastVisibleTime = Date.parse(data.candles[visibleEndIndex]?.time ?? '')
    if (
      !Number.isFinite(startTime)
      || !Number.isFinite(endTime)
      || endTime <= firstVisibleTime
      || startTime > lastVisibleTime
    ) return null
    const startIndex = startTime <= firstVisibleTime
      ? visibleStartIndex
      : chart.nearestCandleIndex(zone.startTime)
    const endIndex = endTime >= lastVisibleTime
      ? visibleEndIndex
      : chart.nearestCandleIndex(zone.endTime)
    if (startIndex < visibleStartIndex || endIndex > visibleEndIndex || endIndex < startIndex) {
      return null
    }
    const x = Math.max(
      padding,
      startTime <= firstVisibleTime
        ? padding
        : chart.scaleX(startIndex) - chart.candleWidth / 2,
    )
    const right = Math.min(
      plotRight,
      endTime > lastVisibleTime
        ? plotRight
        : chart.scaleX(endIndex) - chart.candleWidth / 2,
    )
    return right > x ? { x, width: right - x } : null
  }
  const conditionTracks = [
    { label: 'Hourly LONG', zones: hourlyPermissionZones.filter((zone) => zone.side === 'LONG'), y: 3, color: '#34d399', opacity: 0.78 },
    { label: 'Daily LONG', zones: dailyPermissionZones.filter((zone) => zone.side === 'LONG'), y: 13, color: '#10b981', opacity: 0.95 },
    { label: 'Daily NEUTRAL', zones: dailyNeutralZones, y: 23, color: '#fbbf24', opacity: 0.95 },
    { label: 'Hourly SHORT', zones: hourlyPermissionZones.filter((zone) => zone.side === 'SHORT'), y: height - 23, color: '#fb7185', opacity: 0.78 },
    { label: 'Daily SHORT', zones: dailyPermissionZones.filter((zone) => zone.side === 'SHORT'), y: height - 13, color: '#f43f5e', opacity: 0.95 },
  ]

  return (
    <div className="forex-chart-shell">
      <div className="chart-meta">
        <strong>{data.pair}</strong>
        <span>{data.timeframe} view</span>
        <span className="chart-approved-scope" title="Approved strategy and signal timeframe">{data.approvedStrategy} · {data.approvedTimeframe}</span>
        <span>{data.candles.length} candles</span>
        <div className="chart-zoom-controls" aria-label="Chart zoom controls">
          <button type="button" aria-label="Zoom out" title="Zoom out" onClick={() => zoom(-1)} disabled={zoomLevel === 0}>-</button>
          <button type="button" aria-label="Zoom in" title="Zoom in" onClick={() => zoom(1)} disabled={zoomLevel === MAX_ZOOM_LEVEL || data.candles.length <= 1}>+</button>
          <button type="button" className="chart-zoom-reset" onClick={resetZoom} disabled={zoomLevel === 0 && visibleStartIndex === 0}>Reset zoom</button>
        </div>
      </div>
      <div className="forex-chart-stage">
        <svg className={`forex-chart${isPanning ? ' is-panning' : ''}${large ? ' is-large' : ''}`} style={chartHeight ? { height: `${chartHeight}px` } : undefined} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`${data.pair} price chart with percentage scale${approvalZones.length ? ` and ${approvalZones.length} approved Auto side regions` : ''}${dailyPermissionZones.length || dailyNeutralZones.length || hourlyPermissionZones.length ? '. Green bands indicate LONG, red bands indicate SHORT, and amber Daily bands indicate neutral or no-trend conditions.' : ''}. Drag horizontally to pan through candles.`} onPointerDown={(event) => {
          if (event.button !== 0 || isReferenceDragging.current) return
          suppressClick.current = false
          const position = pointerPosition(event.currentTarget, event.clientX, event.clientY)
          panStart.current = { pointerId: event.pointerId, x: position.x, offset: Math.min(panOffset, maxPanOffset), moved: false }
          event.currentTarget.setPointerCapture(event.pointerId)
        }} onPointerMove={(event) => {
          if (activeGuideDragging.current) return
          if (isReferenceDragging.current) {
            moveReferenceToPointer(event)
            return
          }
          const chartX = pointerPosition(event.currentTarget, event.clientX, event.clientY).x
          const currentPan = panStart.current
          if (currentPan?.pointerId === event.pointerId) {
            const delta = chartX - currentPan.x
            if (Math.abs(delta) >= 3) {
              currentPan.moved = true
              setIsPanning(true)
              setHoveredIndex(null)
            }
            if (currentPan.moved) {
              const offset = currentPan.offset + Math.round((delta / plotWidth) * visibleCount)
              setPanOffset(Math.max(0, Math.min(maxPanOffset, offset)))
              return
            }
          }
          const index = visibleStartIndex + Math.round(((chartX - padding) / plotWidth) * Math.max(visibleEndIndex - visibleStartIndex, 1))
          setHoveredIndex(Math.max(visibleStartIndex, Math.min(visibleEndIndex, index)))
        }} onPointerUp={(event) => {
          if (panStart.current?.pointerId !== event.pointerId) return
          suppressClick.current = panStart.current.moved
          panStart.current = null
          setIsPanning(false)
          if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
        }} onPointerCancel={(event) => {
          if (panStart.current?.pointerId !== event.pointerId) return
          panStart.current = null
          setIsPanning(false)
        }} onClick={() => {
          if (suppressClick.current) {
            suppressClick.current = false
            return
          }
          if (!isReferenceDragging.current && hoveredCandle) onPriceSelect?.(hoveredCandle.close)
        }} onPointerLeave={() => { if (!isReferenceDragging.current && !panStart.current) setHoveredIndex(null) }}>
          {approvalZones.map((zone) => {
            const bounds = visibleZoneBounds(zone)
            if (!bounds) return null
            return (
              <rect
                key={`${zone.startTime}:${zone.side}`}
                x={bounds.x}
                y={padding}
                width={bounds.width}
                height={height - padding * 2}
                fill={zone.side === 'LONG' ? '#047857' : '#be123c'}
                fillOpacity="0.2"
                pointerEvents="none"
              >
                <title>{`${zone.side} entries approved from ${new Date(zone.startTime).toLocaleString()} to ${new Date(zone.endTime).toLocaleString()}`}</title>
              </rect>
            )
          })}
          {conditionTracks.flatMap((track) => track.zones.map((zone) => {
            const bounds = visibleZoneBounds(zone)
            if (!bounds) return null
            return (
              <rect
                key={`${track.label}:${zone.startTime}`}
                x={bounds.x}
                y={track.y}
                width={bounds.width}
                height="6"
                rx="1"
                fill={track.color}
                fillOpacity={track.opacity}
                pointerEvents="none"
              >
                <title>{`${track.label} condition met from ${new Date(zone.startTime).toLocaleString()} to ${new Date(zone.endTime).toLocaleString()}`}</title>
              </rect>
            )
          }))}
          {visible.candles && data.candles.slice(visibleStartIndex, visibleEndIndex + 1).map((candle, offset) => {
            const index = visibleStartIndex + offset
            const x = chart.scaleX(index)
            const openY = chart.scaleY(candle.open)
            const closeY = chart.scaleY(candle.close)
            const highY = chart.scaleY(candle.high)
            const lowY = chart.scaleY(candle.low)
            const bullish = candle.close >= candle.open
            const color = bullish ? '#34d399' : '#fb7185'
            const bodyHeight = Math.max(2.5, Math.abs(closeY - openY))
            const bodyCenter = (openY + closeY) / 2
            return <g key={candle.time} className="chart-candle"><line x1={x} x2={x} y1={highY} y2={lowY} stroke={color} strokeWidth="1.2" /><rect x={x - chart.candleWidth / 2} y={bodyCenter - bodyHeight / 2} width={chart.candleWidth} height={bodyHeight} fill={color} stroke={color} strokeWidth="0.75" /></g>
          })}
          {visible.close && <polyline points={chart.line(data.candles.slice(visibleStartIndex, visibleEndIndex + 1).map((candle) => candle.close), visibleStartIndex)} fill="none" stroke="#38bdf8" strokeWidth="1.5" />}
          {visible.ema20 && <polyline points={chart.line(chart.ema20.slice(visibleStartIndex, visibleEndIndex + 1), visibleStartIndex)} fill="none" stroke="#fbbf24" strokeWidth="1.5" strokeDasharray="5 4" />}
          {visible.ema50 && <polyline points={chart.line(chart.ema50.slice(visibleStartIndex, visibleEndIndex + 1), visibleStartIndex)} fill="none" stroke="#c084fc" strokeWidth="1.5" strokeDasharray="5 4" />}
          {visible.ema100 && <polyline points={chart.line(chart.ema100.slice(visibleStartIndex, visibleEndIndex + 1), visibleStartIndex)} fill="none" stroke="#f97316" strokeWidth="1.5" strokeDasharray="5 4" />}
          {chart.overlaySeries.map((indicator, index) => {
            const selectedIndex = selectedIndicators.indexOf(indicator.name)
            return <path key={indicator.name} d={indicatorPath(indicator.values.slice(visibleStartIndex, visibleEndIndex + 1), visibleStartIndex, chart.scaleX, chart.scaleY)} fill="none" stroke={STRATEGY_INDICATOR_COLORS[(selectedIndex < 0 ? index : selectedIndex) % STRATEGY_INDICATOR_COLORS.length]} strokeWidth="1.8"><title>{indicator.name}</title></path>
          })}
          {chart.signalMarkers.map((signal, index) => {
            const signalType = signal.signalType
            const isExit = signalType === 'exit_long' || signalType === 'exit_short'
            const isLong = signalType === 'entry_long' || signalType === 'exit_long'
            if (isExit ? !visible[signalType === 'exit_long' ? 'exitLong' : 'exitShort'] : !visible[signalType === 'entry_long' ? 'buy' : 'sell']) return null
            const label = isExit ? `EXIT ${isLong ? 'LONG' : 'SHORT'}` : `${isLong ? 'BUY' : 'SELL'} ENTRY`
            const labelWidth = isExit ? 68 : 72
            const labelX = signal.x + labelWidth + 11 > plotRight - 4
              ? signal.x - labelWidth - 11
              : signal.x + 11
            return (
              <g key={`${signal.time}-${signalType}-${index}`} className={`chart-signal-marker ${isExit ? 'is-exit' : 'is-entry'}               ${isLong ? 'is-long' : 'is-short'}${signal.repeat ? ' is-repeat' : ''}`}>
                {isExit ? (
                  <polygon points={isLong
                    ? `${signal.x - 8},${signal.y - 7} ${signal.x + 8},${signal.y - 7} ${signal.x},${signal.y + 8}`
                    : `${signal.x},${signal.y - 8} ${signal.x + 8},${signal.y + 7} ${signal.x - 8},${signal.y + 7}`}
                  />
                ) : (
                  <circle cx={signal.x} cy={signal.y} r="6" />
                )}
                <rect x={labelX} y={signal.y - 10} width={labelWidth} height="18" rx="5" />
                <text x={labelX + 5} y={signal.y + 3}>{label}</text>
                <title>{label}{signal.repeat ? ' (repeat: a position in this direction is already open, so no new trade)' : ''} · approved strategy {signal.sourceTimeframe}</title>
              </g>
            )
          })}
          {visible.trades && chart.tradeMarkers.map((trade, index) => {
            const manual = trade.source === 'manual'
            const color = manual ? '#facc15' : trade.side === 'BUY' ? '#34d399' : '#fb7185'
            const event = trade.markerType === 'exit' ? 'CLOSE' : 'OPEN'
            const label = `${manual ? 'MANUAL ' : ''}${event} ${trade.side}`
            const shape = trade.markerType === 'exit'
              ? `${trade.x - 6},${trade.y - 6} ${trade.x + 6},${trade.y - 6} ${trade.x + 6},${trade.y + 6} ${trade.x - 6},${trade.y + 6}`
              : `${trade.x},${trade.y - 7} ${trade.x + 6},${trade.y} ${trade.x},${trade.y + 7} ${trade.x - 6},${trade.y}`
            return <g key={`${trade.time ?? trade.createdAt}-${trade.side}-${trade.markerType}-${index}`} className={`chart-trade-marker is-${trade.markerType}`}><polygon points={shape} fill={manual ? '#0f172a' : color} stroke={color} strokeWidth={manual ? '2' : '1'} strokeDasharray={manual ? '2 1' : undefined} /><text x={trade.x + 9} y={trade.y + 14} fill={color} fontSize="11">{label}{trade.markerType === 'exit' && trade.pnl ? ` ${trade.pnl}` : ''}</text><title>Filled broker trade · {label}</title></g>
          })}
          {priceGuides.filter((guide) => guide.id === activePriceGuide).map((guide) => {
            const y = chart.scaleY(guide.value)
            const isActive = activePriceGuide === guide.id
            return <g key={guide.id} className={`chart-price-guide${isActive ? ' active' : ''}`} role="slider" aria-label={`${guide.label} price guide`} aria-valuemin={chart.min} aria-valuemax={chart.max} aria-valuenow={guide.value} tabIndex={0} onPointerDown={(event) => { event.preventDefault(); event.stopPropagation(); activeGuideDragging.current = guide.id; event.currentTarget.setPointerCapture(event.pointerId); moveActiveGuideToPointer(event) }} onPointerMove={moveActiveGuideToPointer} onPointerUp={(event) => { activeGuideDragging.current = null; event.stopPropagation(); if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId) }} onPointerCancel={() => { activeGuideDragging.current = null }} onClick={(event) => event.stopPropagation()} onKeyDown={(event) => { if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return; event.preventDefault(); event.stopPropagation(); const step = (chart.max - chart.min) / 200; onPriceGuideChange?.(guide.id, guide.value + (event.key === 'ArrowUp' ? step : -step)) }}><line x1={padding} x2={plotRight} y1={y} y2={y} stroke={guide.color} strokeWidth={isActive ? '3' : '2'} strokeDasharray={isActive ? undefined : '8 5'} /><rect x={padding} y={y - 9} width={plotWidth} height="18" fill="transparent" /><rect x={plotRight - 52} y={y - 12} width="52" height="24" rx="7" fill="#0f172a" stroke={guide.color} strokeWidth="1.5" /><text x={plotRight - 26} y={y + 4} textAnchor="middle" fill={guide.color} fontSize="11" fontWeight="700">{guide.label}</text><title>{guide.label}: {guide.value}</title></g>
          })}
          <line x1={padding} x2={plotRight} y1={chart.scaleY(visibleReferencePrice)} y2={chart.scaleY(visibleReferencePrice)} className="chart-zero-line" />
          <g className="chart-zero-handle" role="slider" aria-label="Movable zero price reference" aria-valuemin={chart.min} aria-valuemax={chart.max} aria-valuenow={visibleReferencePrice} tabIndex={0} onPointerDown={(event) => {
            event.preventDefault()
            event.stopPropagation()
            isReferenceDragging.current = true
            event.currentTarget.setPointerCapture(event.pointerId)
            const svg = event.currentTarget.ownerSVGElement
            if (svg) {
              const point = pointerPosition(svg, event.clientX, event.clientY)
              const y = Math.max(padding, Math.min(height - padding, point.y))
              setReference({ key: dataKey, price: chart.priceAtY(y) })
            }
          }} onPointerUp={(event) => {
            isReferenceDragging.current = false
            event.stopPropagation()
            if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
          }} onPointerCancel={() => { isReferenceDragging.current = false }} onKeyDown={(event) => {
            if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
            event.preventDefault()
            const step = (chart.max - chart.min) / 100
            setReference({ key: dataKey, price: visibleReferencePrice + (event.key === 'ArrowUp' ? step : -step) })
          }} onClick={(event) => event.stopPropagation()}>
            <rect x={padding} y={chart.scaleY(visibleReferencePrice) - 10} width={plotWidth} height="20" fill="transparent" />
            <rect x={plotRight - 5} y={chart.scaleY(visibleReferencePrice) - 8} width="10" height="16" rx="3" className="chart-zero-grip" />
            <text x={plotRight + 9} y={chart.scaleY(visibleReferencePrice) - 5} className="chart-zero-label">0.00%</text>
            <text x={plotRight + 9} y={chart.scaleY(visibleReferencePrice) + 9} className="chart-zero-price">{visibleReferencePrice.toFixed(5)}</text>
          </g>
          <line x1={plotRight} x2={plotRight} y1={padding} y2={height - padding} className="chart-percent-axis" />
          {chart.percentageTicks.map((tick, index) => <g key={index} className="chart-percent-tick"><line x1={plotRight - 4} x2={plotRight + 3} y1={tick.y} y2={tick.y} /><text x={plotRight + 9} y={tick.y + 3}>{tick.percent > 0 ? '+' : ''}{tick.percent.toFixed(2)}%</text></g>)}
          {hoveredIndex !== null && <line x1={chart.scaleX(hoveredIndex)} x2={chart.scaleX(hoveredIndex)} y1={padding} y2={height - padding} stroke="#cbd5e1" strokeOpacity="0.25" strokeDasharray="3 3" />}
        </svg>
        {hoveredIndex !== null && hoveredCandle && (
          <div className="chart-tooltip">
            <strong>{new Date(hoveredCandle.time).toLocaleString()}</strong>
            <span>O {formatValue(hoveredCandle.open)} · H {formatValue(hoveredCandle.high)}</span>
            <span>L {formatValue(hoveredCandle.low)} · C {formatValue(hoveredCandle.close)}</span>
            {volatilityPositionHistory && <>
              <span>Daily filter position · {formatPercent(hoveredVolatilityPosition?.dailyPositionPercent, 1)}</span>
              <span>Daily trend · {hoveredVolatilityPosition?.dailyTrendState ?? 'NEUTRAL'} · slope/ATR {hoveredVolatilityPosition?.dailyTrendScore?.toFixed(3) ?? 'unavailable'}</span>
              <span>Hourly filter position · {formatPercent(hoveredVolatilityPosition?.hourlyPositionPercent, 1)}</span>
              <span>Hourly trend · {hoveredVolatilityPosition?.hourlyTrendState ?? 'NEUTRAL'} · slope/ATR {hoveredVolatilityPosition?.hourlyTrendScore?.toFixed(3) ?? 'unavailable'}</span>
            </>}
            {visible.ema20 && <span><i className="tooltip-color" style={{ background: '#fbbf24' }} />EMA 20 {formatValue(chart.ema20[hoveredIndex])}</span>}
            {visible.ema50 && <span><i className="tooltip-color" style={{ background: '#c084fc' }} />EMA 50 {formatValue(chart.ema50[hoveredIndex])}</span>}
            {visible.ema100 && <span><i className="tooltip-color" style={{ background: '#f97316' }} />EMA 100 {formatValue(chart.ema100[hoveredIndex])}</span>}
            {hoveredIndicatorValues.map((indicator) => (
              <span key={indicator.name}><i className="tooltip-color" style={{ background: indicator.color }} />{indicator.name} {formatValue(indicator.value)}</span>
            ))}
            {hoveredSignal && <span className={hoveredSignal.side === 'BUY' ? 'tooltip-buy' : 'tooltip-sell'}>{hoveredSignal.signalType?.replace('_', ' ').toUpperCase() ?? `Strategy ${hoveredSignal.side}`} · {hoveredSignal.sourceTimeframe}</span>}
          </div>
        )}
      </div>
      {chart.lowerPanels.map((panel) => {
        const panelHeight = panelHeights[panel.name] ?? 120
        const isCollapsed = Boolean(collapsedPanels[panel.name])
        const hoveredValue = hoveredIndex === null
          ? data.indicators.strategy?.[panel.name]?.values[visibleEndIndex]
          : data.indicators.strategy?.[panel.name]?.values[hoveredIndex]
        return (
          <section className={`strategy-indicator-panel${isCollapsed ? ' is-collapsed' : ''}`} key={panel.name}>
            <div className="strategy-indicator-heading">
              <strong style={{ color: panel.color }}>{panel.name}</strong>
              <span className="indicator-panel-current" style={{ color: panel.color }}>{formatValue(hoveredValue)}</span>
              <button
                type="button"
                aria-expanded={!isCollapsed}
                aria-label={`${isCollapsed ? 'Expand' : 'Collapse'} ${panel.name} panel`}
                onClick={() => setCollapsedPanels((current) => ({ ...current, [panel.name]: !current[panel.name] }))}
              >
                {isCollapsed ? 'Expand' : 'Collapse'}
              </button>
            </div>
            {!isCollapsed && (
              <>
                <svg
                  className="strategy-indicator-chart"
                  style={{ height: `${panelHeight}px` }}
                  viewBox={`0 0 ${width} 120`}
                  role="img"
                  aria-label={`${panel.name} indicator panel`}
                  onPointerMove={updateHoveredCandle}
                  onPointerLeave={() => setHoveredIndex(null)}
                >
                  {panel.isRsi ? (
                    <>
                      <line x1={padding} x2={plotRight} y1={panel.scalePanelY(70)} y2={panel.scalePanelY(70)} className="indicator-guide-line" />
                      <line x1={padding} x2={plotRight} y1={panel.scalePanelY(30)} y2={panel.scalePanelY(30)} className="indicator-guide-line" />
                      <text x={plotRight + 10} y={panel.scalePanelY(70) - 3} className="indicator-panel-value">70</text>
                      <text x={plotRight + 10} y={panel.scalePanelY(30) - 3} className="indicator-panel-value">30</text>
                    </>
                  ) : (
                    <line x1={padding} x2={plotRight} y1="64" y2="64" className="chart-zero-line" />
                  )}
                  <path d={panel.path} fill="none" stroke={panel.color} strokeWidth="1.8" />
                  {hoveredIndex !== null && <line x1={chart.scaleX(hoveredIndex)} x2={chart.scaleX(hoveredIndex)} y1="12" y2="108" className="indicator-crosshair" />}
                </svg>
                <div
                  className="indicator-panel-resize"
                  role="separator"
                  aria-label={`Resize ${panel.name} panel`}
                  aria-orientation="horizontal"
                  aria-valuemin={80}
                  aria-valuemax={260}
                  aria-valuenow={panelHeight}
                  tabIndex={0}
                  onPointerDown={(event) => {
                    event.preventDefault()
                    panelResizeStart.current = { name: panel.name, pointerId: event.pointerId, y: event.clientY, height: panelHeight }
                    event.currentTarget.setPointerCapture(event.pointerId)
                  }}
                  onPointerMove={(event) => {
                    const start = panelResizeStart.current
                    if (!start || start.pointerId !== event.pointerId) return
                    const nextHeight = Math.max(80, Math.min(260, start.height + event.clientY - start.y))
                    setPanelHeights((current) => ({ ...current, [start.name]: nextHeight }))
                  }}
                  onPointerUp={(event) => {
                    if (panelResizeStart.current?.pointerId !== event.pointerId) return
                    panelResizeStart.current = null
                    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
                  }}
                  onPointerCancel={() => { panelResizeStart.current = null }}
                  onKeyDown={(event) => {
                    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
                    event.preventDefault()
                    const change = event.key === 'ArrowUp' ? 10 : -10
                    setPanelHeights((current) => ({ ...current, [panel.name]: Math.max(80, Math.min(260, panelHeight + change)) }))
                  }}
                />
              </>
            )}
          </section>
        )
      })}
      <div className="chart-legend" aria-label="Chart layers">
        <button type="button" aria-pressed={visible.candles} className={`legend-toggle${visible.candles ? ' active' : ''}`} onClick={() => toggle('candles')}><i className="legend-candle" />Candles</button>
        <button type="button" aria-pressed={visible.close} className={`legend-toggle${visible.close ? ' active' : ''}`} onClick={() => toggle('close')}><i className="legend-line price" />Close</button>
        <button type="button" aria-pressed={visible.ema20} className={`legend-toggle${visible.ema20 ? ' active' : ''}`} onClick={() => toggle('ema20')}><i className="legend-line ema" />EMA 20</button>
        <button type="button" aria-pressed={visible.ema50} className={`legend-toggle${visible.ema50 ? ' active' : ''}`} onClick={() => toggle('ema50')}><i className="legend-line ema50" />EMA 50</button>
        <button type="button" aria-pressed={visible.ema100} className={`legend-toggle${visible.ema100 ? ' active' : ''}`} onClick={() => toggle('ema100')}><i className="legend-line ema100" />EMA 100</button>
        <button type="button" aria-pressed={visible.trades} className={`legend-toggle${visible.trades ? ' active' : ''}`} onClick={() => toggle('trades')}><i className="legend-dot trade" />Trades</button>
        <button type="button" aria-pressed={visible.buy} className={`legend-toggle${visible.buy ? ' active' : ''}`} onClick={() => toggle('buy')}><i className="legend-dot buy" />Buy</button>
        <button type="button" aria-pressed={visible.sell} className={`legend-toggle${visible.sell ? ' active' : ''}`} onClick={() => toggle('sell')}><i className="legend-dot sell" />Sell</button>
        <button type="button" aria-pressed={visible.exitLong} className={`legend-toggle${visible.exitLong ? ' active' : ''}`} onClick={() => toggle('exitLong')}><i className="legend-exit-long" />Exit long</button>
        <button type="button" aria-pressed={visible.exitShort} className={`legend-toggle${visible.exitShort ? ' active' : ''}`} onClick={() => toggle('exitShort')}><i className="legend-exit-short" />Exit short</button>
        {autoSideThresholds && onAutoSideThresholdChange && <div className="auto-side-chart-controls" aria-label="Live Auto side volatility thresholds">
          <span className="auto-side-chart-title">Volatility filter</span>
          {([
            {
              side: 'long',
              label: 'LONG',
              controls: [
                { key: 'dailyLongMin', label: 'Daily minimum', fullLabel: 'Daily LONG minimum', operator: '>' },
                { key: 'dailyLongMax', label: 'Daily maximum', fullLabel: 'Daily LONG maximum', operator: '<' },
                { key: 'hourlyLongMin', label: 'Hourly minimum', fullLabel: 'Hourly LONG minimum', operator: '>' },
                { key: 'hourlyLongMax', label: 'Hourly maximum', fullLabel: 'Hourly LONG maximum', operator: '<' },
              ],
            },
            {
              side: 'short',
              label: 'SHORT',
              controls: [
                { key: 'dailyShortMin', label: 'Daily minimum', fullLabel: 'Daily SHORT minimum', operator: '>' },
                { key: 'dailyShortMax', label: 'Daily maximum', fullLabel: 'Daily SHORT maximum', operator: '<' },
                { key: 'hourlyShortMin', label: 'Hourly minimum', fullLabel: 'Hourly SHORT minimum', operator: '>' },
                { key: 'hourlyShortMax', label: 'Hourly maximum', fullLabel: 'Hourly SHORT maximum', operator: '<' },
              ],
            },
          ] as const).map(({ side, label, controls }) => (
            <fieldset className={`auto-side-chart-row ${side}`} key={side}>
              <legend>{label}</legend>
              {controls.map(({ key, label: controlLabel, fullLabel, operator }) => {
                const inputId = `${autoSideControlId}-${key}`
                const value = autoSideThresholds[key]
                return <div key={key} className={`auto-side-chart-slider ${side}`}>
                  <label htmlFor={inputId}>
                    <span>{controlLabel} <output>{operator} {value}%</output></span>
                  </label>
                  <div className="auto-side-chart-stepper">
                    <button
                      type="button"
                      aria-label={`Decrease ${fullLabel}`}
                      disabled={value <= 0}
                      onClick={() => onAutoSideThresholdChange(key, value - 1)}
                    >−</button>
                    <input
                      id={inputId}
                      type="range"
                      min="0"
                      max="100"
                      step="1"
                      value={value}
                      aria-label={`${fullLabel} volatility position threshold`}
                      aria-valuetext={`${value} percent`}
                      onChange={(event) => onAutoSideThresholdChange(key, Number(event.target.value))}
                    />
                    <button
                      type="button"
                      aria-label={`Increase ${fullLabel}`}
                      disabled={value >= 100}
                      onClick={() => onAutoSideThresholdChange(key, value + 1)}
                    >+</button>
                  </div>
                </div>
              })}
            </fieldset>
          ))}
          <strong className={`auto-side-chart-decision${autoSidePositions?.dailyNeutral ? ' neutral' : autoSidePositions?.approvedSide ? ` ${autoSidePositions.approvedSide.toLowerCase()}` : ''}`}>
            {autoSidePositions?.dailyNeutral
              ? 'NEUTRAL · Daily overlap'
              : autoSidePositions?.hourlyNeutral
                ? 'NEUTRAL · Hourly overlap'
                : autoSidePositions?.approvedSide ?? 'No side'}
          </strong>
          {onAutoSideCalculate && <button
            type="button"
            className="auto-side-calculator-button"
            onClick={onAutoSideCalculate}
            disabled={autoSideCalculation?.isPending}
            aria-busy={autoSideCalculation?.isPending ?? false}
          >
            {autoSideCalculation?.isPending ? 'Calculating…' : 'Calculator'}
          </button>}
          {autoSideCalculation?.progress && <div className="auto-side-calculator-progress" role="status" aria-live="polite">
            <span>{autoSideCalculation.progress.stage}</span>
            <progress
              max="100"
              value={autoSideCalculation.progress.percent}
              aria-label="Volatility threshold calculation progress"
            />
            <output>{Math.round(autoSideCalculation.progress.percent)}%</output>
          </div>}
          {autoSideCalculation?.error && <small className="auto-side-calculator-feedback error" role="alert">
            {autoSideCalculation.error}
          </small>}
        </div>}
        {autoSideCalculation?.result && <section className="auto-side-optimization-result" aria-label="Hyperopt results" aria-live="polite">
          <div className="auto-side-optimization-heading">
            <div>
              <strong>Hyperopt result</strong>
              <small>{autoSideCalculation.result.method === 'strategy-pivot-trades'
                ? `Strategy exits + future-confirmed H1 pivots · ${autoSideCalculation.result.pivotConfirmationBars}-bar confirmation · ${autoSideCalculation.result.selectionFolds} purged folds + untouched 20% holdout`
                : autoSideCalculation.result.method === 'joint-three-state'
                  ? `Trend-gated three-state search · 4-H1 forward horizon · ${autoSideCalculation.result.selectionFolds} purged selection folds + untouched 20% holdout`
                  : 'insufficient history or signal samples; current cutoffs retained'}</small>
            </div>
          </div>
          {autoSideCalculation.result.method === 'strategy-pivot-trades' ? <>
            <div className="auto-side-optimization-cutoffs">
              <div>
                <strong>Daily position</strong>
                <span>LONG: {autoSideCalculation.result.dailyLongMin}% &lt; position &lt; {autoSideCalculation.result.dailyLongMax}%</span>
                <span>SHORT: {autoSideCalculation.result.dailyShortMin}% &lt; position &lt; {autoSideCalculation.result.dailyShortMax}%</span>
              </div>
              <div>
                <strong>Hourly position</strong>
                <span>LONG: {autoSideCalculation.result.hourlyLongMin}% &lt; position &lt; {autoSideCalculation.result.hourlyLongMax}%</span>
                <span>SHORT: {autoSideCalculation.result.hourlyShortMin}% &lt; position &lt; {autoSideCalculation.result.hourlyShortMax}%</span>
              </div>
            </div>
            <p className="auto-side-optimization-note">
              Pivot labels use future OHLC only to retrospectively mark a unique H1 swing high/low confirmed by five bars on each side. Filter features use data available at the strategy entry. Pivot alignment informs candidate ranking but is not a hard sample gate; review its coverage before applying. Performance uses completed strategy trades; an opposite-direction entry closes the open side as a reversal. It subtracts the round-trip spread estimate captured when this calculation started ({autoSideCalculation.roundTripSpreadPercent?.toFixed(4)}% of midpoint), but it is not a guarantee of live win rate.
            </p>
            <div className="auto-side-optimization-metrics">
              <div>
                <strong>Training · selected strategy trades</strong>
                <span>{autoSideCalculation.result.training.winningTrades}/{autoSideCalculation.result.training.selectedTrades} wins · {autoSideCalculation.result.training.winRatePercent === null
                  ? 'unavailable'
                  : `${autoSideCalculation.result.training.winRatePercent.toFixed(1)}% win rate`}</span>
                <small>
                  {autoSideCalculation.result.training.samples} completed trades ·{' '}
                  {autoSideCalculation.result.training.longSignals} LONG /{' '}
                  {autoSideCalculation.result.training.shortSignals} SHORT retained ·{' '}
                  {autoSideCalculation.result.training.longWinRatePercent === null
                    ? 'LONG win rate unavailable'
                    : `LONG ${autoSideCalculation.result.training.longWinRatePercent.toFixed(1)}% wins`} ·{' '}
                  {autoSideCalculation.result.training.shortWinRatePercent === null
                    ? 'SHORT win rate unavailable'
                    : `SHORT ${autoSideCalculation.result.training.shortWinRatePercent.toFixed(1)}% wins`}
                </small>
                <small>
                  Pivot alignment {autoSideCalculation.result.training.pivotPrecisionPercent === null
                    ? 'unavailable'
                    : `${autoSideCalculation.result.training.pivotPrecisionPercent.toFixed(1)}%`}
                  {' '}· {autoSideCalculation.result.training.longPivotAlignedTrades} LONG /{' '}
                  {autoSideCalculation.result.training.shortPivotAlignedTrades} SHORT pivots
                </small>
                <small>
                  Selection-fold win rates:{' '}
                  {autoSideCalculation.result.selection.map((fold, index) => (
                    `${index + 1}: ${fold.winRatePercent === null ? 'n/a' : `${fold.winRatePercent.toFixed(1)}%`} (${fold.longSignals} LONG / ${fold.shortSignals} SHORT)`
                  )).join(' · ')}
                </small>
              </div>
              <div>
                <strong>Untouched holdout · strategy trades</strong>
                <span>{autoSideCalculation.result.validation.winningTrades}/{autoSideCalculation.result.validation.selectedTrades} wins · {autoSideCalculation.result.validation.winRatePercent === null
                  ? 'unavailable'
                  : `${autoSideCalculation.result.validation.winRatePercent.toFixed(1)}% win rate`}</span>
                <small>
                  {autoSideCalculation.result.validation.samples} completed trades ·{' '}
                  {autoSideCalculation.result.validation.longSignals} LONG /{' '}
                  {autoSideCalculation.result.validation.shortSignals} SHORT retained ·{' '}
                  {autoSideCalculation.result.validation.longWinRatePercent === null
                    ? 'LONG win rate unavailable'
                    : `LONG ${autoSideCalculation.result.validation.longWinRatePercent.toFixed(1)}% wins`} ·{' '}
                  {autoSideCalculation.result.validation.shortWinRatePercent === null
                    ? 'SHORT win rate unavailable'
                    : `SHORT ${autoSideCalculation.result.validation.shortWinRatePercent.toFixed(1)}% wins`}
                </small>
                <small>
                  {autoSideCalculation.result.validation.pivotAlignedTrades} pivot-aligned (
                  {autoSideCalculation.result.validation.longPivotAlignedTrades} LONG /{' '}
                  {autoSideCalculation.result.validation.shortPivotAlignedTrades} SHORT) · pivot win rate{' '}
                  {autoSideCalculation.result.validation.pivotWinRatePercent === null
                    ? 'unavailable'
                    : `${autoSideCalculation.result.validation.pivotWinRatePercent.toFixed(1)}%`} · net return{' '}
                  {autoSideCalculation.result.validation.netReturnPercent.toFixed(2)}% · coverage{' '}
                  {autoSideCalculation.result.validation.coveragePercent.toFixed(1)}%
                </small>
              </div>
            </div>
            <p className="auto-side-optimization-note">
              Results exclude incomplete trades and assume the live spread was constant through history; slippage, financing and real fills are not simulated. A 100% historical rate is not a promise of future performance.
            </p>
            <div className="auto-side-optimization-actions">
              {onAutoSideApplySuggestion && <button
                type="button"
                className="risk-action-button"
                onClick={onAutoSideApplySuggestion}
                disabled={autoSideSuggestionApplied}
              >
                {autoSideSuggestionApplied ? 'Suggestion applied' : 'Apply suggested cutoffs'}
              </button>}
              <small>Apply only after reviewing the holdout trade count and results.</small>
            </div>
          </> : autoSideCalculation.result.method === 'joint-three-state' ? <>
            <div className="auto-side-optimization-cutoffs">
              <div>
                <strong>Daily position</strong>
                <span>LONG: {autoSideCalculation.result.dailyLongMin}% &lt; position &lt; {autoSideCalculation.result.dailyLongMax}%</span>
                <span>SHORT: {autoSideCalculation.result.dailyShortMin}% &lt; position &lt; {autoSideCalculation.result.dailyShortMax}%</span>
              </div>
              <div>
                <strong>Hourly position</strong>
                <span>LONG: {autoSideCalculation.result.hourlyLongMin}% &lt; position &lt; {autoSideCalculation.result.hourlyLongMax}%</span>
                <span>SHORT: {autoSideCalculation.result.hourlyShortMin}% &lt; position &lt; {autoSideCalculation.result.hourlyShortMax}%</span>
              </div>
            </div>
            <p className="auto-side-optimization-note">Directional entries require the same EMA(20) slope/ATR trend state on Daily and Hourly plus matching position intervals. Mixed or NEUTRAL trend states predict no trade. Labels use a four-hour forward return and a volatility/spread deadband.</p>
            <div className="auto-side-optimization-metrics">
              <div>
                <strong>Training period · selection data</strong>
                <span>3-class macro F1 {autoSideCalculation.result.training.balancedF1Percent.toFixed(1)}%</span>
                <small>
                  {autoSideCalculation.result.training.samples} samples ·{' '}
                  {autoSideCalculation.result.training.longSignals} LONG /{' '}
                  {autoSideCalculation.result.training.shortSignals} SHORT /{' '}
                  {autoSideCalculation.result.training.neutralSignals} NEUTRAL predictions
                </small>
                <small>
                  Walk-forward selection F1:{' '}
                  {autoSideCalculation.result.selection.map((fold, index) => (
                    `${index + 1}: ${fold.balancedF1Percent.toFixed(1)}%`
                  )).join(' · ')}
                </small>
              </div>
              <div>
                <strong>Held-out validation</strong>
                <span>3-class macro F1 {autoSideCalculation.result.validation.balancedF1Percent.toFixed(1)}%</span>
                <small>
                  {autoSideCalculation.result.validation.samples} samples · NEUTRAL recall{' '}
                  {autoSideCalculation.result.validation.neutralRecallPercent.toFixed(1)}% · coverage{' '}
                  {autoSideCalculation.result.validation.coveragePercent.toFixed(1)}% · false-direction rate{' '}
                  {autoSideCalculation.result.validation.falseSignalPercent === null
                    ? 'unavailable'
                    : `${autoSideCalculation.result.validation.falseSignalPercent.toFixed(1)}%`}
                </small>
              </div>
            </div>
            <p className="auto-side-optimization-note">Validation is a historical classification check, not a strategy backtest. The current live spread is held constant across history; historical spread variation, slippage, financing, fills and exits are not simulated. Do not treat the score as evidence of profitability.</p>
            <div className="auto-side-optimization-actions">
              {onAutoSideApplySuggestion && <button
                type="button"
                className="risk-action-button"
                onClick={onAutoSideApplySuggestion}
                disabled={autoSideSuggestionApplied}
              >
                {autoSideSuggestionApplied ? 'Suggestion applied' : 'Apply suggested cutoffs'}
              </button>}
              <small>Fine-tune all eight active cutoffs with the sliders above; save the Risk policy to persist changes.</small>
            </div>
          </> : <p className="auto-side-status" role="status">
            No cutoff suggestion was produced. {autoSideCalculation.result.reason}
          </p>}
        </section>}
      </div>
    </div>
  )
}
