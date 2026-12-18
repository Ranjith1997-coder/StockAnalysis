import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import * as echarts from 'echarts'
import { api, ApiError, fmtNum } from './api'

type Json = Record<string, any>

const quadrantTone = (q: string): string => {
  if (q === 'Leading') return 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
  if (q === 'Weakening') return 'bg-amber-500/15 text-amber-300 ring-amber-500/30'
  if (q === 'Lagging') return 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
  return 'bg-sky-500/15 text-sky-300 ring-sky-500/30'
}

const fmtPctOrDash = (v: unknown): string => {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—'
  const n = Number(v)
  return `${n >= 0 ? '+' : ''}${fmtNum(n, 2)}%`
}

function Pill({ className, children, title }: { className?: string; children: ReactNode; title?: string }) {
  return (
    <span title={title} className={`inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-medium ring-1 ring-inset ${className ?? 'bg-slate-700/30 text-slate-300 ring-slate-600/40'}`}>
      {children}
    </span>
  )
}

function Panel({ title, right, children }: { title?: string; right?: ReactNode; children: ReactNode }) {
  return (
    <section className="rounded-lg border border-slate-800 bg-slate-900/60">
      {(title || right) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-2.5">
          {title ? <h3 className="text-sm font-semibold text-slate-200">{title}</h3> : <span />}
          {right}
        </div>
      )}
      <div className="p-4">{children}</div>
    </section>
  )
}

function Chart({ option, height, onReady, onDoubleClick }: {
  option: any; height: number; onReady: (chart: any) => void; onDoubleClick?: () => void
}) {
  const ref = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<ReturnType<typeof echarts.init> | null>(null)
  const onReadyRef = useRef(onReady)
  onReadyRef.current = onReady
  const dblRef = useRef(onDoubleClick)
  dblRef.current = onDoubleClick
  useEffect(() => {
    if (!ref.current) return
    const chart = echarts.init(ref.current)
    chartRef.current = chart
    const onResize = () => chart.resize()
    window.addEventListener('resize', onResize)
    const el = ref.current
    const onDbl = () => dblRef.current?.()
    el.addEventListener('dblclick', onDbl)
    onReadyRef.current(chart)
    return () => {
      window.removeEventListener('resize', onResize)
      el.removeEventListener('dblclick', onDbl)
      onReadyRef.current(null)
      chart.dispose()
      chartRef.current = null
    }
  }, [])
  useEffect(() => { chartRef.current?.setOption(option, { notMerge: true }) }, [option])
  return <div ref={ref} style={{ width: '100%', height }} />
}

function computeBounds(sectors: Json[]) {
  const pts: { x: number; y: number }[] = []
  for (const s of sectors) {
    const cur = (s.current as Json | undefined) ?? {}
    if (Number.isFinite(Number(cur.x)) && Number.isFinite(Number(cur.y))) pts.push({ x: Number(cur.x), y: Number(cur.y) })
    for (const p of ((s.tail as Json[] | undefined) ?? [])) {
      if (Number.isFinite(Number(p.x)) && Number.isFinite(Number(p.y))) pts.push({ x: Number(p.x), y: Number(p.y) })
    }
  }
  const xs = pts.map((p) => p.x)
  const ys = pts.map((p) => p.y)
  return {
    xMin: Math.floor(Math.min(100, ...(xs.length ? xs : [96])) - 1.5),
    xMax: Math.ceil(Math.max(100, ...(xs.length ? xs : [104])) + 1.5),
    yMin: Math.floor(Math.min(100, ...(ys.length ? ys : [96])) - 1.5),
    yMax: Math.ceil(Math.max(100, ...(ys.length ? ys : [104])) + 1.5),
  }
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v))

type RangePreset = '1M' | '3M' | '6M' | 'YTD' | '1Y' | 'All' | 'Custom'

function resolveRangeFrom(periodDates: string[], toDate: string, timeframe: 'daily' | 'weekly', preset: RangePreset): string {
  if (!periodDates.length) return ''
  if (!toDate) return periodDates[periodDates.length - 1]
  const eligible = periodDates.filter((d) => d <= toDate)
  if (!eligible.length) return periodDates[0]
  if (preset === 'Custom' || preset === 'All') return periodDates[0]
  if (preset === 'YTD') {
    const yearStart = `${toDate.slice(0, 4)}-01-01`
    return eligible.find((d) => d >= yearStart) || eligible[0]
  }
  const countsDaily: Record<string, number> = { '1M': 21, '3M': 63, '6M': 126, '1Y': 252 }
  const countsWeekly: Record<string, number> = { '1M': 4, '3M': 13, '6M': 26, '1Y': 52 }
  const count = (timeframe === 'weekly' ? countsWeekly : countsDaily)[preset] ?? 126
  return eligible[Math.max(0, eligible.length - 1 - count)]
}

export default function SectorRotationView({ onAuthFail, initialDate }: { onAuthFail: () => void; initialDate?: string | null }) {
  const [data, setData] = useState<Json | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [benchmark, setBenchmark] = useState('NIFTY')
  const [timeframe, setTimeframe] = useState<'daily' | 'weekly'>('daily')
  const [tail, setTail] = useState(6)
  const [lookback, setLookback] = useState(20)
  const [date, setDate] = useState(initialDate || '')
  const [rangePreset, setRangePreset] = useState<RangePreset>(initialDate ? 'All' : '6M')
  const [fromInput, setFromInput] = useState('')
  const [rangeTo, setRangeTo] = useState('')
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState<0.5 | 1 | 2>(1)
  const [hidden, setHidden] = useState<Set<string>>(new Set())
  const [sectorQuery, setSectorQuery] = useState('')
  const [refreshKey, setRefreshKey] = useState(0)
  const [focusSymbol, setFocusSymbol] = useState<string | null>(null)
  const [soloSymbol, setSoloSymbol] = useState<string | null>(null)
  const [hoverSymbol, setHoverSymbol] = useState<string | null>(null)
  const [showAllLabels, setShowAllLabels] = useState(false)
  const [quadrantFilter, setQuadrantFilter] = useState<string | null>(null)
  const chartRef = useRef<any>(null)
  const zoomRef = useRef({ start: 0, end: 100 })

  useEffect(() => {
    if (initialDate) {
      setDate(initialDate)
      setRangePreset('All')
      setPlaying(false)
    }
  }, [initialDate])
  useEffect(() => {
    const timer = window.setInterval(() => setRefreshKey((k) => k + 1), 5 * 60 * 1000)
    const onFocus = () => setRefreshKey((k) => k + 1)
    window.addEventListener('focus', onFocus)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', onFocus)
    }
  }, [])

  const periodDates = useMemo(() => {
    const pd = (data?.period_dates as string[] | undefined) ?? []
    if (pd.length) return pd
    const ad = (data?.available_dates as string[] | undefined) ?? []
    return [...ad].reverse()
  }, [data])
  const latestDate = periodDates.length ? periodDates[periodDates.length - 1] : String(data?.as_of ?? '')
  const effectiveRangeTo = rangeTo || latestDate
  const resolvedPresetFrom = useMemo(
    () => resolveRangeFrom(periodDates, effectiveRangeTo, timeframe, rangePreset),
    [periodDates, effectiveRangeTo, timeframe, rangePreset],
  )
  const effectiveFrom = rangePreset === 'Custom' ? (fromInput || resolvedPresetFrom) : resolvedPresetFrom
  const rangeDates = useMemo(
    () => periodDates.filter((d) => d >= effectiveFrom && d <= effectiveRangeTo),
    [periodDates, effectiveFrom, effectiveRangeTo],
  )
  const selectedAsOf = (date && rangeDates.includes(date))
    ? date
    : (rangeDates[rangeDates.length - 1] || effectiveRangeTo)
  const selectedIdx = Math.max(0, rangeDates.indexOf(selectedAsOf))
  const hasRange = Boolean(effectiveFrom && selectedAsOf && effectiveFrom !== selectedAsOf)
  const rangeDatesRef = useRef<string[]>([])
  rangeDatesRef.current = rangeDates
  const selectedAsOfRef = useRef('')
  selectedAsOfRef.current = selectedAsOf

  useEffect(() => {
    const ctrl = new AbortController()
    setLoading(true)
    const params = new URLSearchParams({
      benchmark, timeframe, tail: String(tail), lookback: String(lookback),
    })
    if (selectedAsOf) params.set('date', selectedAsOf)
    if (effectiveFrom) params.set('from', effectiveFrom)
    api<Json>(`/api/v1/sector-rotation/rrg?${params.toString()}`, { signal: ctrl.signal })
      .then((d) => { setData(d); setError(null) })
      .catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return
        if (err instanceof ApiError && err.status === 401) onAuthFail()
        setError(err instanceof Error ? err.message : 'sector rotation load failed')
      })
      .finally(() => { if (!ctrl.signal.aborted) setLoading(false) })
    return () => ctrl.abort()
  }, [benchmark, timeframe, tail, lookback, selectedAsOf, effectiveFrom, refreshKey, onAuthFail])

  useEffect(() => { setPlaying(false) }, [benchmark, timeframe, rangePreset, rangeTo, fromInput])

  useEffect(() => {
    if (!playing) return
    const ms = speed === 0.5 ? 1500 : speed === 1 ? 750 : 350
    const timer = window.setInterval(() => {
      const list = rangeDatesRef.current
      const cur = selectedAsOfRef.current
      if (list.length === 0) { setPlaying(false); return }
      const i = list.indexOf(cur)
      if (i < 0) { setDate(list[0]); return }
      if (i >= list.length - 1) { setPlaying(false); return }
      setDate(list[i + 1])
    }, ms)
    return () => window.clearInterval(timer)
  }, [playing, speed])

  const resetZoom = useCallback(() => {
    zoomRef.current = { start: 0, end: 100 }
    chartRef.current?.dispatchAction({ type: 'dataZoom', start: 0, end: 100 })
  }, [])

  const dataKey = `${data?.as_of ?? ''}:${timeframe}:${benchmark}`
  useEffect(() => { resetZoom() }, [benchmark, timeframe, tail, lookback, selectedAsOf, effectiveFrom, refreshKey, quadrantFilter, dataKey, resetZoom])

  const onDataZoom = useCallback((event: any) => {
    const batch = event?.batch?.[0] ?? event
    if (typeof batch?.start === 'number' && typeof batch?.end === 'number') {
      zoomRef.current = { start: batch.start, end: batch.end }
    }
  }, [])
  const onChartReady = useCallback((chart: any) => {
    if (!chart) { chartRef.current = null; return }
    chartRef.current = chart
    chart.off('dataZoom', onDataZoom)
    chart.on('dataZoom', onDataZoom)
  }, [onDataZoom])

  const zoomBy = (factor: number) => {
    const { start, end } = zoomRef.current
    const span = Math.max(1, end - start)
    const nextSpan = clamp(span / factor, 8, 100)
    const center = (start + end) / 2
    const nextStart = clamp(center - nextSpan / 2, 0, 100 - nextSpan)
    const next = { start: nextStart, end: nextStart + nextSpan }
    zoomRef.current = next
    chartRef.current?.dispatchAction({ type: 'dataZoom', start: next.start, end: next.end })
  }

  const allSectors = useMemo(() => ((data?.sectors as Json[] | undefined) ?? []), [data])
  const searchSectors = useMemo(() => {
    const needle = sectorQuery.trim().toLowerCase()
    if (!needle) return allSectors
    return allSectors.filter((s: Json) => `${String(s.name)} ${String(s.symbol)}`.toLowerCase().includes(needle))
  }, [allSectors, sectorQuery])
  const visibleSectors = useMemo(() => allSectors.filter((s: Json) => {
    const sym = String(s.symbol)
    if (hidden.has(sym)) return false
    if (soloSymbol && sym !== soloSymbol) return false
    if (quadrantFilter && String((s.current as Json | undefined)?.quadrant || '') !== quadrantFilter) return false
    return true
  }), [allSectors, hidden, soloSymbol, quadrantFilter])

  const activeFocus = soloSymbol || hoverSymbol || focusSymbol
  const bounds = useMemo(() => computeBounds(visibleSectors), [visibleSectors])
  const boundsRef = useRef(bounds)
  boundsRef.current = bounds

  const smartLabels = useMemo(() => {
    if (showAllLabels || visibleSectors.length <= 12) return new Set(visibleSectors.map((s: Json) => String(s.symbol)))
    const byX = [...visibleSectors].sort((a: Json, b: Json) => Number((b.current as Json)?.x ?? 0) - Number((a.current as Json)?.x ?? 0))
    const byY = [...visibleSectors].sort((a: Json, b: Json) => Number((b.current as Json)?.y ?? 0) - Number((a.current as Json)?.y ?? 0))
    const out = new Set<string>()
    for (const s of [...byX.slice(0, 3), ...byX.slice(-3), ...byY.slice(0, 3), ...byY.slice(-3)]) out.add(String(s.symbol))
    if (activeFocus) out.add(activeFocus)
    return out
  }, [visibleSectors, showAllLabels, activeFocus])

  const fitSelected = () => {
    if (!activeFocus) return
    const sector = visibleSectors.find((s: Json) => String(s.symbol) === activeFocus)
    if (!sector) return
    const b = boundsRef.current
    const pts: { x: number; y: number }[] = []
    const cur = (sector.current as Json | undefined) ?? {}
    if (cur.x != null && cur.y != null) pts.push({ x: Number(cur.x), y: Number(cur.y) })
    for (const p of ((sector.tail as Json[] | undefined) ?? [])) pts.push({ x: Number(p.x), y: Number(p.y) })
    if (pts.length === 0) return
    const xs = pts.map((p) => p.x); const ys = pts.map((p) => p.y)
    const xPad = Math.max(0.6, (Math.max(...xs) - Math.min(...xs)) * 0.25)
    const yPad = Math.max(0.6, (Math.max(...ys) - Math.min(...ys)) * 0.25)
    const xLo = clamp(Math.min(...xs) - xPad, b.xMin, b.xMax)
    const xHi = clamp(Math.max(...xs) + xPad, b.xMin, b.xMax)
    const yLo = clamp(Math.min(...ys) - yPad, b.yMin, b.yMax)
    const yHi = clamp(Math.max(...ys) + yPad, b.yMin, b.yMax)
    const pct = (v: number, lo: number, hi: number) => hi > lo ? ((v - lo) / (hi - lo)) * 100 : 0
    let start = clamp(Math.min(pct(xLo, b.xMin, b.xMax), pct(yLo, b.yMin, b.yMax)), 0, 99)
    let end = clamp(Math.max(pct(xHi, b.xMin, b.xMax), pct(yHi, b.yMin, b.yMax)), 1, 100)
    if (end - start < 8) {
      const center = (start + end) / 2
      start = clamp(center - 4, 0, 92)
      end = start + 8
    }
    zoomRef.current = { start, end }
    chartRef.current?.dispatchAction({ type: 'dataZoom', start, end })
  }

  const chartOption = useMemo(() => {
    const { xMin, xMax, yMin, yMax } = bounds
    const series: any[] = [{
      type: 'scatter', name: 'quadrants', data: [], silent: true, symbolSize: 0, z: 0,
      markLine: {
        silent: true, symbol: 'none', animation: false,
        lineStyle: { color: '#475569', width: 1, type: 'solid' }, label: { show: false },
        data: [{ xAxis: 100 }, { yAxis: 100 }],
      },
      markArea: {
        silent: true, animation: false,
        label: { show: true, position: 'insideTopLeft', color: '#64748b', fontSize: 11, fontWeight: 'bold' },
        data: [
          [{ coord: [xMin, 100], itemStyle: { color: 'rgba(56,189,248,0.06)' }, label: { formatter: 'IMPROVING' } }, { coord: [100, yMax] }],
          [{ coord: [100, 100], itemStyle: { color: 'rgba(34,197,94,0.06)' }, label: { formatter: 'LEADING' } }, { coord: [xMax, yMax] }],
          [{ coord: [xMin, yMin], itemStyle: { color: 'rgba(244,63,94,0.06)' }, label: { formatter: 'LAGGING' } }, { coord: [100, 100] }],
          [{ coord: [100, yMin], itemStyle: { color: 'rgba(245,158,11,0.06)' }, label: { formatter: 'WEAKENING' } }, { coord: [xMax, 100] }],
        ],
      },
    }]
    for (const s of visibleSectors) {
      const sym = String(s.symbol)
      const color = String(s.color || '#38bdf8')
      const name = String(s.name || sym)
      const isFocused = activeFocus === sym
      const dimmed = Boolean(activeFocus && !isFocused)
      const showLabel = smartLabels.has(sym)
      const tailPoints = ((s.tail as Json[] | undefined) ?? [])
      if (tailPoints.length > 0) {
        series.push({
          type: 'line', name: `${name}-tail`, showSymbol: false, z: isFocused ? 4 : 2, tooltip: { show: false },
          lineStyle: {
            color, width: isFocused ? 3 : 1.3,
            opacity: dimmed ? 0.08 : (isFocused ? 1 : 0.35),
          },
          itemStyle: { color },
          data: tailPoints.map((p: Json) => ({ value: [Number(p.x), Number(p.y)], date: p.date, close: p.close, sectorName: name })),
        })
      }
      const cur = (s.current as Json | undefined) ?? {}
      series.push({
        type: 'scatter', name, z: isFocused ? 6 : 3,
        symbolSize: isFocused ? 14 : (dimmed ? 6 : 9),
        itemStyle: { color, opacity: dimmed ? 0.35 : 1, borderColor: '#0f172a', borderWidth: isFocused ? 2 : 1.2 },
        label: {
          show: showLabel && !dimmed,
          formatter: name,
          position: 'top',
          color,
          fontSize: 10,
          fontWeight: isFocused ? 700 : 600,
        },
        labelLayout: { hideOverlap: true },
        emphasis: { scale: 1.5, label: { show: true, formatter: name, color, fontSize: 11 } },
        data: [{
          value: [Number(cur.x), Number(cur.y)], date: cur.date, close: cur.close,
          sectorName: name, sectorSymbol: sym, quadrant: cur.quadrant,
          returns: s.returns, change_pct: s.change_pct,
        }],
      })
    }
    return {
      backgroundColor: 'transparent',
      animation: false,
      grid: { left: 58, right: 26, top: 22, bottom: 48 },
      xAxis: {
        type: 'value', name: 'Trend (RS-Ratio)', nameLocation: 'middle', nameGap: 30,
        min: xMin, max: xMax, axisLabel: { color: '#94a3b8', fontSize: 10 },
        nameTextStyle: { color: '#94a3b8', fontSize: 11 },
        splitLine: { lineStyle: { color: '#1e293b' } }, axisLine: { lineStyle: { color: '#334155' } },
      },
      yAxis: {
        type: 'value', name: 'Momentum (RS-Momentum)', nameLocation: 'middle', nameGap: 42,
        min: yMin, max: yMax, axisLabel: { color: '#94a3b8', fontSize: 10 },
        nameTextStyle: { color: '#94a3b8', fontSize: 11 },
        splitLine: { lineStyle: { color: '#1e293b' } }, axisLine: { lineStyle: { color: '#334155' } },
      },
      dataZoom: [{
        type: 'inside', xAxisIndex: 0, yAxisIndex: 0, filterMode: 'none',
        start: zoomRef.current.start, end: zoomRef.current.end,
        zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false,
      }],
      tooltip: {
        trigger: 'item', backgroundColor: '#0f172a', borderColor: '#334155',
        textStyle: { color: '#e2e8f0', fontSize: 11 },
        formatter: (params: any) => {
          const d = params?.data ?? {}
          if (!d.sectorName) return ''
          const r = d.returns ?? {}
          const value = Array.isArray(d.value) ? d.value : []
          return [
            `<b>${d.sectorName}</b>${d.sectorSymbol ? ` · ${d.sectorSymbol}` : ''}`,
            d.date ? String(d.date) : '',
            `Trend ${fmtNum(value[0], 2)} · Momentum ${fmtNum(value[1], 2)}`,
            d.quadrant ? `Quadrant: ${d.quadrant}` : '',
            `1D ${fmtPctOrDash(r.d1)} · 1W ${fmtPctOrDash(r.w1)} · 1M ${fmtPctOrDash(r.m1)}`,
            r.since_from != null ? `Range ${fmtPctOrDash(r.since_from)} (${fmtPctOrDash(r.relative_since_from)} vs bench)` : '',
          ].filter(Boolean).join('<br/>')
        },
      },
      series,
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visibleSectors, bounds, activeFocus, smartLabels])

  const benchmarks = (data?.benchmarks as Json[] | undefined) ?? []
  const bits = (data?.summary as Json | undefined) ?? {}
  const dateRange = (data?.date_range as Json | undefined) ?? {}
  const allVisible = allSectors.length > 0 && hidden.size === 0

  function stepPrev() {
    setPlaying(false)
    const i = rangeDates.indexOf(selectedAsOf)
    if (i > 0) setDate(rangeDates[i - 1])
  }

  function stepNext() {
    setPlaying(false)
    const i = rangeDates.indexOf(selectedAsOf)
    if (i >= 0 && i < rangeDates.length - 1) setDate(rangeDates[i + 1])
  }

  function togglePlay() {
    if (playing) { setPlaying(false); return }
    if (rangeDates.length === 0) return
    if (selectedIdx >= rangeDates.length - 1) setDate(rangeDates[0])
    setPlaying(true)
  }

  function goLatest() {
    setPlaying(false)
    setDate(effectiveRangeTo)
  }

  function toggleSector(sym: string) {
    setHidden((prev) => {
      const next = new Set(prev)
      if (next.has(sym)) next.delete(sym)
      else next.add(sym)
      return next
    })
  }

  function focusSector(sym: string) {
    setHidden((prev) => {
      if (!prev.has(sym)) return prev
      const next = new Set(prev)
      next.delete(sym)
      return next
    })
    setFocusSymbol((cur) => (cur === sym ? null : sym))
    if (soloSymbol && soloSymbol !== sym) setSoloSymbol(null)
  }

  function soloSector(sym: string) {
    setHidden((prev) => {
      if (!prev.has(sym)) return prev
      const next = new Set(prev)
      next.delete(sym)
      return next
    })
    setSoloSymbol((cur) => (cur === sym ? null : sym))
    setFocusSymbol(null)
  }

  function clearFocus() {
    setFocusSymbol(null)
    setSoloSymbol(null)
    setHoverSymbol(null)
  }

  const filteredTooltip = quadrantFilter ? `${quadrantFilter} only` : null

  return (
    <div className="space-y-4">
      {error && <div className="rounded border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">{error}</div>}
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
        <span>
          Relative Rotation Graph · EOD source: {String(data?.source || 'NSE ind_close_all')} · as of {String(data?.as_of || '—')}
          {data?.benchmark ? ` · benchmark ${String((data.benchmark as Json).name)} (${fmtNum((data.benchmark as Json).close, 2)} · ${fmtPctOrDash((data.benchmark as Json).change_pct)})` : ''}
        </span>
        <button onClick={() => setRefreshKey((k) => k + 1)}
          className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800">Refresh</button>
      </div>

      {loading && !data ? <div className="text-sm text-slate-400">Loading sector rotation…</div> : null}

      <div className="flex flex-col gap-4 lg:flex-row">
        <div className="w-full shrink-0 space-y-3 lg:w-72">
          <Panel title="RRG Settings">
            <div className="space-y-3 text-xs">
              <label className="block">
                <span className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500">Benchmark</span>
                <select value={benchmark} onChange={(e) => setBenchmark(e.target.value)}
                  className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-slate-200">
                  {(benchmarks.length ? benchmarks : [{ symbol: 'NIFTY', name: 'Nifty 50' }]).map((b: Json) => (
                    <option key={String(b.symbol)} value={String(b.symbol)}>{String(b.name)}</option>
                  ))}
                </select>
              </label>
              <div>
                <span className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500">Timeframe</span>
                <div className="inline-flex w-full rounded border border-slate-700 p-0.5">
                  {(['daily', 'weekly'] as const).map((tf) => (
                    <button key={tf} onClick={() => {
                      setTimeframe(tf); setDate(''); setRangeTo(''); setFromInput(''); setRangePreset('6M'); setPlaying(false)
                    }}
                      className={`flex-1 rounded px-2 py-1 capitalize ${timeframe === tf ? 'bg-sky-500/20 text-sky-300' : 'text-slate-400 hover:text-slate-200'}`}>{tf}</button>
                  ))}
                </div>
              </div>
              <div>
                <span className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500">Tail length: {tail}</span>
                <input type="range" min={1} max={12} value={tail} onChange={(e) => setTail(Number(e.target.value))}
                  className="w-full accent-sky-400" />
              </div>
              <label className="block">
                <span className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500">Lookback (RS normalization)</span>
                <select value={lookback} onChange={(e) => setLookback(Number(e.target.value))}
                  className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-slate-200">
                  {[10, 20, 40, 60].map((v) => <option key={v} value={v}>{v} periods</option>)}
                </select>
              </label>
              <label className="block">
                <span className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500">Range</span>
                <select value={rangePreset} onChange={(e) => {
                  const p = e.target.value as RangePreset
                  setRangePreset(p)
                  setPlaying(false)
                  if (p !== 'Custom') setFromInput('')
                }} className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-slate-200">
                  <option value="1M">1 Month</option>
                  <option value="3M">3 Months</option>
                  <option value="6M">6 Months</option>
                  <option value="YTD">YTD</option>
                  <option value="1Y">1 Year</option>
                  <option value="All">All</option>
                  <option value="Custom">Custom</option>
                </select>
              </label>
              <div className="grid grid-cols-2 gap-2">
                <label className="block">
                  <span className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500">From</span>
                  <input type="date" value={effectiveFrom} min={periodDates[0] || undefined} max={effectiveRangeTo || undefined}
                    onChange={(e) => {
                      const v = e.target.value
                      setRangePreset('Custom')
                      setFromInput(v)
                      setPlaying(false)
                      if (v && effectiveRangeTo && v > effectiveRangeTo) setRangeTo('')
                    }}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200" />
                </label>
                <label className="block">
                  <span className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500">To</span>
                  <input type="date" value={effectiveRangeTo} min={periodDates[0] || undefined} max={latestDate || undefined}
                    onChange={(e) => {
                      const v = e.target.value
                      setPlaying(false)
                      setRangeTo(v === latestDate ? '' : v)
                      if (v && effectiveFrom && v < effectiveFrom) { setRangePreset('6M'); setFromInput('') }
                      if (v && date && date > v) setDate(v)
                    }}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200" />
                </label>
              </div>
              <label className="block">
                <span className="mb-1 block text-[10px] uppercase tracking-wider text-slate-500">As of</span>
                <select value={selectedAsOf} onChange={(e) => { setPlaying(false); setDate(e.target.value) }}
                  className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-slate-200">
                  {[...rangeDates].reverse().map((d) => <option key={d} value={d}>{d}</option>)}
                  {selectedAsOf && !rangeDates.includes(selectedAsOf) && <option value={selectedAsOf}>{selectedAsOf}</option>}
                </select>
              </label>
            </div>
          </Panel>

          <Panel title="Sectors" right={
            <div className="flex gap-2 text-[11px]">
              <button onClick={() => setHidden(new Set())} className="text-sky-400 hover:underline">Show all</button>
              <button onClick={() => setHidden(new Set(allSectors.map((s: Json) => String(s.symbol))))} className="text-slate-400 hover:underline">Hide all</button>
            </div>
          }>
            <label className="mb-1.5 flex items-center gap-2 text-xs text-slate-300">
              <input type="checkbox" checked={allVisible}
                onChange={(e) => setHidden(e.target.checked ? new Set() : new Set(allSectors.map((s: Json) => String(s.symbol))))} />
              All Sectors
            </label>
            <label className="mb-2 flex items-center gap-2 text-xs text-slate-300">
              <input type="checkbox" checked={showAllLabels} onChange={(e) => setShowAllLabels(e.target.checked)} />
              Show all labels
            </label>
            <input value={sectorQuery} onChange={(e) => setSectorQuery(e.target.value)} placeholder="Filter sectors…"
              className="mb-2 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 placeholder:text-slate-600" />
            <div className="mb-1 text-[10px] text-slate-500">Click name to focus · double-click to solo</div>
            <div className="max-h-[330px] space-y-1 overflow-y-auto pr-1">
              {searchSectors.map((s: Json) => {
                const sym = String(s.symbol)
                const checked = !hidden.has(sym)
                const cur = (s.current as Json | undefined) ?? {}
                const focused = focusSymbol === sym || soloSymbol === sym
                return (
                  <div key={sym} className={`flex items-center gap-2 rounded px-1 py-0.5 text-xs ${focused ? 'bg-sky-500/10 ring-1 ring-inset ring-sky-500/30' : 'hover:bg-slate-800/40'}`}
                    onMouseEnter={() => setHoverSymbol(sym)} onMouseLeave={() => setHoverSymbol((h) => h === sym ? null : h)}>
                    <input type="checkbox" checked={checked} onChange={() => toggleSector(sym)} />
                    <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: String(s.color || '#38bdf8') }} />
                    <button onClick={() => focusSector(sym)} onDoubleClick={() => soloSector(sym)}
                      className="min-w-0 flex-1 truncate text-left text-slate-200"
                      title={`${String(s.name)} · ${String(cur.quadrant || '')}`}>
                      {String(s.name)}
                    </button>
                    {soloSymbol === sym && <span className="text-[9px] uppercase text-sky-300">solo</span>}
                    <span className="shrink-0 text-[10px] text-slate-500">{String(cur.quadrant || '')}</span>
                  </div>
                )
              })}
            </div>
            {data && ((data.insufficient as Json[] | undefined) ?? []).length > 0 && (
              <div className="mt-2 text-[10px] text-slate-500">
                Insufficient history: {((data.insufficient as Json[]) ?? []).map((x: Json) => String(x.name)).join(', ')}
              </div>
            )}
          </Panel>
        </div>

        <div className="min-w-0 flex-1 space-y-4">
          <Panel title={`Relative Rotation Graph · ${timeframe} · tail ${tail}`} right={
            <span className="text-[11px] text-slate-500">
              {dateRange.start ? `${String(dateRange.start)} → ${String(dateRange.end)}` : ''}
            </span>
          }>
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <div className="flex flex-wrap items-center gap-1.5">
                {(['Leading', 'Weakening', 'Lagging', 'Improving'] as const).map((q) => (
                  <button key={q} onClick={() => setQuadrantFilter((cur) => cur === q ? null : q)}
                    title={`Filter to ${q} sectors`}
                    className={`rounded-full transition-opacity ${quadrantFilter && quadrantFilter !== q ? 'opacity-40' : ''}`}>
                    <Pill className={`${quadrantTone(q)} ${quadrantFilter === q ? 'ring-2' : ''}`}>{q} {fmtNum(bits[q], 0)}</Pill>
                  </button>
                ))}
                <span className="text-slate-500">Breadth: {fmtNum(bits.advancing, 0)}▲ / {fmtNum(bits.declining, 0)}▼ of {fmtNum(bits.total, 0)}</span>
                {filteredTooltip && (
                  <button onClick={() => setQuadrantFilter(null)} className="rounded border border-sky-500/30 px-1.5 py-0.5 text-sky-300 hover:bg-sky-500/10">
                    {filteredTooltip} ×
                  </button>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-1">
                <button onClick={() => zoomBy(1.25)} title="Zoom in"
                  className="h-6 w-7 rounded border border-slate-700 text-slate-200 hover:bg-slate-800">+</button>
                <button onClick={() => zoomBy(0.8)} title="Zoom out"
                  className="h-6 w-7 rounded border border-slate-700 text-slate-200 hover:bg-slate-800">−</button>
                <button onClick={resetZoom} title="Reset zoom (double-click chart)"
                  className="h-6 rounded border border-slate-700 px-2 text-slate-300 hover:bg-slate-800">100%</button>
                <button onClick={fitSelected} disabled={!activeFocus} title="Zoom to selected sector"
                  className="h-6 rounded border border-slate-700 px-2 text-slate-300 hover:bg-slate-800 disabled:opacity-35">Fit</button>
                {(focusSymbol || soloSymbol) && (
                  <button onClick={clearFocus} className="h-6 rounded border border-sky-500/40 px-2 text-sky-300 hover:bg-sky-500/10">
                    Clear {soloSymbol ? 'solo' : 'focus'}
                  </button>
                )}
              </div>
            </div>
            <div className="mb-2 flex flex-wrap justify-between gap-1 text-[10px] text-slate-500">
              <span>Scroll to zoom · Drag to pan · Double-click chart to reset</span>
              {hasRange && (
                <span>
                  Interval: {effectiveFrom} → {selectedAsOf}
                  {data?.benchmark && (data.benchmark as Json).since_from != null ? ` · ${String((data.benchmark as Json).name)} ${fmtPctOrDash((data.benchmark as Json).since_from)}` : ''}
                </span>
              )}
            </div>
            {rangeDates.length > 0 && (
              <div className="mb-3 rounded border border-slate-800 bg-slate-950/40 px-2.5 py-2">
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <button onClick={stepPrev} disabled={selectedIdx <= 0} title="Previous period"
                    className="rounded border border-slate-700 px-2 py-0.5 text-slate-200 hover:bg-slate-800 disabled:opacity-35">◀</button>
                  <button onClick={togglePlay} title={playing ? 'Pause playback' : 'Play through dates'}
                    className="rounded border border-sky-500/40 px-2 py-0.5 text-sky-300 hover:bg-sky-500/10">
                    {playing ? '⏸ Pause' : '▶ Play'}
                  </button>
                  <button onClick={stepNext} disabled={selectedIdx >= rangeDates.length - 1} title="Next period"
                    className="rounded border border-slate-700 px-2 py-0.5 text-slate-200 hover:bg-slate-800 disabled:opacity-35">▶</button>
                  <select value={speed} onChange={(e) => setSpeed(Number(e.target.value) as 0.5 | 1 | 2)}
                    title="Playback speed"
                    className="rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-[11px] text-slate-300">
                    <option value={0.5}>0.5×</option><option value={1}>1×</option><option value={2}>2×</option>
                  </select>
                  <span className="font-mono text-slate-300">
                    {timeframe === 'daily' ? 'Day' : 'Week'} {selectedIdx + 1} / {rangeDates.length} · {selectedAsOf}
                  </span>
                  <button onClick={goLatest} className="rounded border border-slate-700 px-2 py-0.5 text-slate-400 hover:bg-slate-800">Latest</button>
                </div>
                <input type="range" min={0} max={Math.max(0, rangeDates.length - 1)} value={selectedIdx}
                  disabled={rangeDates.length < 2}
                  onChange={(e) => { setPlaying(false); setDate(rangeDates[Number(e.target.value)]) }}
                  className="mt-1.5 w-full accent-sky-400" />
                <div className="flex justify-between text-[10px] text-slate-500">
                  <span>{rangeDates[0]}</span>
                  <span>{rangeDates[rangeDates.length - 1]}</span>
                </div>
              </div>
            )}
            {visibleSectors.length === 0
              ? <div className="flex h-[420px] items-center justify-center text-sm text-slate-500">{loading ? 'Loading…' : 'No sectors match the current filters.'}</div>
              : <Chart option={chartOption} height={600} onReady={onChartReady} onDoubleClick={resetZoom} />}
          </Panel>

          <Panel title="Sector snapshot">
            {visibleSectors.length === 0 ? <div className="text-sm text-slate-500">No sectors.</div> : (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead className="text-left text-[10px] uppercase tracking-wider text-slate-500">
                    <tr>
                      <th className="py-1">Sector</th><th className="text-right">1D</th><th className="text-right">1W</th>
                      <th className="text-right">1M</th>
                      {hasRange && <><th className="text-right">Range</th><th className="text-right">vs NIFTY</th></>}
                      <th className="text-right">Trend</th><th className="text-right">Momentum</th><th className="text-right">Quadrant</th>
                    </tr>
                  </thead>
                  <tbody>
                    {[...visibleSectors].sort((a: Json, b: Json) => Number((b.current as Json)?.y ?? 0) - Number((a.current as Json)?.y ?? 0)).map((s: Json) => {
                      const cur = (s.current as Json | undefined) ?? {}
                      const r = (s.returns as Json | undefined) ?? {}
                      const focused = activeFocus === String(s.symbol)
                      const since = r.since_from ?? s.since_from
                      const rel = r.relative_since_from ?? s.relative_since_from
                      return (
                        <tr key={String(s.symbol)} onClick={() => focusSector(String(s.symbol))}
                          className={`cursor-pointer border-t border-slate-800/60 ${focused ? 'bg-sky-500/10' : 'hover:bg-slate-800/30'}`}>
                          <td className="py-1">
                            <span className="mr-1.5 inline-block h-2 w-2 rounded-full" style={{ backgroundColor: String(s.color || '#38bdf8') }} />
                            <span className="text-slate-200">{String(s.name)}</span>
                          </td>
                          <td className={`text-right font-mono ${Number(r.d1) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{fmtPctOrDash(r.d1)}</td>
                          <td className={`text-right font-mono ${Number(r.w1) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{fmtPctOrDash(r.w1)}</td>
                          <td className={`text-right font-mono ${Number(r.m1) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{fmtPctOrDash(r.m1)}</td>
                          {hasRange && (
                            <>
                              <td className={`text-right font-mono ${Number(since) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{fmtPctOrDash(since)}</td>
                              <td className={`text-right font-mono ${Number(rel) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{fmtPctOrDash(rel)}</td>
                            </>
                          )}
                          <td className="text-right font-mono text-slate-200">{fmtNum(cur.x, 2)}</td>
                          <td className="text-right font-mono text-slate-200">{fmtNum(cur.y, 2)}</td>
                          <td className="text-right"><Pill className={quadrantTone(String(cur.quadrant || ''))}>{String(cur.quadrant || '—')}</Pill></td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </div>
      </div>
    </div>
  )
}
