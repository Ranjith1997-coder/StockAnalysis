import { Fragment, isValidElement, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createChart, LineSeries } from 'lightweight-charts'
import * as echarts from 'echarts'
import { api, ApiError, epochToIso, fetchCockpit, fetchOpsHealth, fetchResearchGovernance, fetchUpcomingEvents, fmtAge, fmtDateIst, fmtInr, fmtIst, fmtNum, fmtTimeIst, istDay, type GlobalHealth, type Session } from './api'
import {
  compareAlertGroupsByImportance,
  compareAlertsByImportance,
  parseAlertContent,
  type AlertBox,
  type AlertCondition,
  type AlertFactor,
  type AlertLevels,
  type AlertSetup,
} from './alertParse'
import SectorRotationView from './SectorRotationView'

type Tab = 'overview' | 'positions' | 'market' | 'signals' | 'decisions' | 'alerts' | 'research' | 'daily' | 'risk' | 'ops' | 'weights' | 'config' | 'audit' | 'logs'
type Json = Record<string, any>

const TABS: { id: Tab; label: string }[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'positions', label: 'Positions' },
  { id: 'market', label: 'Market' },
  { id: 'signals', label: 'Signals' },
  { id: 'decisions', label: 'Decisions' },
  { id: 'alerts', label: 'Alerts' },
  { id: 'research', label: 'Research' },
  { id: 'daily', label: 'Day Info' },
  { id: 'risk', label: 'Risk' },
  { id: 'ops', label: 'Ops' },
  { id: 'weights', label: 'Weights' },
  { id: 'config', label: 'Config' },
  { id: 'audit', label: 'Audit' },
  { id: 'logs', label: 'Logs' },
]

function tabFromHash(): Tab {
  const raw = window.location.hash.replace(/^#\/?/, '').split('?')[0]
  return TABS.some((t) => t.id === raw) ? (raw as Tab) : 'overview'
}

function navigateTo(setTab: (t: Tab) => void, t: Tab) {
  setTab(t)
  if (window.location.hash !== `#/${t}`) window.location.hash = `#/${t}`
}

const LOG_UNITS = [
  'stockanalysis-market-data',
  'stockanalysis-paper-trading',
  'stockanalysis-analysis-engine',
  'stockanalysis-volatility-engine',
  'stockanalysis-data-gateway',
  'stockanalysis-signal-intelligence',
  'stockanalysis-ui',
]

function logUnitForService(name: string): string {
  const base = String(name || '').split(':')[0]
  const map: Record<string, string> = {
    'market-data': 'stockanalysis-market-data',
    'paper-trading': 'stockanalysis-paper-trading',
    'analysis-engine': 'stockanalysis-analysis-engine',
    'volatility-engine': 'stockanalysis-volatility-engine',
    'data-gateway': 'stockanalysis-data-gateway',
    'signal-intelligence': 'stockanalysis-signal-intelligence',
    'ui': 'stockanalysis-ui',
  }
  return map[base] ?? 'stockanalysis-ui'
}

function todayIst(): string {
  return new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' })
}

function dqTone(dq: string): string {
  if (dq === 'OK') return 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
  if (dq === 'DEGRADED') return 'bg-amber-500/15 text-amber-300 ring-amber-500/30'
  if (dq === 'STALE') return 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
  return 'bg-slate-500/15 text-slate-300 ring-slate-500/30'
}

function phaseLabel(session: any): string {
  const sp = String(session?.session_phase || '').toUpperCase()
  if (['CAS_REFERENCE', 'CAS_ENTRY', 'CAS_MATCH', 'FNO_EXTENDED'].includes(sp)) return 'CAS · F&O EXT'
  if (sp === 'POST_CLOSE') return 'POST-CLOSE'
  if (sp === 'PRE_OPEN') return 'PRE-OPEN'
  if (sp === 'OPEN') return 'OPEN'
  if (sp === 'UNKNOWN') return 'UNKNOWN'
  const p = String(session?.phase || '').toLowerCase()
  if (p === 'post_close') return 'POST-CLOSE'
  if (p === 'pre_open') return 'PRE-OPEN'
  if (p === 'open') return 'OPEN'
  if (p === 'closed') return 'CLOSED'
  return p ? p.toUpperCase().replace(/_/g, '-') : '—'
}

function fmtSpot(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—'
  const n = Number(v)
  return Number.isFinite(n) ? n.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—'
}

function shortExpiry(v: unknown): string {
  const s = String(v || '')
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (!m) return s || '—'
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  return `${m[3]} ${months[Number(m[2]) - 1] ?? m[2]}`
}

function dqDot(dq: string): string {
  if (dq === 'OK') return 'bg-emerald-400'
  if (dq === 'DEGRADED') return 'bg-amber-400'
  if (dq === 'STALE') return 'bg-rose-400'
  return 'bg-slate-500'
}

function toNumOrNull(v: unknown): number | null {
  if (v === null || v === undefined || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

function vixTone(regime: string | null | undefined): string {
  if (regime === 'CALM') return 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
  if (regime === 'NORMAL') return 'bg-sky-500/15 text-sky-300 ring-sky-500/30'
  if (regime === 'ELEVATED') return 'bg-amber-500/15 text-amber-300 ring-amber-500/30'
  if (regime === 'PANIC') return 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
  return 'bg-slate-500/15 text-slate-300 ring-slate-500/30'
}

function ivpTone(label: string | null | undefined): string {
  if (label === 'VERY_LOW' || label === 'LOW') return 'bg-sky-500/15 text-sky-300 ring-sky-500/30'
  if (label === 'HIGH') return 'bg-amber-500/15 text-amber-300 ring-amber-500/30'
  if (label === 'VERY_HIGH') return 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
  return 'bg-slate-500/15 text-slate-300 ring-slate-500/30'
}

function gexTone(regime: string | null | undefined): string {
  if (regime === 'POSITIVE') return 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
  if (regime === 'NEGATIVE') return 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
  return 'bg-slate-500/15 text-slate-300 ring-slate-500/30'
}

function CockpitMetric({ label, value, sub, badge }: { label: string; value: string; sub?: string; badge?: React.ReactNode }) {
  return (
    <div className="rounded border border-slate-800 bg-slate-950/50 p-2">
      <div className="flex items-center justify-between gap-1">
        <span className="text-[10px] uppercase tracking-wide text-slate-500">{label}</span>
        {badge}
      </div>
      <div className="mt-0.5 truncate font-mono text-xs text-slate-100" title={value}>{value}</div>
      {sub && <div className="mt-0.5 truncate text-[10px] text-slate-500" title={sub}>{sub}</div>}
    </div>
  )
}

function Pill({ className = '', children }: { className?: string; children: React.ReactNode }) {
  return (
    <span className={`inline-flex items-center rounded px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${className}`}>
      {children}
    </span>
  )
}

function Card({ title, right, children, className = '' }: { title?: string; right?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <section className={`rounded-lg border border-slate-800 bg-slate-900/60 p-4 ${className}`}>
      {(title || right) && (
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">{title}</h2>
          {right}
        </div>
      )}
      {children}
    </section>
  )
}

function ErrorBanner({ error }: { error: string | null }) {
  if (!error) return null
  return <div className="rounded border border-rose-700 bg-rose-950/50 px-3 py-2 text-sm text-rose-200">{error}</div>
}

function Login({ onLogin }: { onLogin: (session: Session) => void }) {
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await api<Session & { ok: boolean }>('/api/v1/auth/login', {
        method: 'POST', body: JSON.stringify({ password }),
      })
      onLogin({ subject: res.subject, csrf: res.csrf, expires_at: res.expires_at })
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'login failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center p-4">
      <form onSubmit={submit} className="w-full max-w-sm rounded-xl border border-slate-800 bg-slate-900 p-6 shadow-2xl">
        <h1 className="text-lg font-semibold text-slate-100">StockAnalysis</h1>
        <p className="mb-4 text-sm text-slate-400">Operator sign in</p>
        <label className="mb-1 block text-xs uppercase tracking-wider text-slate-400">Password</label>
        <input
          type="password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)}
          className="mb-4 w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 outline-none focus:border-sky-500"
        />
        <ErrorBanner error={error} />
        <button disabled={busy || !password} type="submit"
          className="mt-4 w-full rounded bg-sky-600 px-3 py-2 text-sm font-medium text-white hover:bg-sky-500 disabled:opacity-40">
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  )
}

function useSnapshot(enabled: boolean) {
  const [snapshot, setSnapshot] = useState<Json | null>(null)
  const [connected, setConnected] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const sourceRef = useRef<EventSource | null>(null)

  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    api<Json>('/api/v1/overview').then((overview) => {
      if (!cancelled) setSnapshot((prev: Json | null) => ({ ...(prev ?? {}), overview }))
    }).catch((err) => { if (!cancelled) setError(err instanceof Error ? err.message : 'load failed') })

    const es = new EventSource('/api/v1/stream')
    sourceRef.current = es
    es.onopen = () => { setConnected(true); setError(null) }
    es.addEventListener('snapshot', (ev) => {
      try {
        setSnapshot(JSON.parse((ev as MessageEvent).data))
        setError(null)
      } catch {
        setError('invalid snapshot payload')
      }
    })
    es.onerror = () => { setConnected(false) }
    return () => {
      cancelled = true
      es.close()
      sourceRef.current = null
    }
  }, [enabled])

  return { snapshot, connected, error }
}

function TopBar({ session, snapshot, connected, tab, setTab, onLogout, onAuthFail }: {
  session: Session; snapshot: Json | null; connected: boolean; tab: Tab; setTab: (t: Tab) => void
  onLogout: () => void; onAuthFail: () => void
}) {
  const overview = snapshot?.overview
  const indices: Json[] = overview?.indices ?? []
  const gate = overview?.entry_gate
  const gh = snapshot?.global_health as GlobalHealth | undefined
  const [eventsOpen, setEventsOpen] = useState(false)
  const [upcoming, setUpcoming] = useState<Json | null>(null)
  const [eventsErr, setEventsErr] = useState<string | null>(null)
  const upcomingRows = (upcoming?.events as Json[] | undefined) ?? []

  async function openEvents() {
    setEventsOpen(true); setEventsErr(null)
    try { setUpcoming(await fetchUpcomingEvents(14)) } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setEventsErr(err instanceof Error ? err.message : 'events load failed')
    }
  }
  useEffect(() => {
    if (!eventsOpen) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setEventsOpen(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [eventsOpen])

  async function toggleGate() {
    const next = gate === 'PAUSED' ? 'OPEN' : 'PAUSED'
    const word = next === 'PAUSED' ? 'PAUSE' : 'RESUME'
    const typed = window.prompt(`Type ${word} to ${next === 'PAUSED' ? 'pause new entries' : 'resume entries'}`)
    if (!typed || typed.trim().toUpperCase() !== word) return
    try {
      await api('/api/v1/actions/entry-gate', {
        method: 'POST', headers: { 'X-CSRF-Token': session.csrf },
        body: JSON.stringify({ mode: next, confirm: word }),
      })
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      else window.alert(err instanceof Error ? err.message : 'action failed')
    }
  }

  const ev = gh?.event_today
  const evLabel = ev?.stand_down ? 'STAND-DOWN'
    : ev?.tier && ev.tier !== 'NONE'
      ? (ev.has_tentative ? 'TENTATIVE' : `TIER-${ev.tier}`)
      : 'NONE'
  const opsOk = Boolean(gh?.auth_ok && gh?.backup_ok)
  const opsLabel = opsOk ? 'OK' : (!gh?.auth_ok ? 'AUTH' : 'BACKUP')
  const dataDot = gh?.data_health === 'CLEAN' ? 'bg-emerald-400' : gh?.data_health === 'DEGRADED' ? 'bg-rose-400' : 'bg-slate-500'
  const evDot = ev?.stand_down ? 'bg-rose-400' : ev?.tier && ev.tier !== 'NONE' ? 'bg-amber-400' : 'bg-slate-500'
  const opsDot = opsOk ? 'bg-emerald-400' : 'bg-rose-400'
  const evTitleToday = (ev?.events ?? []).map((e: any) => `${e.event_name} (${e.event_ts_ist})`).join('; ')
  const nextEv = ev?.next_event
  const evFullTitle = [evTitleToday, nextEv ? `Next: ${nextEv.event_name} ${nextEv.event_date}${nextEv.is_tentative ? ' (tentative)' : ''}` : null]
    .filter(Boolean).join(' · ') || 'No scheduled event'

  return (
    <header className="sticky top-0 z-30 select-none border-b border-slate-800/90 bg-[#0b111b] text-slate-200">
      <div className="flex h-10 items-center justify-between gap-3 border-b border-slate-800/60 px-4">
        <div className="flex min-w-0 items-center gap-3">
          <span className="text-sm font-semibold tracking-tight text-white">StockAnalysis</span>
          {overview && (
            <span className="whitespace-nowrap font-mono text-[11px] uppercase tracking-wider text-slate-400 tabular-nums">
              {phaseLabel(overview.session)} <span className="text-slate-600">·</span> {fmtIst(overview.as_of).slice(-8)}
            </span>
          )}
          {overview && (
            <div className={`inline-flex items-center overflow-hidden rounded-md border text-xs ${gate === 'OPEN' ? 'border-emerald-500/30 bg-emerald-950/30' : 'border-rose-500/30 bg-rose-950/30'}`}>
              <span className={`flex items-center gap-1.5 px-2 py-0.5 font-medium ${gate === 'OPEN' ? 'text-emerald-300' : 'text-rose-300'}`}>
                <span className={`h-1.5 w-1.5 rounded-full ${gate === 'OPEN' ? 'bg-emerald-400' : 'bg-rose-400'}`} />
                {gate === 'OPEN' ? 'Entries OPEN' : 'Entries PAUSED'}
              </span>
              <button onClick={() => void toggleGate()}
                className="border-l border-slate-700/60 bg-slate-800/90 px-2 py-0.5 text-slate-100 transition-colors hover:bg-slate-700">
                {gate === 'PAUSED' ? 'Resume' : 'Pause'}
              </button>
            </div>
          )}
          {gh && (
            <div className="hidden items-center divide-x divide-slate-800 rounded-md border border-slate-800/80 bg-slate-900/60 text-xs lg:inline-flex">
              <button onClick={() => navigateTo(setTab, 'ops')}
                title={`Data health ${gh.data_health}${gh.max_gap_sec !== null && gh.max_gap_sec !== undefined ? ` · max gap ${fmtNum(gh.max_gap_sec, 0)}s` : ''}`}
                className="flex items-center gap-1.5 px-2.5 py-1 transition-colors hover:bg-slate-800/70">
                <span className={`h-1.5 w-1.5 rounded-full ${dataDot}`} />
                <span className="text-slate-400">Data</span>
                <span className={`font-medium ${gh.data_health === 'DEGRADED' ? 'text-rose-300' : 'text-slate-200'}`}>{gh.data_health}</span>
              </button>
              <button onClick={() => void openEvents()} title={evFullTitle}
                className="flex items-center gap-1.5 px-2.5 py-1 transition-colors hover:bg-slate-800/70">
                <span className={`h-1.5 w-1.5 rounded-full ${evDot}`} />
                <span className="text-slate-400">Event</span>
                <span className={`font-medium ${ev?.stand_down ? 'text-rose-300' : ev?.tier && ev.tier !== 'NONE' ? 'text-amber-300' : 'text-slate-200'}`}>
                  {evLabel}{nextEv ? ` · ${String(nextEv.event_date).slice(5)}` : ''}
                </span>
                <span className="text-[10px] text-slate-500">▾</span>
              </button>
              <button onClick={() => navigateTo(setTab, 'ops')}
                title={opsOk ? 'Auth and backup OK' : `auth_ok=${gh.auth_ok} backup_ok=${gh.backup_ok}${gh.backup_reason ? ` (${gh.backup_reason})` : ''}`}
                className="flex items-center gap-1.5 px-2.5 py-1 transition-colors hover:bg-slate-800/70">
                <span className={`h-1.5 w-1.5 rounded-full ${opsDot}`} />
                <span className="text-slate-400">Ops</span>
                <span className={`font-medium ${opsOk ? 'text-slate-200' : 'text-rose-300'}`}>{opsLabel}</span>
              </button>
            </div>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2 text-xs">
          {overview?.alert_summary && (
            <button onClick={() => setTab('alerts')}
              className="relative flex items-center gap-1.5 rounded px-2 py-1 text-slate-300 transition-colors hover:bg-slate-800">
              <span>Alerts</span>
              {Number(overview.alert_summary.unread || 0) > 0 && (
                <span className="rounded-full bg-rose-600 px-1.5 text-[10px] font-semibold text-white">
                  {Number(overview.alert_summary.unread)}
                </span>
              )}
              {(overview.alert_summary.highest_unread_priority === 'CRITICAL' ||
                Number(overview.alert_summary.escalation_failed || 0) > 0) && (
                <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-rose-500" />
              )}
            </button>
          )}
          <span className="hidden h-3.5 w-px bg-slate-800 sm:inline-block" />
          <span className="hidden font-mono text-[11px] text-slate-500 tabular-nums sm:inline">{overview?.session?.deployed_sha ?? ''}</span>
          <span className="text-slate-400">{session.subject}</span>
          <button onClick={onLogout}
            className="rounded border border-slate-700/80 px-2.5 py-1 text-slate-300 transition-colors hover:bg-slate-800">
            Sign out
          </button>
        </div>
      </div>
      <div className="flex h-8 items-center justify-between gap-4 border-b border-slate-800/60 bg-[#070b12] px-4 text-xs">
        <div className="flex min-w-0 items-center divide-x divide-slate-800/80 overflow-x-auto font-mono tabular-nums [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          {indices.map((idx) => (
            <button key={String(idx.symbol)} onClick={() => navigateTo(setTab, 'market')}
              className="flex items-center gap-2 whitespace-nowrap px-3 transition-colors first:pl-0 hover:text-white">
              <span className="font-sans text-[11px] font-semibold tracking-wide text-slate-300">{String(idx.symbol)}</span>
              <span className="font-medium text-slate-100">{fmtSpot(idx.spot)}</span>
              <span className={(idx.change_pct ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                {idx.change_pct !== null && idx.change_pct !== undefined ? `${idx.change_pct >= 0 ? '+' : ''}${fmtNum(idx.change_pct, 2)}%` : ''}
              </span>
              <span className="text-[11px] text-slate-500">{shortExpiry(idx.expiry)}</span>
              <span className={`h-1.5 w-1.5 rounded-full ${overview?.session?.phase === 'open' ? dqDot(String(idx.dq)) : 'bg-slate-600'}`} title={overview?.session?.phase === 'open' ? `Data quality: ${String(idx.dq)}` : 'Market closed · final session data'} />
            </button>
          ))}
        </div>
        <div className="hidden shrink-0 items-center gap-2 font-mono text-[11px] text-slate-500 tabular-nums md:flex">
          <span className={`inline-flex items-center gap-1 ${connected ? 'text-emerald-400/90' : 'text-amber-300'}`}>
            <span className={`h-1.5 w-1.5 rounded-full ${connected ? 'bg-emerald-400' : 'bg-amber-300'}`} /> {connected ? 'SSE' : 'RECONNECTING'}
          </span>
          <span>·</span>
          <span>as of {overview?.as_of ? fmtIst(overview.as_of) : '—'}</span>
        </div>
      </div>
      <nav className="flex h-9 items-center gap-0.5 overflow-x-auto px-4 text-xs font-medium [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {TABS.map((t) => (
          <Fragment key={t.id}>
            {t.id === 'ops' && <span className="mx-2 h-4 w-px shrink-0 bg-slate-800" />}
            <button onClick={() => navigateTo(setTab, t.id)}
              className={`inline-flex h-full shrink-0 items-center whitespace-nowrap border-b-2 px-2.5 transition-colors ${tab === t.id
                ? 'border-sky-400 text-sky-300'
                : 'border-transparent text-slate-400 hover:border-slate-700 hover:text-slate-100'}`}>
              {t.label}
            </button>
          </Fragment>
        ))}
      </nav>
      {eventsOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onClick={() => setEventsOpen(false)}>
          <div className="max-h-[80vh] w-full max-w-3xl overflow-auto rounded-lg border border-slate-700 bg-slate-900 p-4 shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-100">Upcoming events · next {upcoming?.days ?? 14} days</h2>
              <button onClick={() => setEventsOpen(false)} className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800">Close</button>
            </div>
            <ErrorBanner error={eventsErr} />
            {!upcoming && !eventsErr && <div className="text-sm text-slate-500">Loading events…</div>}
            {upcoming && upcomingRows.length === 0 && <div className="text-sm text-slate-500">No scheduled events in the next {upcoming.days ?? 14} days.</div>}
            {upcomingRows.length > 0 && (
              <table className="w-full text-sm">
                <thead className="text-left text-xs uppercase text-slate-500">
                  <tr><th className="py-1">Date</th><th>Time IST</th><th>Event</th><th>Region</th><th>Tier</th><th>Flags</th></tr>
                </thead>
                <tbody>
                  {upcomingRows.map((e: Json, i: number) => (
                    <tr key={i} className="border-t border-slate-800/60">
                      <td className="py-1 font-mono text-xs">{String(e.event_date ?? '—')}</td>
                      <td className="font-mono text-xs text-slate-400">{String(e.event_ts_ist ?? '').split(' ')[1] ?? '—'}</td>
                      <td>{String(e.event_name ?? '—')}</td>
                      <td className="text-xs text-slate-400">{String(e.region ?? '—')}</td>
                      <td>T{e.tier}</td>
                      <td className="space-x-1">
                        {e.stand_down_intraday && <Pill className="bg-rose-500/15 text-rose-300 ring-rose-500/30">STAND-DOWN</Pill>}
                        {e.is_tentative && <Pill className="bg-amber-500/15 text-amber-300 ring-amber-500/30">TENTATIVE</Pill>}
                        {!e.stand_down_intraday && !e.is_tentative && <span className="text-slate-500">—</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}
    </header>
  )
}

function PulseMoverTable({ title, side, rows, onPick, rankDelta }: {
  title: string; side: 'gainers' | 'losers'; rows: Json[]
  onPick: (sym: string, side: 'gainers' | 'losers') => void
  rankDelta: (sym: string, side: 'gainers' | 'losers') => number | 'new' | null
}) {
  return (
    <div>
      <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">{title}</div>
      {rows.length === 0 ? <div className="text-sm text-slate-500">No {side} in this snapshot.</div> : (
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase text-slate-500">
            <tr><th className="py-1">#</th><th>Symbol</th><th className="text-right">LTP</th><th className="text-right">Chg %</th><th></th></tr>
          </thead>
          <tbody>
            {rows.map((m: Json, i: number) => {
              const chg = Number(m.chg_pct ?? 0)
              const delta = rankDelta(String(m.symbol), side)
              const width = Math.min(100, Math.abs(chg) * 12)
              return (
                <tr key={String(m.symbol)} className="cursor-pointer border-t border-slate-800/60 hover:bg-slate-800/30"
                  onClick={() => onPick(String(m.symbol), side)}>
                  <td className="py-1 text-slate-500">{i + 1}</td>
                  <td className="font-medium text-slate-100">
                    {String(m.symbol)}
                    {delta === 'new' ? <span className="ml-1 text-[10px] text-sky-400">new</span> :
                      delta !== null && delta !== 0 ? <span className={`ml-1 text-[10px] ${delta > 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{delta > 0 ? '▲' : '▼'}{Math.abs(delta)}</span> : null}
                  </td>
                  <td className="text-right font-mono">{fmtNum(m.ltp, 2)}</td>
                  <td className={`text-right font-mono ${chg >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{chg >= 0 ? '+' : ''}{fmtNum(chg, 2)}%</td>
                  <td className="w-24 pl-2">
                    <div className="h-1.5 rounded bg-slate-800"><div className={`h-1.5 rounded ${chg >= 0 ? 'bg-emerald-500' : 'bg-rose-500'}`} style={{ width: `${width}%` }} /></div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </div>
  )
}

function OverviewPage({ snapshot, onOpenMarket }: {
  snapshot: Json | null; onOpenMarket: (symbol: string) => void
}) {
  const o = snapshot?.overview
  const pulseMeta = (o?.pulse_meta as Json | null | undefined) ?? null
  const latestId = pulseMeta?.latest_id
  const today = todayIst()
  const [dayData, setDayData] = useState<Json | null>(null)
  const [pulseStock, setPulseStock] = useState<Json | null>(null)
  const [liveGlobal, setLiveGlobal] = useState<Json | null>(null)

  useEffect(() => {
    const day = (pulseMeta?.date as string | undefined) || today
    let ignore = false
    api<Json>(`/api/v1/pulse/day?date=${encodeURIComponent(day)}`)
      .then((d) => { if (!ignore) setDayData(d) })
      .catch(() => { if (!ignore) setDayData(null) })
    return () => { ignore = true }
  }, [latestId, pulseMeta?.date, today])

  useEffect(() => {
    let ignore = false
    const loadLive = () => {
      api<Json>('/api/v1/market/live-global')
        .then((d) => { if (!ignore) setLiveGlobal(d) })
        .catch(() => { /* keep previous */ })
    }
    loadLive()
    const timer = window.setInterval(loadLive, 30000)
    return () => { ignore = true; window.clearInterval(timer) }
  }, [])

  const snaps = useMemo(() => ((dayData?.snapshots as Json[] | undefined) ?? []), [dayData])
  const lastIdx = snaps.length - 1
  const current = lastIdx >= 0 ? snaps[lastIdx] : null
  const prevSnap = lastIdx > 0 ? snaps[lastIdx - 1] : null
  function indexSeries(symbol: string): number[] {
    const out: number[] = []
    for (const snap of snaps) {
      const hit = ((snap.indices as Json[] | undefined) ?? []).find((i: Json) => i.symbol === symbol)
      if (hit && typeof hit.ltp === 'number') out.push(hit.ltp)
    }
    return out
  }
  function rankDelta(sym: string, side: 'gainers' | 'losers'): number | 'new' | null {
    if (!prevSnap) return null
    const prevList = ((prevSnap[side] as Json[] | undefined) ?? []).map((m: Json) => String(m.symbol))
    const nowList = ((current?.[side] as Json[] | undefined) ?? []).map((m: Json) => String(m.symbol))
    const prevIdx = prevList.indexOf(sym)
    if (prevIdx < 0) return 'new'
    return prevIdx - nowList.indexOf(sym)
  }
  function pickMover(sym: string, side: 'gainers' | 'losers') {
    const series: number[] = []
    for (const snap of snaps) {
      const hit = ((snap[side] as Json[] | undefined) ?? []).find((m: Json) => m.symbol === sym)
      if (hit && typeof hit.chg_pct === 'number') series.push(hit.chg_pct)
    }
    const latest = current ? ((current[side] as Json[] | undefined) ?? []).find((m: Json) => m.symbol === sym) ?? null : null
    setPulseStock({ symbol: sym, series, latest, side })
  }

  if (!o) return <div className="text-sm text-slate-400">Loading overview…</div>
  const account = o.account ?? {}
  const positions: Json[] = snapshot?.positions?.positions ?? []
  const services: Json[] = o.services ?? []
  const gainers = (current?.gainers as Json[] | undefined) ?? []
  const losers = (current?.losers as Json[] | undefined) ?? []
  const breadth = (current?.breadth as Json | undefined) ?? null
  const adv = Number(breadth?.advances ?? 0), dec = Number(breadth?.declines ?? 0), unc = Number(breadth?.unchanged ?? 0)
  const breadthTotal = Math.max(1, adv + dec + unc)

  return (
    <div className="space-y-4">
      <Card title="Market Pulse" right={
        o.session?.phase === 'open'
          ? <Pill className="bg-emerald-500/15 text-emerald-300 ring-emerald-500/30">
              LIVE · updated {current ? fmtAge(Math.max(0, (Date.now() - new Date(String(current.ts)).getTime()) / 1000)) : '—'}
            </Pill>
          : <Pill className="bg-slate-600/20 text-slate-300 ring-slate-600/40">
              Market closed · final snapshot {current ? fmtTimeIst(String(current.ts)) : '—'}
            </Pill>
      }>
        {(o.indices ?? []).length === 0 && <div className="text-sm text-slate-500">No index data.</div>}
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {(o.indices ?? []).map((idx: Json) => {
            const ltp = idx.spot
            const chg = idx.change_pct
            const series = indexSeries(String(idx.symbol))
            const chgNum = chg === null || chg === undefined ? null : Number(chg)
            return (
              <button key={String(idx.symbol)} onClick={() => onOpenMarket(String(idx.symbol))}
                className="rounded border border-slate-800 bg-slate-950/50 p-3 text-left hover:border-slate-600">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-semibold text-slate-100">{String(idx.symbol)}</span>
                  {o.session?.phase === 'open'
                    ? <Pill className={dqTone(String(idx.dq))}>{String(idx.dq)}</Pill>
                    : <Pill className="bg-slate-600/20 text-slate-300 ring-slate-600/40">FINAL</Pill>}
                </div>
                <div className="mt-1 flex items-baseline gap-2">
                  <span className="text-xl font-semibold">{fmtSpot(ltp)}</span>
                  {chgNum !== null && (
                    <span className={chgNum >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                      {chgNum >= 0 ? '+' : ''}{fmtNum(chgNum, 2)}%
                    </span>
                  )}
                </div>
                {series.length > 1 && <div className="mt-1"><Sparkline points={series} /></div>}
                <div className="mt-1 text-[11px] text-slate-500">
                  exp {String(idx.expiry || '—')} · DTE {idx.dte_business ?? '—'} · IV {fmtNum(idx.atm_iv, 1)}{o.session?.phase === 'open' ? ` · agg ${fmtAge(idx.agg_age_s)}` : ' · final'}
                </div>
              </button>
            )
          })}
          {o.india_vix && (() => {
            const vix = o.india_vix as Json
            const chg = toNumOrNull(vix.change_pct)
            return (
              <div className="rounded border border-slate-800 bg-slate-950/50 p-3">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-semibold text-slate-100">INDIA VIX</span>
                  <Pill className={vixTone(String(vix.regime || ''))}>{String(vix.regime || '—')}</Pill>
                </div>
                <div className="mt-1 flex items-baseline gap-2">
                  <span className="text-xl font-semibold">{fmtNum(vix.spot, 2)}</span>
                  {chg !== null && (
                    <span className={chg >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                      {chg >= 0 ? '+' : ''}{fmtNum(chg, 2)}%
                    </span>
                  )}
                </div>
                <div className="mt-1 text-[11px] text-slate-500">India volatility gauge</div>
                <div className="mt-1 text-[11px] text-slate-500">
                  prev {fmtNum(vix.prev_close, 2)} · updated {fmtAge(vix.age_s as number | null)}
                </div>
              </div>
            )
          })()}
        </div>
        {breadth && (
          <div className="mt-3 flex flex-wrap items-center gap-3 text-xs text-slate-400">
            <span>Breadth</span>
            <div className="flex h-2 w-64 overflow-hidden rounded bg-slate-800">
              <div className="bg-emerald-500" style={{ width: `${(adv / breadthTotal) * 100}%` }} />
              <div className="bg-rose-500" style={{ width: `${(dec / breadthTotal) * 100}%` }} />
              <div className="bg-slate-600" style={{ width: `${(unc / breadthTotal) * 100}%` }} />
            </div>
            <span className="text-emerald-400">Adv {adv}</span>
            <span className="text-rose-400">Dec {dec}</span>
            <span className="text-slate-500">Unch {unc}</span>
          </div>
        )}
        {snaps.length === 0 && (
          <div className="mt-2 text-xs text-slate-500">
            Pulse snapshots start from the next 5-min intraday cycle — showing live index data as fallback.
          </div>
        )}
        {snaps.length > 0 && o.session?.phase !== 'open' && (
          <div className="mt-2 text-[11px] text-slate-500">
            Indian market closed — indices, movers and breadth are the final session snapshot ({current ? fmtTimeIst(String(current.ts)) : '—'}). World markets and commodities below stay live.
          </div>
        )}
      </Card>

      <Card title="Index options cockpit" right={
        <span className="text-[11px] text-slate-500">Click an index to open the live chain</span>
      }>
        {((o.indices as Json[] | undefined) ?? []).length === 0
          ? <div className="text-sm text-slate-500">No options data.</div>
          : (
            <div className="grid gap-3 xl:grid-cols-3">
              {((o.indices as Json[] | undefined) ?? []).map((idx: Json) => {
                const symbol = String(idx.symbol)
                const chg = toNumOrNull(idx.change_pct)
                const spot = toNumOrNull(idx.spot)
                const atmIv = toNumOrNull(idx.atm_iv)
                const ivp = toNumOrNull(idx.ivp)
                const ivpLabel = idx.ivp_label ? String(idx.ivp_label) : null
                const straddle = toNumOrNull(idx.straddle)
                const exp1d = toNumOrNull(idx.exp_move_1d)
                const sigma = toNumOrNull(idx.exp_move_sigma)
                const low = toNumOrNull(idx.exp_move_low)
                const high = toNumOrNull(idx.exp_move_high)
                const pcr = toNumOrNull(idx.pcr)
                const maxPain = toNumOrNull(idx.max_pain)
                const maxCe = toNumOrNull(idx.max_oi_ce_strike)
                const maxPe = toNumOrNull(idx.max_oi_pe_strike)
                const basis = toNumOrNull(idx.basis)
                const future = toNumOrNull(idx.future_ltp)
                const gexRegime = idx.gex_regime ? String(idx.gex_regime) : null
                const gexTotal = toNumOrNull(idx.gex_total)
                const gexFlip = toNumOrNull(idx.gex_flip_level)
                const skew = toNumOrNull(idx.iv_skew)
                const ivCe = toNumOrNull(idx.atm_iv_ce)
                const ivPe = toNumOrNull(idx.atm_iv_pe)
                const mpDev = maxPain && spot ? ((spot - maxPain) / maxPain) * 100 : null
                return (
                  <button key={symbol} onClick={() => onOpenMarket(symbol)}
                    className="rounded border border-slate-800/50 bg-slate-900/50 p-3 text-left hover:border-slate-600">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-baseline gap-2">
                        <span className="text-base font-semibold text-slate-100">{symbol}</span>
                        <span className="font-mono text-sm text-slate-200">{fmtSpot(spot)}</span>
                        {chg !== null && (
                          <span className={`text-xs font-mono ${chg >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                            {chg >= 0 ? '+' : ''}{fmtNum(chg, 2)}%
                          </span>
                        )}
                      </div>
                      {o.session?.phase === 'open'
                        ? <Pill className={dqTone(String(idx.dq))}>{String(idx.dq)}</Pill>
                        : <Pill className="bg-slate-600/20 text-slate-300 ring-slate-600/40">FINAL</Pill>}
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-2 text-[11px] text-slate-500">
                      <span>exp {String(idx.expiry || '—')}</span>
                      <span>· DTE {idx.dte_business ?? '—'}</span>
                      <span>· ATM {fmtNum(idx.atm_strike, 0)}</span>
                      <span>· {o.session?.phase === 'open' ? `agg ${fmtAge(idx.agg_age_s as number | null)}` : 'final data'}</span>
                    </div>
                    <div className="mt-2 grid grid-cols-2 gap-2">
                      <CockpitMetric label="ATM IV" value={atmIv !== null ? `${fmtNum(atmIv, 1)}%` : '—'}
                        badge={ivpLabel ? <Pill className={ivpTone(ivpLabel)}>{ivpLabel}</Pill> : undefined}
                        sub={ivp !== null ? `IVP ${fmtNum(ivp, 0)} · ${ivpLabel || '—'}` : 'IV percentile —'} />
                      <CockpitMetric label="PCR" value={pcr !== null ? fmtNum(pcr, 2) : '—'} sub="live OI PCR (CE/PE)" />
                      <CockpitMetric label="Max pain" value={maxPain !== null ? fmtNum(maxPain, 0) : '—'}
                        sub={mpDev !== null ? `${mpDev >= 0 ? '+' : ''}${fmtNum(mpDev, 2)}% vs spot` : 'deviation —'} />
                      <CockpitMetric label="Exp. move (1D)" value={exp1d !== null ? `±${fmtNum(exp1d, 0)}` : '—'}
                        sub={sigma !== null ? `life ±${fmtNum(sigma, 0)} · ${fmtNum(low, 0)}–${fmtNum(high, 0)}` : (straddle !== null ? `straddle ${fmtNum(straddle, 0)}` : '—')} />
                      <CockpitMetric label="OI walls" value={`CE ${maxCe !== null ? fmtNum(maxCe, 0) : '—'} / PE ${maxPe !== null ? fmtNum(maxPe, 0) : '—'}`}
                        sub="max OI strikes" />
                      <CockpitMetric label="GEX" value={gexRegime || '—'}
                        badge={gexRegime ? <span className={`rounded px-1 text-[9px] ring-1 ring-inset ${gexTone(gexRegime)}`}>{gexRegime}</span> : undefined}
                        sub={`flip ${gexFlip !== null ? fmtNum(gexFlip, 0) : '—'} · ${gexTotal !== null ? fmtCompact(gexTotal) : '—'}`} />
                      <CockpitMetric label="Futures basis" value={basis !== null ? `${basis >= 0 ? '+' : ''}${fmtNum(basis, 1)}` : '—'}
                        sub={future !== null ? `fut ${fmtNum(future, 2)}` : 'future —'} />
                      <CockpitMetric label="IV skew" value={skew !== null ? `${skew >= 0 ? '+' : ''}${fmtNum(skew, 2)} pp` : '—'}
                        sub={ivCe !== null || ivPe !== null ? `CE ${fmtNum(ivCe, 1)}% · PE ${fmtNum(ivPe, 1)}%` : 'CE/PE IV —'} />
                    </div>
                  </button>
                )
              })}
            </div>
          )}
      </Card>

      <Card title="Top movers">
        <div className="grid gap-6 lg:grid-cols-2">
          <PulseMoverTable title="Top 5 gainers" side="gainers" rows={gainers}
            onPick={pickMover} rankDelta={rankDelta} />
          <PulseMoverTable title="Bottom 5 losers" side="losers" rows={losers}
            onPick={pickMover} rankDelta={rankDelta} />
        </div>
      </Card>

      <Card title="World markets & commodities" right={
        liveGlobal ? (
          <span className={`text-[11px] ${liveGlobal.stale ? 'text-amber-300' : 'text-slate-500'}`}>
            {liveGlobal.stale ? 'stale' : 'live'} · updated {fmtAge(liveGlobal.age_s as number | null)}
          </span>
        ) : null
      }>
        {!liveGlobal ? <div className="text-sm text-slate-500">Loading world markets…</div> : (
          (() => {
            const groups = (liveGlobal.groups as Record<string, Json> | undefined) ?? {}
            const order = ['USA', 'Europe', 'Asia', 'Rates & Dollar', 'Commodities', 'FX', 'Crypto'] as const
            const hasAny = order.some((name) => (((groups[name]?.rows as Json[] | undefined) ?? []).length > 0))
            if (!hasAny) return <div className="text-sm text-slate-500">Waiting for live quotes…</div>
            return (
              <div className="columns-1 gap-x-6 md:columns-2 xl:columns-4">
                {order.map((name) => {
                  const grp = groups[name]
                  const rows = (grp?.rows as Json[] | undefined) ?? []
                  if (!grp || rows.length === 0) return null
                  return (
                    <div key={name} className="mb-4 break-inside-avoid">
                      <div className="mb-1 flex items-center justify-between text-[11px] uppercase tracking-wide text-slate-500">
                        <span>{name}</span>
                        <span className="flex items-center gap-1.5">
                          {grp.local_time ? <span className="normal-case text-slate-500">{String(grp.local_time)}</span> : null}
                          <Pill className={grp.open ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30' : 'bg-slate-600/20 text-slate-400 ring-slate-600/40'}>
                            {grp.open ? 'Open' : 'Closed'}
                          </Pill>
                        </span>
                      </div>
                      {rows.map((r: Json) => {
                        const isYield = r.kind === 'yield'
                        const c = r.chg_pct === null || r.chg_pct === undefined ? null : Number(r.chg_pct)
                        const bp = r.chg_bp === null || r.chg_bp === undefined ? null : Number(r.chg_bp)
                        const change = isYield ? bp : c
                        return (
                          <div key={String(r.symbol)} className="flex justify-between border-t border-slate-800/60 py-0.5 text-xs">
                            <span className="flex items-center gap-1.5 text-slate-300">
                              <span className={`h-1.5 w-1.5 rounded-full ${r.open ? 'bg-emerald-400' : 'bg-slate-600'}`} title={r.open ? 'Open' : 'Closed'} />
                              {String(r.symbol)}
                            </span>
                            <span>
                              <span className="font-mono text-slate-200">{fmtNum(r.price, 2)}{isYield ? '%' : ''}</span>
                              {change !== null && (
                                <span className={change >= 0 ? ' ml-2 text-emerald-400' : ' ml-2 text-rose-400'}>
                                  {change >= 0 ? '+' : ''}{isYield ? `${fmtNum(change, 1)} bp` : `${fmtNum(change, 2)}%`}
                                </span>
                              )}
                            </span>
                          </div>
                        )
                      })}
                    </div>
                  )
                })}
              </div>
            )
          })()
        )}
      </Card>

      {pulseStock && (
        <Card title={`${String(pulseStock.symbol)} — mover history (${String(pulseStock.side)})`} right={
          <button onClick={() => setPulseStock(null)} className="rounded border border-slate-700 px-2 py-0.5 text-xs hover:bg-slate-800">Close</button>
        }>
          <div className="flex flex-wrap items-center gap-6 text-sm">
            <div>
              <span className="text-2xl font-semibold">{fmtNum((pulseStock.latest as Json | undefined)?.ltp, 2)}</span>
              <span className={`ml-2 ${Number((pulseStock.latest as Json | undefined)?.chg_pct) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {Number((pulseStock.latest as Json | undefined)?.chg_pct) >= 0 ? '+' : ''}{fmtNum((pulseStock.latest as Json | undefined)?.chg_pct, 2)}%
              </span>
            </div>
            <div className="w-48">
              <div className="mb-1 text-[11px] text-slate-500">% change across day's snapshots</div>
              <Sparkline points={((pulseStock.series as number[] | undefined) ?? [])} />
            </div>
            <div className="text-xs text-slate-500">appeared in {((pulseStock.series as number[] | undefined) ?? []).length} snapshot(s)</div>
          </div>
        </Card>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Paper account">
          <div className="grid grid-cols-2 gap-3 text-sm">
            <div><div className="text-xs text-slate-500">Capital</div><div>{fmtInr(account.capital)}</div></div>
            <div><div className="text-xs text-slate-500">Realized P&L</div>
              <div className={(account.realized_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(account.realized_pnl, 2)}</div></div>
            <div><div className="text-xs text-slate-500">Unrealized P&L</div>
              <div className={(account.unrealized_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(account.unrealized_pnl, 2)}</div></div>
            <div><div className="text-xs text-slate-500">Open positions</div><div>{account.open_positions ?? positions.length}</div></div>
            <div><div className="text-xs text-slate-500">Open R at risk</div><div>{fmtNum(account.open_r_used, 2)} R</div></div>
            <div><div className="text-xs text-slate-500">Margin used</div><div>{fmtInr(account.margin_used)}</div></div>
          </div>
        </Card>

        <Card title={`Open positions (${positions.length})`} className="lg:col-span-2">
          {positions.length === 0 ? <div className="text-sm text-slate-500">No open positions.</div> : (
            <table className="w-full text-sm">
              <thead className="text-left text-xs uppercase text-slate-500">
                <tr><th className="py-1">Symbol</th><th>Strategy</th><th>Expiry</th><th>Credit</th><th>Est. P&L</th><th>R</th><th>Mark</th><th>Chain</th></tr>
              </thead>
              <tbody>
                {positions.map((p: Json) => (
                  <tr key={String(p.position_id)} className="border-t border-slate-800/60">
                    <td className="py-1.5 font-medium">{String(p.symbol)}</td>
                    <td>{String(p.strategy)}</td>
                    <td>{String(p.expiry)}</td>
                    <td>{fmtInr(p.entry_credit, 2)}</td>
                    <td className={(p.unrealized_est ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(p.unrealized_est, 2)}</td>
                    <td>{fmtNum(p.r_multiple, 2)}</td>
                    <td>{String(p.mark_policy || '—')}</td>
                    <td>{p.chain_matches ? <Pill className="bg-emerald-500/15 text-emerald-300 ring-emerald-500/30">ok</Pill>
                      : <Pill className="bg-rose-500/15 text-rose-300 ring-rose-500/30">mismatch</Pill>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      </div>

      <Card title={`Services (${services.filter((s: Json) => s.ok).length}/${services.length} healthy)`}>
        <div className="flex flex-wrap gap-2">
          {services.map((s: Json) => (
            <Pill key={String(s.name)}
              className={s.ok ? 'bg-emerald-500/10 text-emerald-300 ring-emerald-500/25' : 'bg-rose-500/15 text-rose-300 ring-rose-500/30'}>
              {String(s.name)} · {fmtAge(s.age_s as number | null)}
            </Pill>
          ))}
        </div>
      </Card>
    </div>
  )
}

function TradesHistory({ onAuthFail }: { onAuthFail: () => void }) {
  const [items, setItems] = useState<Json[]>([])
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const data = await api<Json>('/api/v1/trades?limit=200')
      setItems(data.items ?? [])
      setError(null)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [onAuthFail])
  useEffect(() => { void load() }, [load])

  function downloadCsv() {
    if (items.length === 0) return
    const cols = ['date', 'entry_iso', 'exit_iso', 'symbol', 'strategy', 'mode', 'direction',
      'entry_credit', 'exit_premium', 'pnl', 'exit_reason', 'signal_source']
    const esc = (v: any) => `"${String(v ?? '').replace(/"/g, '""')}"`
    const csv = [cols.join(','), ...items.map((r) => cols.map((c) => esc(r[c])).join(','))].join('\n')
    const blob = new Blob([csv], { type: 'text/csv' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url; a.download = 'paper_trades.csv'; a.click()
    URL.revokeObjectURL(url)
  }

  const groups = useMemo(() => {
    const map = new Map<string, Json[]>()
    for (const t of items) {
      const day = istDay(t.exit_iso ?? t.entry_iso) || 'unknown'
      if (!map.has(day)) map.set(day, [])
      map.get(day)!.push(t)
    }
    return Array.from(map.entries()).map(([date, rows]) => ({
      date,
      rows,
      pnl: rows.reduce((acc, t) => acc + (Number(t.pnl) || 0), 0),
    }))
  }, [items])

  return (
    <Card title={`Trade history (${items.length})`} right={
      <div className="flex gap-2 text-xs">
        <button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800">Refresh</button>
        <button onClick={downloadCsv} disabled={items.length === 0}
          className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800 disabled:opacity-40">CSV</button>
      </div>
    }>
      <ErrorBanner error={error} />
      {items.length === 0 ? <div className="text-sm text-slate-500">No closed trades yet.</div> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr>
                <th className="py-1">Entry</th><th>Exit</th><th>Symbol</th><th>Strategy</th>
                <th>Mode</th><th>P&amp;L</th><th>Exit reason</th><th>Source</th>
              </tr>
            </thead>
            {groups.map((group) => (
              <tbody key={group.date}>
                <tr className="border-t border-slate-700 bg-slate-800/50">
                  <td colSpan={8} className="px-2 py-1.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-slate-200">
                        {group.date === 'unknown' ? 'Unknown date' : fmtDateIst(group.date)}
                        <span className="ml-2 font-normal text-slate-500">{group.rows.length} trade{group.rows.length === 1 ? '' : 's'}</span>
                      </span>
                      <span className={group.pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                        Net {fmtInr(group.pnl, 2)}
                      </span>
                    </div>
                  </td>
                </tr>
                {group.rows.map((t: Json, i: number) => {
                  const entryIso = t.entry_iso as string | undefined
                  const exitIso = t.exit_iso as string | undefined
                  const entryOtherDay = istDay(entryIso) && istDay(entryIso) !== group.date
                  return (
                    <tr key={t.position_id ?? `${group.date}-${i}`} className="border-t border-slate-800/60">
                      <td className="py-1 font-mono text-xs text-slate-300">
                        {fmtTimeIst(entryIso)}
                        {entryOtherDay && <span className="ml-1 text-[10px] text-slate-500">{fmtDateIst(entryIso)}</span>}
                      </td>
                      <td className="py-1 font-mono text-xs text-slate-300">{fmtTimeIst(exitIso)}</td>
                      <td>{t.symbol}</td><td>{t.strategy}</td><td>{t.mode || '—'}</td>
                      <td className={(t.pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(t.pnl, 2)}</td>
                      <td>{t.exit_reason || '—'}</td>
                      <td className="text-slate-400">{t.signal_source || '—'}</td>
                    </tr>
                  )
                })}
              </tbody>
            ))}
          </table>
        </div>
      )}
    </Card>
  )
}

function PositionsPage({ snapshot, session, onAuthFail }: {
  snapshot: Json | null; session: Session; onAuthFail: () => void
}) {
  const positions: Json[] = snapshot?.positions?.positions ?? []
  const [busy, setBusy] = useState<string | null>(null)

  async function closeOne(positionId: string) {
    const typed = window.prompt('Type CLOSE to close this position at market')
    if (!typed || typed.trim().toUpperCase() !== 'CLOSE') return
    setBusy(positionId)
    try {
      await api('/api/v1/actions/close', {
        method: 'POST', headers: { 'X-CSRF-Token': session.csrf },
        body: JSON.stringify({ position_id: positionId, confirm: 'CLOSE' }),
      })
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      else window.alert(err instanceof Error ? err.message : 'close failed')
    } finally { setBusy(null) }
  }

  async function flattenAll() {
    const typed = window.prompt('Type FLATTEN to close ALL open positions at market')
    if (!typed || typed.trim().toUpperCase() !== 'FLATTEN') return
    setBusy('all')
    try {
      await api('/api/v1/actions/flatten', {
        method: 'POST', headers: { 'X-CSRF-Token': session.csrf },
        body: JSON.stringify({ confirm: 'FLATTEN' }),
      })
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      else window.alert(err instanceof Error ? err.message : 'flatten failed')
    } finally { setBusy(null) }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <span className="text-xs uppercase tracking-wider text-slate-500">Open positions ({positions.length})</span>
        {positions.length > 0 && (
          <button disabled={busy !== null} onClick={() => void flattenAll()}
            className="rounded border border-rose-700 px-2 py-1 text-xs text-rose-200 hover:bg-rose-950/40 disabled:opacity-40">
            Flatten all
          </button>
        )}
      </div>
      {snapshot && positions.length === 0 && <div className="text-sm text-slate-500">No open positions.</div>}
      {positions.map((p: Json) => (
        <Card key={p.position_id} title={`${p.symbol} · ${p.strategy} · exp ${p.expiry}`}
          right={<div className="flex items-center gap-3">
            <div className="text-right">
              <div className={`font-mono text-base font-semibold ${Number(p.unrealized_est ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {fmtInr(p.unrealized_est, 2)}
              </div>
              <div className="text-[10px] uppercase tracking-wide text-slate-500">
                est. unrealized · credit {fmtInr(p.entry_credit, 2)} · R {fmtNum(p.r_multiple, 2)}
              </div>
            </div>
            <span className="hidden text-[11px] text-slate-500 lg:inline">
              risk unit {fmtInr(p.risk_unit)} · max loss/lot {fmtInr(p.max_loss_per_lot)} · mark {p.mark_policy || '—'}
            </span>
            <button disabled={busy !== null} onClick={() => void closeOne(String(p.position_id))}
              className="rounded border border-slate-600 px-2 py-1 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40">
              Close
            </button>
          </div>}>
          {!p.chain_matches && (
            <div className="mb-2 rounded border border-rose-700 bg-rose-950/40 px-2 py-1 text-xs text-rose-200">
              Chain expiry {p.chain_expiry || 'missing'} does not match position expiry {p.expiry}
            </div>
          )}
          {((p.legs ?? []) as Json[]).some((l: Json) => !l.live_found) && (
            <div className="mb-2 rounded border border-amber-600/60 bg-amber-950/30 px-2 py-1 text-xs text-amber-200">
              {((p.legs ?? []) as Json[]).filter((l: Json) => !l.live_found).length} leg quote live-missing — marks may be stale; verify before closing.
            </div>
          )}
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr><th className="py-1">Strike</th><th>Side</th><th className="text-right">Lots</th><th className="text-right">Entry</th><th className="text-right">Mark</th><th>Source</th><th className="text-right">Bid / Ask</th><th className="text-right">Age</th><th>Live</th></tr>
            </thead>
            <tbody>
              {(p.legs ?? []).map((leg: Json, i: number) => (
                <tr key={i} className="border-t border-slate-800/60">
                  <td className="py-1 font-medium">{leg.strike} {leg.option_type}</td>
                  <td><Pill className={leg.side === 'SELL' ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30' : 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'}>{leg.side}</Pill></td>
                  <td className="text-right font-mono">{leg.lots}</td>
                  <td className="text-right font-mono">{fmtNum(leg.entry_premium, 2)}</td>
                  <td className="text-right font-mono">{fmtNum(leg.current_premium, 2)}</td>
                  <td className="text-xs text-slate-400">{leg.current_source || '—'}</td>
                  <td className="text-right font-mono text-xs">{fmtNum(leg.bid, 2)} / {fmtNum(leg.ask, 2)}</td>
                  <td className="text-right text-xs">{fmtAge(leg.quote_age_s)}</td>
                  <td>{leg.live_found ? <span className="text-emerald-400">yes</span> : <Pill className="bg-amber-500/15 text-amber-300 ring-amber-500/30">NO</Pill>}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="mt-2 flex flex-wrap gap-4 text-xs text-slate-400">
            <span>Entry {fmtIst(epochToIso(p.entry_timestamp))}</span>
            <span>Trigger {p.trigger_reason || '—'} (streak {p.trigger_streak ?? 0})</span>
            <span>Source {p.signal_source || '—'}</span>
            {p.risk_flag ? <span className="text-amber-300">flag: {p.risk_flag}</span> : null}
          </div>
        </Card>
      ))}
      <TradesHistory onAuthFail={onAuthFail} />
    </div>
  )
}

type TraceCheck = {
  id: string
  label?: string
  status: string
  observed?: any
  threshold?: any
  unit?: string
  note?: string
  reason?: string
  detail?: any
}

type TraceStage = {
  id: string
  label: string
  status: string
  note?: string
  checks: TraceCheck[]
}

function fmtValue(value: any): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return '—'
    return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(3)))
  }
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (Array.isArray(value)) return value.map(fmtValue).join(', ')
  if (typeof value === 'object') {
    return Object.entries(value).map(([k, v]) => `${k}=${fmtValue(v)}`).join(', ')
  }
  return String(value)
}

function tracePillClass(status: string): string {
  if (status === 'pass') return 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
  if (status === 'fail') return 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
  if (status === 'skip' || status === 'skipped') return 'bg-slate-600/20 text-slate-400 ring-slate-600/40'
  return 'bg-sky-500/15 text-sky-300 ring-sky-500/30'
}

function traceIcon(status: string): string {
  if (status === 'pass') return '✓'
  if (status === 'fail') return '✗'
  if (status === 'skip' || status === 'skipped') return '–'
  return 'i'
}

function traceTextClass(status: string): string {
  if (status === 'pass') return 'text-emerald-400'
  if (status === 'fail') return 'text-rose-400'
  if (status === 'skip' || status === 'skipped') return 'text-slate-600'
  return 'text-sky-400'
}

function CheckLine({ check }: { check: TraceCheck }) {
  const hasObs = check.observed !== undefined && check.observed !== null
  const hasThr = check.threshold !== undefined && check.threshold !== null
  const conditions = Array.isArray(check.detail?.conditions_detail) ? check.detail.conditions_detail as string[] : []
  const triggers = check.detail?.triggers && typeof check.detail.triggers === 'object'
    ? Object.entries(check.detail.triggers as Record<string, any>) : []
  return (
    <div className={`flex items-start gap-2 rounded px-1.5 py-1 text-xs ${check.status === 'fail' ? 'bg-rose-950/40' : ''}`}>
      <span className={`w-3 shrink-0 font-mono ${traceTextClass(check.status)}`}>{traceIcon(check.status)}</span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className={check.status === 'fail' ? 'text-rose-200' : 'text-slate-300'}>{check.label || check.id}</span>
          {hasObs && <span className="font-mono text-slate-200">{fmtValue(check.observed)}{check.unit && !(typeof check.observed === 'object') ? ` ${check.unit}` : ''}</span>}
          {hasThr && <span className="text-slate-500">vs <span className="font-mono">{fmtValue(check.threshold)}</span></span>}
        </div>
        {check.note && <div className="text-[11px] text-slate-500">{check.note}</div>}
        {conditions.length > 0 && (
          <div className="mt-1 flex flex-wrap gap-1">
            {conditions.map((c, i) => (
              <span key={i} className="rounded bg-emerald-500/10 px-1 py-0.5 text-[10px] text-emerald-300">{c}</span>
            ))}
          </div>
        )}
        {triggers.length > 0 && (
          <div className="mt-1 text-[11px] text-slate-500">
            {triggers.map(([k, v]) => <div key={k}>{k}: <span className="font-mono text-slate-400">{fmtValue(v)}</span></div>)}
          </div>
        )}
      </div>
    </div>
  )
}

function StageBlock({ stage, index }: { stage: TraceStage; index: number }) {
  const failed = stage.status === 'fail'
  return (
    <div className={`rounded border p-2 ${failed ? 'border-rose-700/70 bg-rose-950/20' : 'border-slate-800 bg-slate-950/40'}`}>
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs font-medium text-slate-200">
          <span className="text-slate-500">{index + 1}</span><span>{stage.label}</span>
        </div>
        <Pill className={tracePillClass(stage.status)}>{stage.status}</Pill>
      </div>
      {stage.note && <div className="mt-1 text-[11px] text-slate-500">{stage.note}</div>}
      {(stage.checks ?? []).length > 0 && (
        <div className="mt-2 space-y-0.5">
          {stage.checks.map((c, i) => <CheckLine key={i} check={c} />)}
        </div>
      )}
    </div>
  )
}

function KV({ label, value }: { label: string; value: any }) {
  return (
    <div>
      <div className="text-[10px] uppercase tracking-wide text-slate-500">{label}</div>
      <div className="text-xs text-slate-200">{isValidElement(value) ? value : fmtValue(value)}</div>
    </div>
  )
}

function DecisionContext({ ctx }: { ctx: Json }) {
  const signal = ctx.signal as Json | undefined
  const market = ctx.market as Json | undefined
  const quotes = (ctx.quotes as Json[] | undefined) ?? []
  const sizing = ctx.sizing as Json | undefined
  const pinn = ctx.pinn as Json | undefined
  const execution = ctx.execution as Json | undefined
  const criteria = signal?.criteria as Json | undefined
  const formula = sizing && sizing.risk_unit && sizing.max_loss_per_lot
    ? `lots = floor(R / max_loss_per_lot) = floor(${fmtValue(sizing.risk_unit)} / ${fmtValue(sizing.max_loss_per_lot)}) = ${fmtValue(sizing.lots)}`
    : null
  return (
    <div className="space-y-2">
      <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Context</div>
      {signal && (
        <Card title="Signal">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
            <KV label="Source" value={signal.source} />
            <KV label="Level" value={signal.level} />
            <KV label="Score" value={signal.score} />
            <KV label="Direction" value={signal.direction} />
            <KV label="Mode" value={signal.mode} />
            <KV label="Expiry" value={signal.expiry} />
          </div>
          {criteria && (
            <div className="mt-2 border-t border-slate-800 pt-2 text-xs">
              {criteria.conditions_met !== undefined && criteria.conditions_met !== null && (
                <div className="mb-1 text-slate-300">Conditions met: <span className="font-mono">{String(criteria.conditions_met)}/{String(criteria.conditions_total ?? 6)}</span></div>
              )}
              {Array.isArray(criteria.conditions_detail) && criteria.conditions_detail.length > 0 && (
                <div className="mb-1 flex flex-wrap gap-1">
                  {(criteria.conditions_detail as string[]).map((c, i) => (
                    <span key={i} className="rounded bg-emerald-500/10 px-1 py-0.5 text-[10px] text-emerald-300">{c}</span>
                  ))}
                </div>
              )}
              {criteria.triggers && Object.keys(criteria.triggers).length > 0 && (
                <div className="text-[11px] text-slate-400">
                  {Object.entries(criteria.triggers as Record<string, any>).map(([k, v]) => (
                    <div key={k}>{k}: <span className="font-mono">{String(v)}</span></div>
                  ))}
                </div>
              )}
            </div>
          )}
        </Card>
      )}
      {market && (
        <Card title="Market snapshot">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
            <KV label="Spot" value={market.spot} />
            <KV label="Change %" value={market.change_pct} />
            <KV label="Expiry" value={market.expiry} />
            <KV label="Chain expiry" value={market.chain_expiry} />
            <KV label="DTE (business)" value={market.dte_business} />
            <KV label="ATM strike" value={market.atm_strike} />
            <KV label="Straddle" value={market.atm_straddle} />
            <KV label="ATM IV" value={market.atm_iv} />
            <KV label="PCR" value={market.live_pcr} />
            <KV label="Max pain" value={market.max_pain} />
            <KV label="Put wall" value={market.put_wall} />
            <KV label="Call wall" value={market.call_wall} />
          </div>
        </Card>
      )}
      {quotes.length > 0 && (
        <Card title="Leg quotes">
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-left text-[10px] uppercase text-slate-500">
                <tr><th className="py-1">Leg</th><th>Bid/Ask</th><th>Mid</th><th>Spr</th><th>Age</th><th>Size</th><th>IV</th><th>Fill</th></tr>
              </thead>
              <tbody>
                {quotes.map((q, i) => {
                  const age = q.age_s !== undefined && q.age_s !== null ? q.age_s : q.quote_age_s
                  return (
                    <tr key={i} className="border-t border-slate-800/60">
                      <td className="py-1 font-medium">{q.strike} {q.option_type} {q.side}</td>
                      <td>{fmtNum(q.bid, 2)}/{fmtNum(q.ask, 2)}</td>
                      <td>{fmtNum(q.mid, 2)}</td>
                      <td>{q.spread_ticks !== undefined && q.spread_ticks !== null ? fmtNum(q.spread_ticks, 0) : '—'}</td>
                      <td>{age !== undefined && age !== null ? `${fmtNum(age, 1)}s` : '—'}</td>
                      <td>{q.bid_qty1 ?? '—'}/{q.ask_qty1 ?? '—'}</td>
                      <td>{fmtNum(q.iv, 2)}</td>
                      <td>{fmtNum(q.fill, 2)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
      {sizing && (
        <Card title="Sizing & risk (R)">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
            <KV label="Risk mode" value={sizing.risk_mode} />
            <KV label="Credit/unit" value={sizing.credit_per_unit} />
            <KV label="Width" value={sizing.width} />
            <KV label="Max loss/lot" value={sizing.max_loss_per_lot} />
            <KV label="Risk unit (R)" value={sizing.risk_unit} />
            <KV label="Lots (risk)" value={sizing.lots_risk} />
            <KV label="Lots (margin)" value={sizing.lots_margin} />
            <KV label="Lots" value={sizing.lots} />
            <KV label="R multiple" value={sizing.r_multiple} />
            <KV label="Flag" value={sizing.risk_flag} />
            <KV label="Margin/lot" value={sizing.margin_per_lot} />
            <KV label="Headroom" value={sizing.headroom} />
            <KV label="Order qty" value={sizing.order_qty} />
            <KV label="Min depth" value={sizing.min_depth} />
          </div>
          {formula && <div className="mt-2 font-mono text-[11px] text-slate-400">{formula}</div>}
        </Card>
      )}
      {pinn && (
        <Card title="PINN">
          <div className="grid grid-cols-3 gap-2">
            <KV label="z" value={pinn.z} />
            <KV label="Mode" value={pinn.mode} />
            <KV label="Would veto" value={pinn.would_veto} />
          </div>
        </Card>
      )}
      {execution && (
        <Card title="Execution">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
            <KV label="Entry credit" value={execution.entry_credit} />
            <KV label="Entry costs" value={execution.entry_costs} />
            <KV label="Margin blocked" value={execution.margin_blocked} />
          </div>
          {execution.position_id && (
            <div className="mt-2 text-xs text-slate-400">Position <span className="font-mono text-slate-300">{String(execution.position_id)}</span></div>
          )}
        </Card>
      )}
    </div>
  )
}

function DecisionDetailPanel({ row, detail, loading, error }: {
  row: Json; detail: Json | null; loading: boolean; error: string | null
}) {
  if (loading) return <div className="p-3 text-xs text-slate-400">Loading decision details…</div>
  if (error) return <div className="p-3"><ErrorBanner error={error} /></div>
  if (!detail) {
    return (
      <div className="space-y-2 border-t border-slate-800 bg-slate-950/60 p-3 text-xs">
        <div className="rounded border border-amber-700/60 bg-amber-950/20 px-2 py-1 text-amber-200">
          Detailed criteria were not captured for this decision (pre-trace).
        </div>
        <div className="flex flex-wrap gap-3 text-slate-400">
          <span>symbol <b className="text-slate-200">{row.symbol}</b></span>
          <span>strategy <b className="text-slate-200">{row.strategy}</b></span>
          <span>reason <b className="text-slate-200">{row.reason || '—'}</b></span>
          <span>spot <b className="text-slate-200">{fmtNum(row.spot, 2)}</b></span>
          <span>score <b className="text-slate-200">{fmtNum(row.score, 2)}</b></span>
          <span>lots <b className="text-slate-200">{row.lots ?? '—'}</b></span>
        </div>
      </div>
    )
  }
  const stages = (detail.stages as TraceStage[] | undefined) ?? []
  const outcome = String(detail.outcome || row.action || '')
  return (
    <div className="space-y-3 border-t border-slate-800 bg-slate-950/60 p-3">
      <div>
        <div className="mb-1 flex flex-wrap items-center gap-2">
          <Pill className={outcome === 'entry'
            ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
            : 'bg-rose-500/15 text-rose-300 ring-rose-500/30'}>
            {outcome === 'entry' ? 'EXECUTED' : 'REJECTED'}
          </Pill>
          {detail.reason && <span className="font-mono text-xs text-slate-300">{String(detail.reason)}</span>}
          <span className="text-xs text-slate-500">{fmtIst(detail.ts || row.ts)}</span>
          <span className="text-xs text-slate-500">{row.symbol} · {row.strategy}</span>
          {detail.decision_id && <span className="font-mono text-[10px] text-slate-600">{String(detail.decision_id)}</span>}
        </div>
        {detail.summary && <div className="text-sm text-slate-100">{String(detail.summary)}</div>}
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-2">
          <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Decision criteria</div>
          {stages.map((stage, i) => <StageBlock key={stage.id} stage={stage} index={i} />)}
        </div>
        <DecisionContext ctx={(detail.context as Json | undefined) ?? {}} />
      </div>
      <details className="text-xs text-slate-500">
        <summary className="cursor-pointer select-none">Raw JSON</summary>
        <pre className="mt-1 max-h-64 overflow-auto rounded bg-slate-950 p-2 text-[10px] text-slate-400">{JSON.stringify(detail, null, 2)}</pre>
      </details>
    </div>
  )
}

function DecisionsPage({ onAuthFail }: { onAuthFail: () => void }) {
  const [date, setDate] = useState(todayIst())
  const [action, setAction] = useState('')
  const [symbol, setSymbol] = useState('')
  const [reason, setReason] = useState('')
  const [strategy, setStrategy] = useState('')
  const [items, setItems] = useState<Json[]>([])
  const [missing, setMissing] = useState(false)
  const [rejections, setRejections] = useState<Json[]>([])
  const [error, setError] = useState<string | null>(null)
  const [expanded, setExpanded] = useState<string | null>(null)
  const [details, setDetails] = useState<Record<string, Json>>({})
  const [detailErrors, setDetailErrors] = useState<Record<string, string>>({})
  const [loadingId, setLoadingId] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const params = new URLSearchParams({ date, limit: '200' })
      if (action) params.set('action', action)
      if (symbol) params.set('symbol', symbol)
      if (reason) params.set('reason', reason)
      if (strategy) params.set('strategy', strategy)
      const data = await api<Json>(`/api/v1/decisions?${params.toString()}`)
      setItems(data.items ?? [])
      setMissing(Boolean(data.missing))
      const rej = await api<Json>(`/api/v1/rejections?date=${encodeURIComponent(date)}`)
      setRejections(rej.items ?? [])
      setError(null)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [date, action, symbol, reason, strategy, onAuthFail])

  useEffect(() => { void load() }, [load])
  useEffect(() => {
    const id = window.setInterval(() => { void load() }, 15000)
    return () => window.clearInterval(id)
  }, [load])
  useEffect(() => { setExpanded(null); setDetails({}); setDetailErrors({}) }, [date, reason, strategy, action])

  function rowKey(row: Json, idx: number): string {
    return row.decision_id ? String(row.decision_id) : `legacy-${idx}`
  }

  async function toggleRow(row: Json, idx: number) {
    const key = rowKey(row, idx)
    if (expanded === key) { setExpanded(null); return }
    setExpanded(key)
    if (!row.has_detail || !row.decision_id || details[key]) return
    setLoadingId(key)
    setDetailErrors((prev) => { const next = { ...prev }; delete next[key]; return next })
    try {
      const data = await api<Json>(`/api/v1/decisions/${encodeURIComponent(date)}/${encodeURIComponent(String(row.decision_id))}`)
      if (data.detail) setDetails((prev) => ({ ...prev, [key]: data.detail }))
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setDetailErrors((prev) => ({ ...prev, [key]: err instanceof Error ? err.message : 'detail load failed' }))
    } finally {
      setLoadingId((cur) => (cur === key ? null : cur))
    }
  }

  return (
    <div className="space-y-4">
      <Card title="Filters" right={<button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800">Refresh</button>}>
        <div className="flex flex-wrap items-end gap-3 text-sm">
          <label className="text-xs text-slate-400">Date
            <input type="date" value={date} onChange={(e) => setDate(e.target.value)}
              className="ml-2 rounded border border-slate-700 bg-slate-950 px-2 py-1" /></label>
          <label className="text-xs text-slate-400">Action
            <select value={action} onChange={(e) => setAction(e.target.value)}
              className="ml-2 rounded border border-slate-700 bg-slate-950 px-2 py-1">
              <option value="">all</option><option value="entry">entry</option><option value="rejected">rejected</option>
            </select></label>
          <label className="text-xs text-slate-400">Symbol
            <input value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} placeholder="NIFTY"
              className="ml-2 w-28 rounded border border-slate-700 bg-slate-950 px-2 py-1" /></label>
          <label className="text-xs text-slate-400">Strategy
            <select value={strategy} onChange={(e) => setStrategy(e.target.value)}
              className="ml-2 rounded border border-slate-700 bg-slate-950 px-2 py-1">
              <option value="">all</option>
              <option value="IRON_CONDOR">IRON_CONDOR</option>
              <option value="CREDIT_SPREAD">CREDIT_SPREAD</option>
              <option value="STRANGLE">STRANGLE</option>
            </select></label>
          <label className="text-xs text-slate-400">Reason
            <select value={reason} onChange={(e) => setReason(e.target.value)}
              className="ml-2 rounded border border-slate-700 bg-slate-950 px-2 py-1">
              <option value="">all</option>
              {Array.from(new Set(rejections.map((r: Json) => String(r.reason)))).filter(Boolean).map((r) => (
                <option key={r} value={r}>{r}</option>
              ))}
            </select></label>
          <button onClick={() => { setDate(todayIst()); setAction(''); setSymbol(''); setReason(''); setStrategy('') }}
            className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800">Today</button>
        </div>
        <ErrorBanner error={error} />
        {rejections.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {rejections.map((r: Json, i: number) => (
              <button key={i} onClick={() => { setReason(String(r.reason)); setAction('') }}
                className="rounded">
                <Pill className={`${reason === String(r.reason) ? 'bg-sky-500/20 text-sky-200 ring-sky-500/40' : 'bg-slate-700/30 text-slate-300 ring-slate-600/40'}`}>
                  {r.symbol}:{r.strategy}:{r.reason} · {r.count}
                </Pill>
              </button>
            ))}
          </div>
        )}
      </Card>
      <Card title={`Decisions ${date}${missing ? ' (no file)' : ` (${items.length})`}`}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr><th className="py-1"></th><th>Time</th><th>Symbol</th><th>Strategy</th><th>Action</th><th>Reason</th><th>Lots</th><th>Spot</th><th>Max loss/lot</th><th className="pl-4 pr-2 text-right">R</th><th>Flag</th><th>Mark</th><th>PINN z</th></tr>
            </thead>
            <tbody>
              {items.map((d: Json, i: number) => {
                const key = rowKey(d, i)
                const isOpen = expanded === key
                return (
                  <Fragment key={key}>
                    <tr onClick={() => void toggleRow(d, i)}
                      className={`cursor-pointer border-t border-slate-800/60 hover:bg-slate-800/30 ${isOpen ? 'bg-slate-800/30' : ''}`}>
                      <td className="py-1 pl-1 text-slate-500">{isOpen ? '▾' : '▸'}{d.has_detail ? '' : ' ·'}</td>
                      <td className="py-1 text-slate-400">{fmtIst(d.ts).slice(-8)}</td>
                      <td>{d.symbol}</td><td>{d.strategy}</td><td>{d.action}</td>
                      <td className="text-slate-400">{d.reason || '—'}</td>
                      <td>{d.lots ?? '—'}</td>
                      <td>{fmtNum(d.spot, 1)}</td>
                      <td>{fmtInr(d.max_loss_per_lot)}</td>
                      <td>{fmtNum(d.r_multiple, 2)}</td>
                      <td>{d.risk_flag || '—'}</td>
                      <td>{d.mark_policy || '—'}</td>
                      <td>{fmtNum(d.pinn_z, 2)}</td>
                    </tr>
                    {isOpen && (
                      <tr className="bg-slate-900/40">
                        <td colSpan={13} className="p-0">
                          <DecisionDetailPanel row={d} detail={details[key] ?? null}
                            loading={loadingId === key} error={detailErrors[key] ?? null} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  )
}

function ConfigPage({ session, onAuthFail }: { session: Session; onAuthFail: () => void }) {
  const [state, setState] = useState<Json | null>(null)
  const [edits, setEdits] = useState<Record<string, string>>({})
  const [reason, setReason] = useState('')
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setState(await api<Json>('/api/v1/config/paper'))
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [onAuthFail])
  useEffect(() => { void load() }, [load])

  async function save(key: string) {
    setMessage(null); setError(null)
    const value = edits[key]
    if (value === undefined) return
    try {
      const res = await api<Json>('/api/v1/config/paper', {
        method: 'PUT', headers: { 'X-CSRF-Token': session.csrf },
        body: JSON.stringify({ key, value, reason }),
      })
      setMessage(`Applied ${res.key} = ${res.value} (audited ${res.audit_ts})`)
      setEdits((prev) => { const next = { ...prev }; delete next[key]; return next })
      await load()
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'save failed')
    }
  }

  if (!state) return <div className="text-sm text-slate-400">Loading config…</div>
  return (
    <div className="space-y-4">
      <Card title="Paper config — live editable"
        right={<span className="text-xs text-slate-500">changes go to paper:commands + audit</span>}>
        <div className="mb-3">
          <label className="text-xs text-slate-400">Reason for change (required)
            <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. tighten max positions"
              className="ml-2 w-72 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-sm" /></label>
        </div>
        <ErrorBanner error={error} />
        {message && <div className="mb-2 rounded border border-emerald-700 bg-emerald-950/40 px-2 py-1 text-xs text-emerald-200">{message}</div>}
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase text-slate-500">
            <tr><th className="py-1">Key</th><th>Current</th><th>Range</th><th>New value</th><th></th></tr>
          </thead>
          <tbody>
            {Object.entries(state.schema as Record<string, Json>).map(([key, meta]) => {
              const current = state.values?.[key] !== undefined ? String(state.values[key]) : ''
              const editVal = edits[key]
              const dirty = editVal !== undefined && editVal !== '' && editVal !== current
              return (
                <tr key={key} className={`border-t border-slate-800/60 ${dirty ? 'bg-amber-950/20' : ''}`}>
                  <td className="py-1 font-medium">{key}</td>
                  <td>{current !== '' ? current : <span className="text-slate-500">default</span>}</td>
                  <td className="text-xs text-slate-400">{meta.type} [{meta.min}, {meta.max}]</td>
                  <td>
                    <input value={editVal ?? ''} onChange={(e) => setEdits((p) => ({ ...p, [key]: e.target.value }))}
                      placeholder={current}
                      className="w-28 rounded border border-slate-700 bg-slate-950 px-2 py-1" />
                  </td>
                  <td>
                    <button disabled={!dirty || !reason.trim()}
                      title={!dirty ? 'No change from current' : !reason.trim() ? 'Reason required' : 'Apply change'}
                      onClick={() => void save(key)}
                      className={`rounded px-2 py-1 text-xs text-white ${!dirty || !reason.trim() ? 'cursor-not-allowed bg-slate-700 opacity-40' : 'bg-sky-600 hover:bg-sky-500'}`}>Apply</button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </Card>
      <Card title="Phase 0 flags — read-only (systemd / .env)">
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase text-slate-500">
            <tr><th className="py-1">Flag</th><th>Env var</th><th>Active</th><th>Note</th></tr>
          </thead>
          <tbody>
            {(state.flags ?? []).map((f: Json) => (
              <tr key={f.key} className="border-t border-slate-800/60">
                <td className="py-1 font-medium">{f.key}</td><td className="text-slate-400">{f.env}</td>
                <td className="font-mono">
                  {String(f.active ?? f.default)}
                  {f.overridden && <Pill className="ml-1 bg-amber-500/15 text-amber-300 ring-amber-500/30">OVERRIDDEN</Pill>}
                </td><td className="text-slate-400">{f.note}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  )
}

function AuditPage({ onAuthFail }: { onAuthFail: () => void }) {
  const [items, setItems] = useState<Json[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api<Json>('/api/v1/audit?limit=200').then((d) => setItems(d.items ?? [])).catch((err) => {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    })
  }, [onAuthFail])
  return (
    <Card title={`Audit log (${items.length})`}>
      <ErrorBanner error={error} />
      {items.length === 0 ? <div className="text-sm text-slate-500">No entries yet.</div> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr><th className="py-1">When</th><th>User</th><th>Action</th><th>Entity</th><th>Before</th><th>After</th><th>Reason</th><th>IP</th></tr>
            </thead>
            <tbody>
              {items.map((a: Json, i: number) => (
                <tr key={i} className="border-t border-slate-800/60">
                  <td className="py-1 text-slate-400">{fmtIst(a.ts)}</td>
                  <td>{a.user}</td><td>{a.action}</td><td>{a.entity}</td>
                  <td className="text-slate-400">{a.before ?? '—'}</td><td>{a.after ?? '—'}</td>
                  <td className="text-slate-400">{a.reason}</td><td className="text-slate-500">{a.ip}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

function LogsPage({ onAuthFail }: { onAuthFail: () => void }) {
  const hashUnit = () => {
    const q = new URLSearchParams((window.location.hash.split('?')[1] || ''))
    const u = q.get('unit')
    return u && LOG_UNITS.includes(u) ? u : LOG_UNITS[0]
  }
  const [unit, setUnit] = useState(hashUnit)
  const [lines, setLines] = useState(200)
  const [text, setText] = useState('')
  const [filter, setFilter] = useState('')
  const [errorsOnly, setErrorsOnly] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async () => {
    setError(null)
    try {
      const data = await api<Json>(`/api/v1/logs/${encodeURIComponent(unit)}?lines=${lines}`)
      setText(data.text ?? '')
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setText(''); setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [unit, lines, onAuthFail])
  useEffect(() => { void load() }, [load])
  useEffect(() => {
    const sync = () => {
      const next = hashUnit()
      setUnit((cur) => (cur === next ? cur : next))
    }
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [])
  const allLines = text.trim() === '' ? [] : text.split('\n').filter((ln) => ln.length > 0)
  const visibleLines = allLines.filter((ln) => {
    if (errorsOnly && !/error|warn|critical|traceback|exception/i.test(ln)) return false
    if (filter.trim() && !ln.toLowerCase().includes(filter.trim().toLowerCase())) return false
    return true
  })
  const lineTone = (ln: string) => /CRITICAL|ERROR|Traceback|Exception/i.test(ln) ? 'text-rose-300'
    : /WARN/i.test(ln) ? 'text-amber-300' : 'text-slate-300'
  return (
    <Card title="Service logs" right={
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <select value={unit} onChange={(e) => setUnit(e.target.value)} className="rounded border border-slate-700 bg-slate-950 px-2 py-1">
          {LOG_UNITS.map((u) => <option key={u} value={u}>{u}</option>)}
        </select>
        <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="grep / filter…"
          className="w-36 rounded border border-slate-700 bg-slate-950 px-2 py-1" />
        <label className="flex items-center gap-1 text-slate-400">
          <input type="checkbox" checked={errorsOnly} onChange={(e) => setErrorsOnly(e.target.checked)} /> WARN/ERROR
        </label>
        <input type="number" min={10} max={500} value={lines} onChange={(e) => setLines(Number(e.target.value))}
          className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1" />
        <button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800">Reload</button>
        <button onClick={() => { void navigator.clipboard?.writeText(visibleLines.join('\n')) }} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800">Copy</button>
      </div>
    }>
      <ErrorBanner error={error} />
      <div className="mb-1 text-[11px] text-slate-500">Showing {visibleLines.length} / {allLines.length} lines{text.trim() === '' ? ' · empty response' : ''}</div>
      {visibleLines.length === 0 ? (
        <div className="flex h-[calc(100vh-270px)] min-h-[360px] items-center justify-center rounded border border-slate-800 bg-slate-950 p-4 text-center text-sm text-slate-500">
          {text.trim() === '' ? 'No log lines returned. The service may be idle, have no recent journal entries, or journal access is not permitted for the ui service user.' : 'No log lines match the current filter.'}
        </div>
      ) : (
        <pre className="h-[calc(100vh-270px)] min-h-[360px] overflow-auto whitespace-pre-wrap rounded bg-slate-950 p-3 font-mono text-xs leading-relaxed">
          {visibleLines.map((ln, i) => <div key={i} className={lineTone(ln)}>{ln}</div>)}
        </pre>
      )}
    </Card>
  )
}

function EChart({ option, height = 280 }: { option: any; height?: number }) {
  const ref = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<ReturnType<typeof echarts.init> | null>(null)
  useEffect(() => {
    if (!ref.current) return
    const chart = echarts.init(ref.current)
    chartRef.current = chart
    const onResize = () => chart.resize()
    window.addEventListener('resize', onResize)
    return () => { window.removeEventListener('resize', onResize); chart.dispose(); chartRef.current = null }
  }, [])
  useEffect(() => { chartRef.current?.setOption(option, { notMerge: true }) }, [option])
  return <div ref={ref} style={{ width: '100%', height }} />
}

function chartIstTime(time: unknown): string {
  if (typeof time !== 'number') return String(time ?? '')
  return new Date(time * 1000).toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata', hour12: false, hour: '2-digit', minute: '2-digit',
  })
}

function PriceChart({ points }: { points: Json[] }) {
  const ref = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    const el = ref.current
    if (!el || points.length === 0) return
    const chart = createChart(el, {
      height: 280,
      layout: { background: { color: 'transparent' }, textColor: '#94a3b8' },
      grid: { vertLines: { color: '#1e293b' }, horzLines: { color: '#1e293b' } },
      localization: { timeFormatter: chartIstTime },
      timeScale: {
        timeVisible: true, secondsVisible: false, borderColor: '#1e293b',
        tickMarkFormatter: (time: unknown) => chartIstTime(time),
      },
      rightPriceScale: { borderColor: '#1e293b' },
    })
    const spotData: any[] = []
    const futData: any[] = []
    for (const p of points) {
      const t = Math.floor(new Date(String(p.ts)).getTime() / 1000)
      if (!Number.isFinite(t)) continue
      if (p.spot !== null && p.spot !== undefined) spotData.push({ time: t, value: Number(p.spot) })
      if (p.future !== null && p.future !== undefined) futData.push({ time: t, value: Number(p.future) })
    }
    const spotSeries = chart.addSeries(LineSeries, { color: '#38bdf8', lineWidth: 2, priceLineVisible: false })
    spotSeries.setData(spotData)
    const futSeries = chart.addSeries(LineSeries, { color: '#f59e0b', lineWidth: 1, priceLineVisible: false })
    futSeries.setData(futData)
    chart.timeScale().fitContent()
    return () => chart.remove()
  }, [points])
  if (points.length === 0) return <div className="text-sm text-slate-500">No intraday capture data for this session.</div>
  return (
    <div>
      <div className="mb-1 flex gap-4 text-[11px] text-slate-400">
        <span><span className="text-sky-400">—</span> Spot</span>
        <span><span className="text-amber-400">—</span> Future</span>
      </div>
      <div ref={ref} className="h-[280px] w-full" />
    </div>
  )
}

const MARKET_SYMBOLS = ['NIFTY', 'BANKNIFTY', 'SENSEX']

function fmtCompact(v: any): string {
  if (v === null || v === undefined) return '—'
  const n = Number(v)
  if (!Number.isFinite(n)) return '—'
  const abs = Math.abs(n)
  if (abs >= 1e7) return `${(n / 1e7).toFixed(2)} Cr`
  if (abs >= 1e5) return `${(n / 1e5).toFixed(2)} L`
  if (abs >= 1e3) return `${(n / 1e3).toFixed(1)}k`
  return String(Math.round(n))
}

function MarketPage({ onAuthFail, initialSymbol }: { onAuthFail: () => void; initialSymbol?: string }) {
  const [symbol, setSymbol] = useState(initialSymbol || 'NIFTY')
  useEffect(() => { if (initialSymbol) setSymbol(initialSymbol) }, [initialSymbol])
  const [data, setData] = useState<Json | null>(null)
  const [intraday, setIntraday] = useState<Json | null>(null)
  const [cockpit, setCockpit] = useState<Json | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setData(await api<Json>(`/api/v1/market/${symbol}/snapshot`))
      setError(null)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [symbol, onAuthFail])
  const loadIntraday = useCallback(async () => {
    try { setIntraday(await api<Json>(`/api/v1/market/${symbol}/intraday`)) } catch { /* optional */ }
  }, [symbol])
  useEffect(() => {
    void load()
    const id = window.setInterval(() => { void load() }, 5000)
    return () => window.clearInterval(id)
  }, [load])
  useEffect(() => {
    void loadIntraday()
    const id = window.setInterval(() => { void loadIntraday() }, 60000)
    return () => window.clearInterval(id)
  }, [loadIntraday])
  useEffect(() => {
    const loadCockpit = () => { fetchCockpit().then(setCockpit).catch(() => {}) }
    void loadCockpit()
    const id = window.setInterval(loadCockpit, 15000)
    return () => window.clearInterval(id)
  }, [])

  const snap = data?.snapshot as Json | undefined
  const strikes = (data?.strikes as Json[] | undefined) ?? []
  const intradayPoints = (intraday?.points as Json[] | undefined) ?? []
  const marketOpen = String(cockpit?.phase || '') === 'open'
  const atmStrikeLabel = useMemo(() => {
    const atmRow = strikes.find((x: Json) => x.is_atm)
    return atmRow ? String(atmRow.strike) : undefined
  }, [strikes])
  const visibleStrikes = useMemo(() => {
    if (strikes.length === 0) return []
    let idx = strikes.findIndex((s) => s.is_atm)
    if (idx < 0) idx = Math.floor(strikes.length / 2)
    return strikes.slice(Math.max(0, idx - 10), Math.max(0, idx - 10) + 21)
  }, [strikes])
  const strikeLabels = useMemo(() => strikes.map((s) => String(s.strike)), [strikes])
  const smileOption = useMemo(() => ({
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    grid: { left: 45, right: 15, top: 28, bottom: 30 },
    legend: { top: 0, textStyle: { color: '#cbd5e1', fontSize: 11 } },
    xAxis: { type: 'category', data: strikeLabels, axisLabel: { color: '#94a3b8', fontSize: 10 }, axisLine: { lineStyle: { color: '#334155' } } },
    yAxis: { type: 'value', name: 'IV %', nameTextStyle: { color: '#94a3b8' }, axisLabel: { color: '#94a3b8', fontSize: 10, formatter: (v: number) => `${fmtNum(v, 1)}%` }, splitLine: { lineStyle: { color: '#1e293b' } } },
    series: [
      { name: 'CE IV', type: 'line', smooth: true, showSymbol: false, data: strikes.map((s) => { const v = Number(s.ce?.iv); return Number.isFinite(v) ? (v <= 2 ? v * 100 : v) : null }), lineStyle: { color: '#34d399' }, itemStyle: { color: '#34d399' },
        markLine: atmStrikeLabel ? { symbol: 'none', silent: true, lineStyle: { color: '#38bdf8', type: 'dashed', width: 1 }, label: { show: false }, data: [{ xAxis: atmStrikeLabel }] } : undefined },
      { name: 'PE IV', type: 'line', smooth: true, showSymbol: false, data: strikes.map((s) => { const v = Number(s.pe?.iv); return Number.isFinite(v) ? (v <= 2 ? v * 100 : v) : null }), lineStyle: { color: '#f87171' }, itemStyle: { color: '#f87171' } },
    ],
  }), [strikes, strikeLabels, atmStrikeLabel])
  const oiOption = useMemo(() => ({
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    grid: { left: 55, right: 15, top: 28, bottom: 30 },
    legend: { top: 0, textStyle: { color: '#cbd5e1', fontSize: 11 } },
    xAxis: { type: 'category', data: visibleStrikes.map((s) => String(s.strike)), axisLabel: { color: '#94a3b8', fontSize: 10 }, axisLine: { lineStyle: { color: '#334155' } } },
    yAxis: { type: 'value', axisLabel: { color: '#94a3b8', fontSize: 10, formatter: (v: number) => fmtCompact(v) }, splitLine: { lineStyle: { color: '#1e293b' } } },
    series: [
      { name: 'CE OI', type: 'bar', stack: 'oi', data: visibleStrikes.map((s) => (s.ce?.oi ?? 0)), itemStyle: { color: '#10b981' },
        markLine: visibleStrikes.some((s: Json) => s.is_atm) ? { symbol: 'none', silent: true, lineStyle: { color: '#38bdf8', type: 'dashed', width: 1 }, label: { show: false }, data: [{ xAxis: String(visibleStrikes.find((s: Json) => s.is_atm)?.strike) }] } : undefined },
      { name: 'PE OI', type: 'bar', stack: 'oi', data: visibleStrikes.map((s) => (s.pe?.oi ?? 0)), itemStyle: { color: '#ef4444' } },
    ],
  }), [visibleStrikes])

  function legCells(leg: Json | null | undefined) {
    if (!leg) return <><td>—</td><td>—</td><td>—</td><td>—</td><td>—</td></>
    const hasBook = leg.bid !== null && leg.bid !== undefined && leg.ask !== null && leg.ask !== undefined
    return (
      <>
        <td>{fmtNum(leg.ltp, 2)}</td>
        <td className="text-xs text-slate-400">{hasBook ? `${fmtNum(leg.bid, 2)}/${fmtNum(leg.ask, 2)}` : '—'}</td>
        <td>
          {fmtCompact(leg.oi)}
          {leg.oi_change !== null && leg.oi_change !== undefined && (
            <span className={leg.oi_change >= 0 ? 'ml-1 text-emerald-400' : 'ml-1 text-rose-400'}>
              ({leg.oi_change >= 0 ? '+' : ''}{fmtCompact(leg.oi_change)})
            </span>
          )}
        </td>
        <td>{fmtNum(leg.iv, 1)}</td>
        <td>{fmtNum(leg.delta, 2)}</td>
      </>
    )
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {MARKET_SYMBOLS.map((sym) => (
          <button key={sym} onClick={() => setSymbol(sym)}
            className={`rounded px-3 py-1 text-sm ${symbol === sym ? 'bg-sky-600 text-white' : 'border border-slate-700 text-slate-300 hover:bg-slate-800'}`}>
            {sym}
          </button>
        ))}
        <span className="ml-auto text-xs text-slate-500">auto-refresh 5s · as of {data?.as_of ? fmtIst(data.as_of) : '—'}</span>
      </div>
      <ErrorBanner error={error} />
      {snap && (
        <Card title={`${symbol} · expiry ${snap.expiry || '—'} · DTE ${snap.dte_business ?? '—'}`}
          right={marketOpen
            ? <Pill className={snap.chain_ok ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30' : 'bg-rose-500/15 text-rose-300 ring-rose-500/30'}>
                {snap.chain_ok ? 'chain ok' : 'chain stale'} · age {fmtAge(snap.agg_age_s)}
              </Pill>
            : <Pill className="bg-slate-600/20 text-slate-300 ring-slate-600/40">FINAL · {snap.chain_ok ? 'session close' : 'chain stale'}</Pill>}>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4 lg:grid-cols-6">
            <KV label="Spot" value={fmtSpot(snap.spot)} />
            <KV label="Change %" value={<span className={Number(snap.change_pct) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{snap.change_pct !== null && snap.change_pct !== undefined ? `${Number(snap.change_pct) >= 0 ? '+' : ''}${fmtNum(snap.change_pct, 2)}%` : '—'}</span>} />
            <KV label="Future" value={fmtSpot(snap.future_ltp)} />
            <KV label="Basis" value={snap.basis !== null && snap.basis !== undefined ? `${Number(snap.basis) >= 0 ? '+' : ''}${fmtNum(snap.basis, 1)}` : '—'} />
            <KV label="ATM strike" value={fmtNum(snap.atm_strike, 0)} />
            <KV label="Straddle" value={snap.atm_straddle !== null && snap.atm_straddle !== undefined ? fmtNum(snap.atm_straddle, 1) : '—'} />
            <KV label="ATM IV" value={snap.atm_iv !== null && snap.atm_iv !== undefined ? `${fmtNum(snap.atm_iv, 1)}%` : '—'} />
            <KV label="PCR" value={fmtNum(snap.live_pcr, 2)} />
            <KV label="Max pain" value={fmtNum(snap.max_pain, 0)} />
            <KV label="Max OI CE / PE" value={`${fmtValue(snap.max_oi_ce)} / ${fmtValue(snap.max_oi_pe)}`} />
            <KV label="GEX regime" value={snap.gex_regime} />
            <KV label="GEX flip" value={fmtNum(snap.gex_flip_level, 0)} />
          </div>
        </Card>
      )}
      {(() => {
        const b3 = cockpit?.block3_live?.[symbol] as Json | undefined
          const age = b3?.age_sec as number | null | undefined
          const ageTone = (!marketOpen || age === null || age === undefined) ? 'text-slate-400' : age <= 30 ? 'text-emerald-400' : age > 60 ? 'text-rose-400' : 'text-amber-300'
          const i15 = b3?.i15_pass
          return (
            <Card title={`Live Block 3 · ${symbol}`} right={<span className={`text-xs ${ageTone}`}>{marketOpen ? `age ${fmtAge(age as number | null)}` : 'final session data'}</span>}>
              <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                <KV label="PCR_FLOW div" value={fmtNum(b3?.pcr_flow_div, 3)} />
                <KV label="OB_PRESSURE" value={fmtNum(b3?.ob_pressure_30s, 3)} />
                <KV label="Basis %" value={fmtNum(b3?.basis_pct, 3)} />
                <KV label="I15 liquidity" value={<span className={i15 === null || i15 === undefined ? 'text-slate-400' : i15 ? 'text-emerald-400' : 'text-rose-400'}>{i15 === null || i15 === undefined ? '—' : i15 ? 'PASS' : 'FAIL'}</span>} />
              </div>
            </Card>
          )
        })()}
      <Card title={`Intraday · spot vs futures${intraday?.date ? ` · ${intraday.date}` : ''}`}>
        <PriceChart points={intradayPoints} />
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="IV smile (current expiry)">
          {strikes.length > 0 ? <EChart option={smileOption} /> : <div className="text-sm text-slate-500">No chain data.</div>}
        </Card>
        <Card title="OI profile (ATM ±10 strikes)">
          {visibleStrikes.length > 0 ? <EChart option={oiOption} /> : <div className="text-sm text-slate-500">No chain data.</div>}
        </Card>
      </div>
      <Card title={`Chain ladder (${strikes.length} strikes · ${snap?.chain_fields ?? 0} legs)`}>
        <div className="max-h-[65vh] overflow-auto">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-slate-900 text-left text-xs uppercase text-slate-500">
              <tr>
                <th className="py-1" rowSpan={2}>Strike</th>
                <th colSpan={5} className="border-l border-slate-800 pl-2 text-center text-emerald-400">CALL (CE)</th>
                <th colSpan={5} className="border-l border-slate-800 pl-2 text-center text-rose-400">PUT (PE)</th>
              </tr>
              <tr className="text-[10px] text-slate-500">
                <th className="border-l border-slate-800 pl-2">LTP</th><th>Bid/Ask</th><th>OI (Δ)</th><th>IV</th><th>Δ</th>
                <th className="border-l border-slate-800 pl-2">LTP</th><th>Bid/Ask</th><th>OI (Δ)</th><th>IV</th><th>Δ</th>
              </tr>
            </thead>
            <tbody>
              {strikes.map((row: Json) => (
                <tr key={row.strike} className={`border-t border-slate-800/60 ${row.is_atm ? 'bg-sky-950/40' : ''}`}>
                  <td className="py-1 font-medium">{fmtNum(row.strike, 0)}{row.is_atm ? ' · ATM' : ''}</td>
                  {legCells(row.ce)}
                  {legCells(row.pe)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {strikes.length === 0 && <div className="py-2 text-sm text-slate-500">No live chain rows.</div>}
      </Card>
    </div>
  )
}

function ResearchGovernanceCard({ onAuthFail }: { onAuthFail: () => void }) {
  const [gov, setGov] = useState<Json | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const load = useCallback(async () => {
    try { setGov(await fetchResearchGovernance()); setErr(null) } catch (e) {
      if (e instanceof ApiError && e.status === 401) onAuthFail()
      setErr(e instanceof Error ? e.message : 'governance load failed')
    }
  }, [onAuthFail])
  useEffect(() => {
    void load()
    const t = window.setInterval(() => { void load() }, 60000)
    return () => window.clearInterval(t)
  }, [load])
  if (!gov) return <Card title="Research governance"><div className="text-sm text-slate-500">{err || 'Loading governance…'}</div></Card>
  const cs = gov.clean_sessions ?? {}
  const sa = gov.s_a ?? {}
  const h4 = gov.h_004_sh2 ?? {}
  const reg = gov.registry_summary ?? {}
  const hyps = (reg.hypotheses as Json[] | undefined) ?? []
  const fwd = Number(sa.forward_trades ?? 0)
  const ratePct = cs.rate_pct !== null && cs.rate_pct !== undefined ? Number(cs.rate_pct) : null
  const cleanTone = ratePct === null ? 'text-slate-300' : ratePct >= 95 ? 'text-emerald-300' : ratePct >= 85 ? 'text-amber-300' : 'text-rose-300'
  const l1Val = sa.avg_l1_slippage_pct_credit !== null && sa.avg_l1_slippage_pct_credit !== undefined ? Number(sa.avg_l1_slippage_pct_credit) : null
  const l1Tone = l1Val === null ? 'text-slate-400' : l1Val <= 3 ? 'text-emerald-300' : 'text-rose-300'
  const h4Pnl = Number(h4.pnl_inr ?? 0)
  return (
    <Card title="Research governance">
      <ErrorBanner error={err} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <KV label="Clean sessions" value={<span className={cleanTone}>{cs.clean ?? 0} / {cs.total ?? 0}{ratePct !== null ? ` (${fmtNum(ratePct, 1)}%)` : ''} · target 95%</span>} />
        <KV label="S-A gates" value={`${fwd} / ${sa.kill_gate_n ?? 20} kill · ${sa.promote_gate_n ?? 30} promote`} />
        <KV label="S-A L1 spread" value={<span className={l1Tone}>{l1Val !== null ? `${fmtNum(l1Val, 2)}%` : '—'} <span className="text-slate-500">≤3%</span></span>} />
        <KV label="H-004 SH2" value={<span>{h4.forward_trades ?? 0} trades · <span className={h4Pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(h4Pnl, 0)}</span></span>} />
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
        <Pill className={reg.eod_vrp_track === 'CLOSED' ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30' : 'bg-slate-500/15 text-slate-300 ring-slate-500/30'}>EOD VRP: {String(reg.eod_vrp_track ?? '—')}</Pill>
        <span className="text-slate-500">trials: {String(reg.total_trials ?? 0)}</span>
        {hyps.map((h: Json, i: number) => (
          <span key={i} className="rounded border border-slate-800 px-2 py-0.5 text-slate-300" title={String(h.title ?? '')}>
            {String(h.id).split(' ')[0]} <span className="text-slate-500">{String(h.status ?? '—')}</span>
            {h.dsr !== null && h.dsr !== undefined ? ` · DSR ${fmtNum(h.dsr, 2)}` : ''}
          </span>
        ))}
      </div>
    </Card>
  )
}

function ResearchPage({ onAuthFail }: { onAuthFail: () => void }) {
  const [shadow, setShadow] = useState<Json | null>(null)
  const [lab, setLab] = useState<Json | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [s, l] = await Promise.all([
        api<Json>('/api/v1/research/shadow'),
        api<Json>('/api/v1/research/lab'),
      ])
      setShadow(s); setLab(l); setError(null)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [onAuthFail])
  useEffect(() => { void load() }, [load])

  const summary = shadow?.summary as Json | undefined
  const rows = (shadow?.rows as Json[] | undefined) ?? []
  const runs = (lab?.runs as Json[] | undefined) ?? []
  const forward = Number(summary?.forward_rows ?? 0)
  const needed = Number(summary?.gate_needed ?? 30)
  const pct = Math.min(100, needed > 0 ? (forward / needed) * 100 : 0)

  return (
    <div className="space-y-4">
      <ResearchGovernanceCard onAuthFail={onAuthFail} />
      <Card title="Shadow ledger — BANKNIFTY S-A (frozen rule)"
        right={<button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800">Refresh</button>}>
        <ErrorBanner error={error} />
        {!shadow?.present ? <div className="text-sm text-slate-500">No shadow ledger yet (data/shadow/s_a.parquet).</div> : (
          <>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <KV label="Forward trades" value={`${forward} / ${needed}`} />
              <KV label="Forward P&L" value={<span className={Number(summary?.forward_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(summary?.forward_pnl, 2)}</span>} />
              <KV label="In-sample trades" value={summary?.in_sample_rows} />
              <KV label="In-sample P&L" value={<span className={Number(summary?.in_sample_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(summary?.in_sample_pnl, 2)}</span>} />
            </div>
            <div className="relative mt-3 h-2 w-full rounded bg-slate-800">
              <div className="h-2 rounded bg-sky-500" style={{ width: `${pct}%` }} />
              <div className="absolute -top-1 h-4 w-0.5 bg-rose-400" style={{ left: `${Math.min(100, (20 / Math.max(1, needed)) * 100)}%` }} title="Kill gate: 20 forward trades" />
              <div className="absolute -top-1 h-4 w-0.5 bg-emerald-400" style={{ left: '100%' }} title="Promotion gate: 30 forward trades" />
            </div>
            <div className="mt-1 flex flex-wrap justify-between text-[11px] text-slate-500">
              <span>Promotion gate: ≥ {needed} forward trades with bootstrap CI &gt; 0 after 2× costs. Forward rows only count from 2026-12-16.</span>
              <span>kill 20 · promote {needed}</span>
            </div>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-left text-xs uppercase text-slate-500">
                  <tr><th className="py-1">Date</th><th>Bucket</th><th>Symbol</th><th className="pl-3 text-right">P&amp;L</th><th className="px-3 text-right">R</th><th className="px-3 text-right">L1 spread</th><th className="px-2">I15</th><th className="pl-3">Exit</th></tr>
                </thead>
                <tbody>
                  {rows.map((r: Json, i: number) => {
                    const pnl = r.net_pnl ?? r.pnl
                    const rMult = r.r_multiple ?? (pnl !== null && pnl !== undefined ? Number(pnl) / 10000 : null)
                    const l1a = r.entry_leg_short_spread_pct
                    const l1b = r.entry_leg_wing_spread_pct
                    const l1Txt = (l1a !== null && l1a !== undefined) || (l1b !== null && l1b !== undefined)
                      ? `${l1a !== null && l1a !== undefined ? fmtNum(l1a, 2) : '—'} / ${l1b !== null && l1b !== undefined ? fmtNum(l1b, 2) : '—'}`
                      : '—'
                    return (
                      <tr key={i} className="border-t border-slate-800/60">
                        <td className="py-1">{String(r.date ?? '—')}</td>
                        <td><Pill className={r.bucket === 'forward' ? 'bg-sky-500/15 text-sky-300 ring-sky-500/30' : 'bg-slate-600/20 text-slate-400 ring-slate-600/40'}>{String(r.bucket)}</Pill></td>
                        <td>{String(r.symbol ?? '—')}</td>
                        <td className={`pl-3 text-right font-mono ${(pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{fmtInr(pnl, 2)}</td>
                        <td className="px-3 text-right font-mono">{rMult !== null && rMult !== undefined && Number.isFinite(Number(rMult)) ? fmtNum(rMult, 2) : '—'}</td>
                        <td className="px-3 text-right font-mono text-xs text-slate-300">{l1Txt}</td>
                        <td className="px-2">{r.entry_i15_pass === null || r.entry_i15_pass === undefined ? '—' : r.entry_i15_pass ? <span className="text-emerald-400">pass</span> : <span className="text-rose-400">fail</span>}</td>
                        <td className="pl-3 text-slate-400">{String(r.exit_reason ?? (pnl !== null && pnl !== undefined ? ((pnl ?? 0) >= 0 ? 'target/time' : 'stop') : '—'))}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </Card>
      <Card title={`Strategy lab runs (${runs.length})`}>
        {runs.length === 0 ? <div className="text-sm text-slate-500">No lab runs found.</div> : (
          <div className="space-y-3">
            {runs.map((run: Json) => (
              <div key={String(run.name)} className="rounded border border-slate-800 bg-slate-950/40 p-3">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium text-slate-200">{String(run.name)}</span>
                  <span className="text-xs text-slate-500">{fmtIst(String(run.modified))}</span>
                </div>
                {Array.isArray(run.preview) && run.preview.length > 0 && (
                  <pre className="mt-2 overflow-auto whitespace-pre-wrap rounded bg-slate-950 p-2 text-[11px] text-slate-400">{run.preview.join('\n')}</pre>
                )}
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  )
}

const PRIMARY_KINDS = [
  { id: 'intraday', label: 'Intraday' },
  { id: 'positional', label: 'Positional' },
]
const OTHER_KINDS = [
  { id: '', label: 'All kinds' },
  { id: 'system', label: 'System' },
  { id: 'paper', label: 'Paper' },
  { id: 'session', label: 'Session' },
  { id: 'live_options', label: 'Live options' },
]

function alertPriorityClass(priority: string): string {
  if (priority === 'CRITICAL') return 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
  if (priority === 'HIGH') return 'bg-amber-500/15 text-amber-300 ring-amber-500/30'
  if (priority === 'MEDIUM') return 'bg-sky-500/15 text-sky-300 ring-sky-500/30'
  return 'bg-slate-600/20 text-slate-400 ring-slate-600/40'
}

function alertBorderClass(priority: string, read: boolean): string {
  if (read) return 'border-slate-800 opacity-70'
  if (priority === 'CRITICAL') return 'border-l-4 border-l-rose-500 border-slate-800'
  if (priority === 'HIGH') return 'border-l-4 border-l-amber-400 border-slate-800'
  if (priority === 'MEDIUM') return 'border-l-4 border-l-sky-500 border-slate-800'
  return 'border-slate-800'
}

function Sparkline({ points }: { points: number[] }) {
  if (points.length === 0) return <div className="h-7 w-full rounded bg-slate-800/40" />
  const min = Math.min(...points)
  const max = Math.max(...points)
  const span = max - min || 1
  const w = 120, h = 28
  const path = points.map((v, i) => {
    const x = points.length === 1 ? w / 2 : (i / (points.length - 1)) * w
    const y = h - 2 - ((v - min) / span) * (h - 4)
    return `${i === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`
  }).join(' ')
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="h-7 w-full">
      <path d={path} fill="none" stroke="#38bdf8" strokeWidth="1.5" />
    </svg>
  )
}

function FactorSection({ stance, factors }: { stance: 'BULLISH' | 'BEARISH'; factors: AlertFactor[] }) {
  const box = stance === 'BULLISH' ? 'border-emerald-500/20 bg-emerald-500/5' : 'border-rose-500/20 bg-rose-500/5'
  const text = stance === 'BULLISH' ? 'text-emerald-300' : 'text-rose-300'
  return (
    <div className={`rounded border p-2 ${box}`}>
      <div className="mb-1 flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider">
        <span className={text}>{stance}</span>
        <span className="text-slate-500">{factors.length}</span>
      </div>
      <div className="space-y-1">
        {factors.map((f, i) => (
          <div key={`${f.label}-${i}`} className="border-t border-slate-800/60 pt-1 first:border-t-0 first:pt-0">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-xs font-medium text-slate-100">{f.label}</span>
                  {f.badge && <span className="rounded bg-slate-700/40 px-1.5 py-0.5 text-[10px] text-slate-200">{f.badge}</span>}
                </div>
                {f.detail && <div className="mt-0.5 text-[11px] leading-snug text-slate-400">{f.detail}</div>}
              </div>
              {f.value && <span className="max-w-[55%] shrink-0 text-right font-mono text-[11px] text-slate-200">{f.value}</span>}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

function NeutralTiles({ factors }: { factors: AlertFactor[] }) {
  return (
    <div className="mt-3">
      <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">Context / Neutral</div>
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
        {factors.map((f, i) => (
          <div key={`${f.label}-${i}`} className="rounded border border-slate-800 bg-slate-950/40 p-2">
            <div className="flex items-start justify-between gap-2">
              <span className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">{f.label}</span>
              {f.badge && <span className="rounded bg-slate-700/40 px-1.5 py-0.5 text-[10px] text-slate-200">{f.badge}</span>}
            </div>
            <div className="mt-0.5 font-mono text-xs text-slate-100">{f.value}</div>
            {f.detail && <div className="mt-0.5 text-[11px] leading-snug text-slate-400">{f.detail}</div>}
          </div>
        ))}
      </div>
    </div>
  )
}

function LevelsRow({ levels }: { levels: AlertLevels }) {
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 rounded border border-slate-800 bg-slate-950/40 px-2 py-1.5 text-xs">
      <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">OI levels</span>
      {levels.support && <span className="text-emerald-300">S {levels.support}</span>}
      {levels.range && <span className="font-mono text-slate-300">Range {levels.range}</span>}
      {levels.resistance && <span className="text-rose-300">R {levels.resistance}</span>}
    </div>
  )
}

function SetupConditionsList({ conditions, twoColumn = true }: { conditions: AlertCondition[]; twoColumn?: boolean }) {
  if (conditions.length === 0) return <div className="text-xs text-slate-500">No condition detail captured.</div>
  return (
    <div>
      <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">Conditions</div>
      <div className={`grid gap-1.5 ${twoColumn ? 'sm:grid-cols-2' : ''}`}>
        {conditions.map((c, i) => (
          <div key={`${c.label}-${i}`}
            className={`flex items-start gap-2 rounded border px-2 py-1 ${c.passed ? 'border-slate-800 bg-slate-950/40' : 'border-amber-500/30 bg-amber-500/5'}`}>
            <span className={`mt-0.5 text-xs ${c.passed ? 'text-emerald-400' : 'text-amber-400'}`}>{c.passed ? '✓' : '✕'}</span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className={`text-xs font-medium ${c.passed ? 'text-slate-100' : 'text-amber-200'}`}>{c.label}</span>
                {!c.passed && <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">not confirmed</span>}
              </div>
              {c.metric && !(!c.passed && /^not confirmed$/i.test(c.metric.trim())) && (
                <div className="break-words text-[11px] leading-snug text-slate-400">{c.metric}</div>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

function SetupBoxVisual({ box }: { box: AlertBox }) {
  const floor = box.floor
  const ceiling = box.ceiling
  const hasRange = floor !== undefined && ceiling !== undefined && ceiling > floor
  const posPct = (value?: number) => {
    if (!hasRange || value === undefined) return null
    return Math.max(2, Math.min(98, ((value - floor!) / (ceiling! - floor!)) * 100))
  }
  const spotPct = posPct(box.spot)
  const maxPainPct = posPct(box.maxPain)
  const floorDistPct = hasRange && box.spot !== undefined ? ((box.spot - floor!) / floor!) * 100 : null
  const ceilDistPct = hasRange && box.ceiling !== undefined && box.spot ? ((box.ceiling - box.spot) / box.spot) * 100 : null
  const fmtVal = (value?: number) => value === undefined ? '—' : value.toLocaleString('en-IN', { maximumFractionDigits: 0 })
  return (
    <div className="rounded border border-slate-800 bg-slate-950/40 p-3">
      <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-500">
        <span>Range box</span>
        {box.widthPct !== undefined && <span>{fmtNum(box.widthPct, 1)}% wide</span>}
      </div>
      <div className="mt-2 flex items-end justify-between gap-2 font-mono">
        <div>
          <div className="text-[10px] uppercase text-slate-500">Put floor</div>
          <div className="text-sm text-emerald-300">{fmtVal(box.floor)}</div>
        </div>
        <div className="text-center">
          <div className="text-[10px] uppercase text-slate-500">Spot</div>
          <div className="text-sm text-slate-100">{fmtVal(box.spot)}</div>
        </div>
        <div className="text-right">
          <div className="text-[10px] uppercase text-slate-500">Call ceiling</div>
          <div className="text-sm text-rose-300">{fmtVal(box.ceiling)}</div>
        </div>
      </div>
      {hasRange && (
        <div className="relative mt-2 h-2 rounded bg-slate-800">
          <div className="absolute inset-y-0 left-0 right-0 rounded bg-sky-500/15" />
          {spotPct !== null && (
            <div className="absolute top-1/2 h-3.5 w-1 -translate-x-1/2 -translate-y-1/2 rounded bg-sky-400"
              style={{ left: `${spotPct}%` }} title={`Spot ${fmtVal(box.spot)}`} />
          )}
          {maxPainPct !== null && (
            <div className="absolute top-1/2 h-3.5 w-1 -translate-x-1/2 -translate-y-1/2 rounded bg-amber-400"
              style={{ left: `${maxPainPct}%` }} title={`Max pain ${fmtVal(box.maxPain)}`} />
          )}
        </div>
      )}
      <div className="mt-1 flex flex-wrap justify-between gap-2 text-[11px] text-slate-400">
        {box.maxPain !== undefined && (
          <span>
            Max pain {fmtVal(box.maxPain)}
            {box.maxPainDevPct !== undefined ? ` (${fmtNum(Math.abs(box.maxPainDevPct), 1)}% ${box.maxPainDevPct >= 0 ? 'above' : 'below'})` : ''}
          </span>
        )}
        {floorDistPct !== null && ceilDistPct !== null && (
          <span>{fmtNum(floorDistPct, 1)}% above floor · {fmtNum(ceilDistPct, 1)}% below ceiling</span>
        )}
      </div>
    </div>
  )
}

function SetupCardView({ setup }: { setup: AlertSetup }) {
  const isRange = setup.type === 'RANGE_BOUND_SETUP'
  const isGamma = setup.type === 'GAMMA_TRAP'
  const isSkew = setup.type === 'SKEW_FADE_SETUP'
  const total = setup.conditionsTotal
  const actualMet = setup.conditions.length > 0 ? setup.conditions.filter((c) => c.passed).length : setup.conditionsMet
  const met = Math.min(total, actualMet)
  const missing = setup.conditions.filter((c) => !c.passed).map((c) => c.label)
  const typeTone = isGamma
    ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
    : isSkew
      ? 'bg-indigo-500/15 text-indigo-200 ring-indigo-500/30'
      : 'bg-sky-500/15 text-sky-300 ring-sky-500/30'
  const typeLabel = isGamma ? 'CLOSE SHORTS NOW' : isSkew ? 'Skew fade' : 'Neutral · Range premium'
  const dirTone = setup.direction === 'BULLISH'
    ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
    : setup.direction === 'BEARISH'
      ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
      : 'bg-slate-600/20 text-slate-300 ring-slate-600/40'
  const segments = setup.conditions.length > 0
    ? setup.conditions
    : Array.from({ length: total }, (_, i) => ({ label: '', passed: i < met }))
  return (
    <div className="mt-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Pill className={typeTone}>{typeLabel}</Pill>
          <span className="text-sm font-semibold text-slate-100">{setup.title}</span>
          {setup.direction && <Pill className={dirTone}>{setup.direction}</Pill>}
        </div>
        <div className="flex items-center gap-2 text-xs">
          <span className={met >= total ? 'text-emerald-300' : 'text-amber-300'}>{met}/{total} conditions</span>
          <div className="flex gap-0.5">
            {segments.map((seg, i) => (
              <span key={i} className={`h-2 w-4 rounded-sm ${seg.passed ? 'bg-emerald-500' : 'bg-amber-500/70'}`} />
            ))}
          </div>
        </div>
      </div>
      {met < total && (
        <div className="text-[11px] text-amber-300/90">
          Qualified at {met}/{total} minimum{missing.length > 0 ? ` — not confirmed: ${missing.join(', ')}` : ''}
        </div>
      )}
      {isGamma && (
        <div className="rounded border border-rose-500/30 bg-rose-500/10 px-2 py-1 text-xs text-rose-200">
          Kill-switch: breakout conditions confirmed — close short option positions now.
        </div>
      )}
      {isSkew && setup.tradeLine && (
        <div className="rounded border border-indigo-500/25 bg-indigo-500/5 px-2 py-1 text-xs text-slate-200">
          Trade: {setup.tradeLine}
        </div>
      )}
      {isRange ? (
        <div className="grid gap-3 xl:grid-cols-2">
          {setup.box && <SetupBoxVisual box={setup.box} />}
          <SetupConditionsList conditions={setup.conditions} />
        </div>
      ) : (
        <SetupConditionsList conditions={setup.conditions} />
      )}
      {setup.mode && (
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
          <Pill className="bg-slate-700/30 text-slate-300 ring-slate-600/40">Mode: {setup.mode}</Pill>
        </div>
      )}
    </div>
  )
}

function AlertItemCard({ a, onMarkRead, onNavigate, expanded, onToggle }: {
  a: Json; onMarkRead: (id: number) => void; onNavigate: (link: Json) => void
  expanded: boolean; onToggle: () => void
}) {
  const parsed = useMemo(() => parseAlertContent(a), [a])
  const setup = parsed.setupCard
  const fallbackBody = parsed.cleanedLines.join('\n')
  const long = fallbackBody.split('\n').length > 6 || fallbackBody.length > 420
  const effectivePriority = parsed.priority || String(a.priority || 'MEDIUM')
  const dir = parsed.direction || (a.direction ? String(a.direction).toUpperCase() : null)
  const conviction = parsed.convictionPct
  const chg = parsed.changePct
  const compact = !expanded
  const bullish = compact ? parsed.bullish.slice(0, 2) : parsed.bullish
  const bearish = compact ? parsed.bearish.slice(0, 2) : parsed.bearish
  const neutral = compact ? parsed.neutral.slice(0, 3) : parsed.neutral
  const hiddenCount = (parsed.bullish.length - bullish.length) + (parsed.bearish.length - bearish.length) + (parsed.neutral.length - neutral.length)
  const showToggle = parsed.isAnalysis || setup ? true : (long || parsed.hasMore)
  const directionTone = dir === 'BULLISH'
    ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
    : dir === 'BEARISH'
      ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
      : 'bg-slate-600/20 text-slate-300 ring-slate-600/40'
  return (
    <div className={`rounded border bg-slate-900/70 p-3 ${alertBorderClass(effectivePriority, Boolean(a.read))}`}>
      <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
        <Pill className={alertPriorityClass(effectivePriority)}>{effectivePriority}</Pill>
        <Pill className="bg-slate-700/30 text-slate-300 ring-slate-600/40">{String(a.kind)}</Pill>
        {a.symbol && (
          <button onClick={() => onNavigate({ page: 'market', symbol: a.symbol })}
            className="rounded bg-sky-500/10 px-1.5 py-0.5 text-sky-300 ring-1 ring-inset ring-sky-500/30 hover:bg-sky-500/20">
            {String(a.symbol)}
          </button>
        )}
        {parsed.price && (
          <span className="font-mono text-slate-200">
            {parsed.price}
            {chg !== null && Number.isFinite(chg) && (
              <span className={chg >= 0 ? ' ml-1 text-emerald-400' : ' ml-1 text-rose-400'}>
                {chg >= 0 ? '▲' : '▼'} {chg >= 0 ? '+' : ''}{fmtNum(chg, 2)}%
              </span>
            )}
          </span>
        )}
        {a.setup && !setup && <Pill className="bg-emerald-500/10 text-emerald-300 ring-emerald-500/25">{String(a.setup)}</Pill>}
        <span className="font-mono text-slate-400">{fmtTimeIst(a.ts)}</span>
        {Number(a.dup_count) > 1 && (
          <Pill className="bg-slate-700/30 text-slate-300 ring-slate-600/40">×{Number(a.dup_count)}</Pill>
        )}
        {!a.read && <span className="ml-auto h-2 w-2 rounded-full bg-sky-400" />}
      </div>

      {setup ? (
        <SetupCardView setup={setup} />
      ) : parsed.isAnalysis ? (
        <>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <span className="text-[11px] uppercase tracking-wide text-slate-500">Score</span>
            <span className="font-mono text-lg font-semibold text-slate-100">{fmtNum(parsed.score, 1)}</span>
            {dir && <Pill className={directionTone}>{dir}</Pill>}
            {conviction !== null && <span className="text-xs text-slate-400">{fmtNum(conviction, 1)}% conviction</span>}
            {parsed.alignment && <span className="text-[11px] text-slate-500">{parsed.alignment}</span>}
          </div>
          {conviction !== null && (
            <div className="mt-1 h-1.5 w-full max-w-md overflow-hidden rounded bg-slate-800">
              <div className={dir === 'BULLISH' ? 'h-1.5 rounded bg-emerald-500' : dir === 'BEARISH' ? 'h-1.5 rounded bg-rose-500' : 'h-1.5 rounded bg-slate-400'}
                style={{ width: `${Math.max(0, Math.min(100, Number(conviction) || 0))}%` }} />
            </div>
          )}
          {(bullish.length > 0 || bearish.length > 0) && (
            <div className="mt-3 grid gap-2 lg:grid-cols-2">
              {bullish.length > 0 && <FactorSection stance="BULLISH" factors={bullish} />}
              {bearish.length > 0 && <FactorSection stance="BEARISH" factors={bearish} />}
            </div>
          )}
          {neutral.length > 0 && <NeutralTiles factors={neutral} />}
          {parsed.levels && <LevelsRow levels={parsed.levels} />}
          {compact && hiddenCount > 0 && (
            <div className="mt-1 text-[11px] text-slate-500">+{hiddenCount} more factor{hiddenCount === 1 ? '' : 's'} — Show details</div>
          )}
        </>
      ) : (
        <>
          <div className={`text-sm font-semibold ${a.read ? 'text-slate-400' : 'text-slate-100'}`}>{String(a.title || '')}</div>
          {fallbackBody && (
            <div className={`mt-1 whitespace-pre-wrap text-xs leading-relaxed text-slate-300 ${long && !expanded ? 'max-h-24 overflow-hidden' : ''}`}>
              {fallbackBody}
            </div>
          )}
        </>
      )}

      <div className="mt-2 flex flex-wrap gap-2 text-xs">
        {showToggle && (
          <button onClick={onToggle} className="text-[11px] text-sky-400 hover:underline">
            {expanded ? 'Show less' : (parsed.isAnalysis || setup) ? 'Show details' : 'Show more'}
          </button>
        )}
        {!a.read && (
          <button onClick={() => onMarkRead(Number(a.id))}
            className="rounded border border-slate-700 px-2 py-0.5 hover:bg-slate-800">Mark read</button>
        )}
        {(a.link || a.symbol) && (
          <button onClick={() => { if (!a.read) onMarkRead(Number(a.id)); if (a.link && typeof a.link === 'object') onNavigate(a.link as Json); else if (a.symbol) onNavigate({ page: 'market', symbol: a.symbol }) }}
            className="rounded border border-slate-700 px-2 py-0.5 hover:bg-slate-800">Open</button>
        )}
      </div>
    </div>
  )
}

function StockDetailPanel({ detail, symbol, kind, loading, onClose, onMarkRead, onNavigate, expandedIds, onToggle }: {
  detail: Json | null; symbol: string; kind: string; loading: boolean
  onClose: () => void
  onMarkRead: (id: number) => void
  onNavigate: (link: Json) => void
  expandedIds: Record<number, boolean>
  onToggle: (id: number) => void
}) {
  const [section, setSection] = useState<'alerts' | 'trades'>('alerts')
  const series = useMemo(() => ((detail?.score_series as Json[] | undefined) ?? []), [detail])
  const alerts = (detail?.alerts as Json[] | undefined) ?? []
  const orderedAlerts = useMemo(
    () => [...alerts].sort((a: Json, b: Json) => String(b.ts || '').localeCompare(String(a.ts || ''))),
    [alerts],
  )
  const trades = (detail?.trades as Json[] | undefined) ?? []
  const latestParsed = useMemo(
    () => (orderedAlerts.length > 0 ? parseAlertContent(orderedAlerts[0]) : null),
    [orderedAlerts],
  )
  const scores = useMemo(
    () => series.map((p: Json) => Number(p.score)).filter((v: number) => Number.isFinite(v)),
    [series],
  )
  const latestScore = scores.length > 0 ? scores[scores.length - 1] : null
  const latestDelta = scores.length > 1 ? latestScore! - scores[scores.length - 2] : null
  const latestDirection = latestParsed?.direction || (orderedAlerts[0]?.direction ? String(orderedAlerts[0].direction).toUpperCase() : null)
  const latestConviction = latestParsed?.convictionPct ?? null
  const latestPriority = latestParsed?.priority || (orderedAlerts[0]?.priority ? String(orderedAlerts[0].priority) : null)
  const directionTone = latestDirection === 'BULLISH'
    ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
    : latestDirection === 'BEARISH'
      ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
      : 'bg-slate-600/20 text-slate-300 ring-slate-600/40'
  const scoreOption = useMemo(() => ({
    backgroundColor: 'transparent', tooltip: { trigger: 'axis' },
    grid: { left: 42, right: 12, top: 20, bottom: 26 },
    xAxis: { type: 'category', data: series.map((p: Json) => String(p.ts).slice(11, 16)), axisLabel: { color: '#94a3b8', fontSize: 10 } },
    yAxis: { type: 'value', axisLabel: { color: '#94a3b8', fontSize: 10 }, splitLine: { lineStyle: { color: '#1e293b' } } },
    series: [{ name: 'Score', type: 'line', smooth: true, showSymbol: false, data: series.map((p: Json) => p.score), lineStyle: { color: '#38bdf8' }, areaStyle: { color: 'rgba(56,189,248,0.10)' } }],
  }), [series])
  const headerSymbol = String(detail?.symbol || symbol || '')
  const closeButton = (
    <button onClick={onClose} aria-label="Close stock details" title="Close"
      className="rounded border border-slate-700 p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100 focus:outline-none focus-visible:ring-1 focus-visible:ring-sky-500">
      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4" aria-hidden="true">
        <path d="M5 5l10 10M15 5L5 15" strokeLinecap="round" />
      </svg>
    </button>
  )

  if (loading) {
    return (
      <div>
        <div className="mb-3 flex items-start justify-between gap-2">
          <div>
            <div className="text-base font-semibold text-slate-100">{headerSymbol}</div>
            <div className="text-[11px] text-slate-500">Loading details…</div>
          </div>
          {closeButton}
        </div>
        <div className="animate-pulse space-y-2">
          <div className="grid grid-cols-3 gap-2">
            <div className="h-12 rounded bg-slate-800/60" />
            <div className="h-12 rounded bg-slate-800/60" />
            <div className="h-12 rounded bg-slate-800/60" />
          </div>
          <div className="h-40 rounded bg-slate-800/60" />
          <div className="h-16 rounded bg-slate-800/60" />
          <div className="h-16 rounded bg-slate-800/60" />
        </div>
      </div>
    )
  }

  if (!detail) {
    return (
      <div>
        <div className="mb-2 flex items-center justify-between gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">Stock detail</span>
          {closeButton}
        </div>
        <div className="text-sm text-slate-500">Could not load details for {headerSymbol || 'this stock'}.</div>
      </div>
    )
  }

  return (
    <div>
      <div className="mb-3 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-base font-semibold text-slate-100">
            <span className="truncate">{headerSymbol}</span>
            {alerts.some((a: Json) => !a.read) && <span className="h-2 w-2 shrink-0 rounded-full bg-sky-400" title="Unread alerts" />}
          </div>
          <div className="text-[11px] text-slate-500">{String(detail.date || '')} · {kind}</div>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <button onClick={() => onNavigate({ page: 'market', symbol: headerSymbol })}
            className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800">Market</button>
          {closeButton}
        </div>
      </div>

      <div className="mb-3 grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-5">
        <div className="rounded border border-slate-800 bg-slate-950/50 p-2">
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Latest score</div>
          <div className="mt-0.5 font-mono text-sm text-slate-100">
            {fmtNum(latestScore, 1)}
            {latestDelta !== null && (
              <span className={latestDelta >= 0 ? ' ml-1 text-emerald-400' : ' ml-1 text-rose-400'}>
                {latestDelta >= 0 ? '▲' : '▼'} {fmtNum(Math.abs(latestDelta), 1)}
              </span>
            )}
          </div>
        </div>
        <div className="rounded border border-slate-800 bg-slate-950/50 p-2">
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Direction</div>
          <div className="mt-0.5 flex items-center gap-2">
            {latestDirection && <Pill className={directionTone}>{latestDirection}</Pill>}
            {latestConviction !== null && <span className="font-mono text-sm text-slate-100">{fmtNum(latestConviction, 1)}%</span>}
          </div>
          {latestConviction !== null && (
            <div className="mt-1 h-1.5 w-full overflow-hidden rounded bg-slate-800">
              <div className={latestDirection === 'BULLISH' ? 'h-1.5 rounded bg-emerald-500' : latestDirection === 'BEARISH' ? 'h-1.5 rounded bg-rose-500' : 'h-1.5 rounded bg-slate-400'}
                style={{ width: `${Math.max(0, Math.min(100, latestConviction))}%` }} />
            </div>
          )}
        </div>
        <div className="rounded border border-slate-800 bg-slate-950/50 p-2">
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Alerts</div>
          <div className="mt-0.5 font-mono text-sm text-slate-100">{Number(detail.count ?? alerts.length)}</div>
        </div>
        <div className="rounded border border-slate-800 bg-slate-950/50 p-2">
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Paper trades</div>
          <div className="mt-0.5 font-mono text-sm text-slate-100">{trades.length}</div>
        </div>
        <div className="rounded border border-slate-800 bg-slate-950/50 p-2">
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Latest alert</div>
          <div className="mt-0.5 flex flex-wrap items-center gap-1.5">
            {latestPriority && <Pill className={alertPriorityClass(latestPriority)}>{latestPriority}</Pill>}
            <span className="font-mono text-slate-300">{orderedAlerts[0]?.ts ? fmtTimeIst(orderedAlerts[0].ts) : '—'}</span>
          </div>
        </div>
      </div>

      <div className="mb-3">
        {series.length > 0
          ? <EChart option={scoreOption} height={190} />
          : <div className="text-xs text-slate-500">No analysis score series captured for this stock/date.</div>}
      </div>

      <div className="mb-2 flex gap-1 border-b border-slate-800 text-xs">
        <button onClick={() => setSection('alerts')}
          className={`px-2 py-1 ${section === 'alerts' ? 'border-b-2 border-sky-500 text-sky-300' : 'text-slate-400 hover:text-slate-200'}`}>
          Alerts ({Number(detail.count ?? alerts.length)})
        </button>
        <button onClick={() => setSection('trades')}
          className={`px-2 py-1 ${section === 'trades' ? 'border-b-2 border-sky-500 text-sky-300' : 'text-slate-400 hover:text-slate-200'}`}>
          Paper trades ({trades.length})
        </button>
      </div>

      {section === 'alerts' ? (
        <div className="space-y-2">
          {orderedAlerts.length === 0 ? <div className="text-xs text-slate-500">No alerts for this symbol.</div> : orderedAlerts.map((a: Json) => (
            <AlertItemCard key={Number(a.id)} a={a} onMarkRead={onMarkRead} onNavigate={onNavigate}
              expanded={Boolean(expandedIds[Number(a.id)])} onToggle={() => onToggle(Number(a.id))} />
          ))}
        </div>
      ) : (
        <div className="overflow-x-auto">
          {trades.length === 0 ? <div className="text-xs text-slate-500">No paper trades for this symbol.</div> : (
            <table className="w-full text-xs">
              <thead className="text-left text-slate-500"><tr><th className="py-1">Exit</th><th>Strategy</th><th>P&amp;L</th><th>Reason</th></tr></thead>
              <tbody>
                {trades.slice(0, 20).map((t: Json, i: number) => (
                  <tr key={i} className="border-t border-slate-800/60">
                    <td className="py-1 text-slate-400">{fmtIst(t.exit_iso ?? t.entry_iso).slice(-8)}</td>
                    <td>{String(t.strategy)}</td>
                    <td className={(t.pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(t.pnl, 2)}</td>
                    <td>{String(t.exit_reason ?? '—')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  )
}

function AlertsPage({ session, snapshot, onAuthFail, onNavigate }: {
  session: Session
  snapshot: Json | null
  onAuthFail: () => void
  onNavigate: (link: Json) => void
}) {
  const [kind, setKind] = useState('intraday')
  const [view, setView] = useState<'stocks' | 'timeline' | 'activity'>('stocks')
  const [date, setDate] = useState(todayIst())
  const [unreadOnly, setUnreadOnly] = useState(false)
  const [escalatedOnly, setEscalatedOnly] = useState(false)
  const [sortMode, setSortMode] = useState<'important' | 'newest'>('important')
  const [symbol, setSymbol] = useState('')
  const [q, setQ] = useState('')
  const [groups, setGroups] = useState<Json[]>([])
  const [items, setItems] = useState<Json[]>([])
  const [activity, setActivity] = useState<Json | null>(null)
  const [sessionEvents, setSessionEvents] = useState<Json[]>([])
  const [stockDetail, setStockDetail] = useState<Json | null>(null)
  const [selectedSymbol, setSelectedSymbol] = useState('')
  const [stockLoading, setStockLoading] = useState(false)
  const openReqRef = useRef(0)
  const loadAbortRef = useRef<AbortController | null>(null)
  const detailRef = useRef<HTMLDivElement | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [info, setInfo] = useState<string | null>(null)
  const [expandedIds, setExpandedIds] = useState<Record<number, boolean>>({})
  const [busy, setBusy] = useState(false)

  const isPrimary = kind === 'intraday' || kind === 'positional'
  const headers = useMemo(() => ({ 'X-CSRF-Token': session.csrf }), [session.csrf])

  const load = useCallback(async () => {
    loadAbortRef.current?.abort()
    const ctrl = new AbortController()
    loadAbortRef.current = ctrl
    try {
      const p = new URLSearchParams({ date })
      if (kind) p.set('kind', kind)
      if (unreadOnly) p.set('unread', '1')
      if (isPrimary && view === 'stocks') {
        const d = await api<Json>(`/api/v1/alerts/grouped?${p.toString()}`, { signal: ctrl.signal })
        setGroups(d.groups ?? [])
      } else if (isPrimary && view === 'activity') {
        p.set('bucket_minutes', '15')
        setActivity(await api<Json>(`/api/v1/alerts/activity?${p.toString()}`, { signal: ctrl.signal }))
      } else {
        if (escalatedOnly) p.set('escalated', '1')
        if (symbol.trim()) p.set('symbol', symbol.trim().toUpperCase())
        if (q.trim()) p.set('q', q.trim())
        p.set('limit', '200')
        const d = await api<Json>(`/api/v1/alerts?${p.toString()}`, { signal: ctrl.signal })
        setItems(d.items ?? [])
      }
      setError(null)
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    } finally {
      if (loadAbortRef.current === ctrl) loadAbortRef.current = null
    }
  }, [date, kind, view, unreadOnly, escalatedOnly, symbol, q, isPrimary, onAuthFail])

  const loadSession = useCallback(async () => {
    try {
      const d = await api<Json>(`/api/v1/alerts/session?date=${encodeURIComponent(date)}`)
      setSessionEvents(d.items ?? [])
    } catch { /* optional */ }
  }, [date])

  const closeStock = useCallback(() => {
    openReqRef.current += 1
    setStockDetail(null)
    setSelectedSymbol('')
    setStockLoading(false)
  }, [])

  const scrollToDetail = useCallback(() => {
    const el = detailRef.current
    if (!el) return
    const reduce = typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches
    el.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' })
  }, [])

  useEffect(() => { void load(); void loadSession() }, [load, loadSession])
  useEffect(() => { closeStock() }, [date, kind, view, isPrimary, closeStock])
  const latestId = snapshot?.overview?.alert_summary?.latest?.id
  useEffect(() => { if (latestId !== undefined) void load() }, [latestId, load])
  useEffect(() => {
    const t = window.setInterval(() => { void load() }, 15000)
    return () => {
      window.clearInterval(t)
      loadAbortRef.current?.abort()
    }
  }, [load])
  useEffect(() => {
    if (!selectedSymbol) return
    const raf = window.requestAnimationFrame(() => scrollToDetail())
    return () => window.cancelAnimationFrame(raf)
  }, [selectedSymbol, scrollToDetail])

  function chooseKind(next: string) {
    setKind(next)
    if (next !== 'intraday' && next !== 'positional') setView('timeline')
    else setView('stocks')
  }

  async function markRead(id: number) {
    try {
      await api(`/api/v1/alerts/${id}/read`, { method: 'POST', headers })
      setItems((prev) => prev.map((it) => (Number(it.id) === id ? { ...it, read: true } : it)))
      if (isPrimary && view === 'stocks') void load()
    } catch (err) { setError(err instanceof Error ? err.message : 'mark read failed') }
  }

  async function markAllRead() {
    setBusy(true)
    try {
      await api('/api/v1/alerts/read-all', { method: 'POST', headers, body: JSON.stringify({ kind: kind || null }) })
      setInfo(`Marked ${kind || 'all'} alerts as read`)
      void load()
    } catch (err) { setError(err instanceof Error ? err.message : 'read-all failed') } finally { setBusy(false) }
  }

  async function openStock(sym: string) {
    const req = ++openReqRef.current
    setSelectedSymbol(sym)
    setStockDetail(null)
    setStockLoading(true)
    try {
      const d = await api<Json>(`/api/v1/alerts/stock/${encodeURIComponent(sym)}?date=${encodeURIComponent(date)}${kind ? `&kind=${encodeURIComponent(kind)}` : ''}`)
      if (req !== openReqRef.current) return
      setStockDetail(d)
      const latestAlert = [...((d.alerts as Json[] | undefined) ?? [])]
        .sort((x: Json, y: Json) => String(y.ts || '').localeCompare(String(x.ts || '')))[0]
      if (latestAlert) {
        const latestId = Number(latestAlert.id)
        setExpandedIds((prev) => (prev[latestId] === undefined ? { ...prev, [latestId]: true } : prev))
      }
    } catch (err) {
      if (req !== openReqRef.current) return
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setSelectedSymbol('')
      setError(err instanceof Error ? err.message : 'stock load failed')
    } finally {
      if (req === openReqRef.current) setStockLoading(false)
    }
  }

  const filteredGroups = useMemo(() => {
    const sym = symbol.trim().toUpperCase()
    const needle = q.trim().toLowerCase()
    const filtered = groups.filter((g: Json) => {
      if (sym && !String(g.symbol).toUpperCase().includes(sym)) return false
      if (needle && !(`${String(g.symbol)} ${String(g.latest_title || '')}`.toLowerCase().includes(needle))) return false
      return true
    })
    return [...filtered].sort(sortMode === 'important'
      ? compareAlertGroupsByImportance
      : (a: Json, b: Json) => String(b.last_ts || '').localeCompare(String(a.last_ts || '')))
  }, [groups, symbol, q, sortMode])

  const orderedItems = useMemo(() => (
    sortMode === 'important'
      ? [...items].sort(compareAlertsByImportance)
      : [...items].sort((a: Json, b: Json) => (Number(b.id) || 0) - (Number(a.id) || 0))
  ), [items, sortMode])

  const maxActivity = useMemo(() => {
    let m = 0
    for (const s of ((activity?.series as Json[] | undefined) ?? [])) {
      for (const c of ((s.counts as number[] | undefined) ?? [])) m = Math.max(m, Number(c) || 0)
    }
    return Math.max(1, m)
  }, [activity])


  return (
    <div className="space-y-4">
      <ErrorBanner error={error} />
      {info && <div className="rounded border border-emerald-700 bg-emerald-950/40 px-2 py-1 text-xs text-emerald-200">{info}</div>}

      {sessionEvents.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded border border-slate-800/80 bg-slate-900/40 px-3 py-1.5 text-xs">
          <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Session timeline</span>
          {sessionEvents.map((ev: Json) => (
            <span key={Number(ev.id)} className="flex items-center gap-1.5 text-slate-300">
              <span className="font-mono text-slate-500">{fmtTimeIst(ev.ts)}</span>
              <span>{String(ev.title || '')}</span>
            </span>
          ))}
        </div>
      )}

      <Card title="Alerts" right={
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <button disabled={busy} onClick={() => void markAllRead()} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800 disabled:opacity-40">Mark all read</button>
          <button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800">Refresh</button>
        </div>
      }>
        <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2">
          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Mode</span>
            <div className="flex overflow-hidden rounded border border-slate-700">
              {PRIMARY_KINDS.map((k) => (
                <button key={k.id} onClick={() => chooseKind(k.id)}
                  className={`px-3 py-1 text-sm ${kind === k.id ? 'bg-sky-600 text-white' : 'text-slate-300 hover:bg-slate-800'}`}>
                  {k.label}
                </button>
              ))}
            </div>
          </div>
          {isPrimary && (
            <div className="flex items-center gap-1.5">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">View</span>
              <div className="flex overflow-hidden rounded border border-slate-700">
                {(kind === 'intraday' ? (['stocks', 'timeline', 'activity'] as const) : (['stocks', 'timeline'] as const)).map((v) => (
                  <button key={v} onClick={() => setView(v)}
                    className={`px-2 py-1 text-xs ${view === v ? 'bg-slate-700 text-white' : 'text-slate-300 hover:bg-slate-800'}`}>
                    {v === 'stocks' ? 'By stock' : v === 'timeline' ? 'Timeline' : 'Activity'}
                  </button>
                ))}
              </div>
            </div>
          )}
          <span className="hidden h-4 w-px bg-slate-800 sm:inline-block" />
          <div className="flex items-center gap-1.5">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Kind</span>
            <div className="flex overflow-hidden rounded border border-slate-700">
              {OTHER_KINDS.map((k) => (
                <button key={k.id || 'all'} onClick={() => chooseKind(k.id)}
                  className={`border-r border-slate-700 px-2 py-1 text-xs last:border-r-0 ${kind === k.id ? 'bg-slate-600 text-white' : 'text-slate-300 hover:bg-slate-800'}`}>
                  {k.label}
                </button>
              ))}
            </div>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)}
            className="rounded border border-slate-700 bg-slate-950 px-2 py-1" />
          <button onClick={() => setDate(todayIst())} className="rounded border border-slate-700 px-2 py-1 text-slate-300 hover:bg-slate-800">Today</button>
          <label className="flex items-center gap-1 text-slate-300"><input type="checkbox" checked={unreadOnly} onChange={(e) => setUnreadOnly(e.target.checked)} /> Unread</label>
          {view === 'timeline' && (
            <label className="flex items-center gap-1 text-slate-300"><input type="checkbox" checked={escalatedOnly} onChange={(e) => setEscalatedOnly(e.target.checked)} /> Escalated</label>
          )}
          <label className="flex items-center gap-1 text-slate-300" title="Priority, then action-required, then signal score, then newest">
            Sort
            <select value={sortMode} onChange={(e) => setSortMode(e.target.value as 'important' | 'newest')}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200">
              <option value="important">Most important</option>
              <option value="newest">Newest first</option>
            </select>
          </label>
          <input value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} placeholder="Symbol"
            className="w-24 rounded border border-slate-700 bg-slate-950 px-2 py-1" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search text"
            className="w-40 rounded border border-slate-700 bg-slate-950 px-2 py-1" />
        </div>
      </Card>

      {isPrimary && view === 'stocks' && (
        <div className="space-y-4">
          {selectedSymbol && (
            <div ref={detailRef} className="scroll-mt-24">
              <section role="region" aria-label={`${selectedSymbol} alert details`}
                className="rounded-lg border border-slate-800 bg-slate-900/60 p-4">
                <StockDetailPanel key={selectedSymbol} detail={stockDetail} symbol={selectedSymbol} kind={kind}
                  loading={stockLoading} onClose={closeStock} onMarkRead={markRead} onNavigate={onNavigate}
                  expandedIds={expandedIds}
                  onToggle={(id) => setExpandedIds((prev) => ({ ...prev, [id]: !prev[id] }))} />
              </section>
            </div>
          )}

          <Card title={`Stocks alerted · ${kind} · ${date} (${filteredGroups.length})`}>
            {filteredGroups.length === 0 ? <div className="text-sm text-slate-500">No {kind} alerts for this date.</div> : (
              <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
                {filteredGroups.map((g: Json) => {
                  const series = (g.score_series as Json[] | undefined) ?? []
                  const sparkRaw = Array.isArray(g.spark) ? (g.spark as unknown[]) : null
                  const scores = sparkRaw
                    ? sparkRaw.map((v) => Number(v)).filter((v) => Number.isFinite(v))
                    : series.map((p: Json) => Number(p.score)).filter((v: number) => Number.isFinite(v))
                  const delta = g.score_delta
                  const active = selectedSymbol === String(g.symbol)
                  return (
                    <button key={String(g.symbol)}
                      onClick={() => { if (active) scrollToDetail(); else void openStock(String(g.symbol)) }}
                      aria-pressed={active}
                      className={`rounded border p-3 text-left transition-colors ${active
                        ? 'border-sky-500/60 bg-slate-900 ring-1 ring-sky-500/30'
                        : 'border-slate-800 bg-slate-950/50 hover:border-slate-600'}`}>
                      <div className="flex items-center justify-between gap-2">
                        <span className="flex items-center gap-2 text-base font-semibold text-slate-100">
                          {String(g.symbol)}
                          {Number(g.unread) > 0 && <span className="h-2 w-2 rounded-full bg-sky-400" />}
                          {active && <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] font-normal text-sky-300">Viewing above</span>}
                        </span>
                        <span className="flex items-center gap-1 text-xs">
                          <Pill className="bg-slate-700/30 text-slate-300 ring-slate-600/40">{String(g.count)} alerts</Pill>
                          <Pill className={alertPriorityClass(String(g.highest_priority || 'LOW'))}>{String(g.highest_priority || '—')}</Pill>
                        </span>
                      </div>
                      <div className="mt-1 flex items-center justify-between text-xs text-slate-400">
                        <span>latest score <b className="text-slate-100">{fmtNum(g.latest_score, 1)}</b>
                          {delta !== null && delta !== undefined && (
                            <span className={Number(delta) >= 0 ? ' ml-1 text-emerald-400' : ' ml-1 text-rose-400'}>
                              {Number(delta) >= 0 ? '▲' : '▼'} {fmtNum(Math.abs(Number(delta)), 1)}
                            </span>
                          )}
                        </span>
                        <span className="font-mono">{fmtTimeIst(g.last_ts).slice(0, 5)}</span>
                      </div>
                      <div className="mt-1"><Sparkline points={scores} /></div>
                      <div className="mt-1 flex flex-wrap gap-1">
                        {((g.setups as string[] | undefined) ?? []).map((sv) => (
                          <span key={sv} className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-[10px] text-emerald-300">{sv}</span>
                        ))}
                      </div>
                      <div className="mt-1 truncate text-xs text-slate-400">{String(g.latest_title || '')}</div>
                    </button>
                  )
                })}
              </div>
            )}
          </Card>
        </div>
      )}

      {isPrimary && view === 'activity' && (
        <Card title={`Alert activity · ${kind} · ${date} (15-minute buckets)`}>
          {!activity || ((activity.series as Json[] | undefined) ?? []).length === 0 ? (
            <div className="text-sm text-slate-500">No activity for this date.</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="text-[10px]">
                <thead>
                  <tr>
                    <th className="sticky left-0 bg-slate-900 px-2 py-1 text-left text-slate-400">Symbol</th>
                    {((activity.buckets as string[] | undefined) ?? []).map((b) => (
                      <th key={b} className="px-0.5 font-mono font-normal text-slate-500">{b.slice(0, 2)}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {((activity.series as Json[] | undefined) ?? []).map((s: Json) => (
                    <tr key={String(s.symbol)}>
                      <td className="sticky left-0 bg-slate-900 px-2 py-0.5 text-slate-200">{String(s.symbol)}</td>
                      {((s.counts as number[] | undefined) ?? []).map((c: number, i: number) => {
                        const intensity = Math.min(1, Number(c) / maxActivity)
                        return (
                          <td key={i} title={`${String(s.symbol)} ${String((activity.buckets as string[])[i])}: ${c}`}
                            className="h-4 w-3 text-center font-mono text-slate-900"
                            style={{ background: c > 0 ? `rgba(56,189,248,${0.15 + 0.75 * intensity})` : '#0f172a' }}>
                            {c > 0 ? c : ''}
                          </td>
                        )
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      {(view === 'timeline' || !isPrimary) && (
        <Card title={`Timeline${kind ? ` · ${kind}` : ''} · ${date} (${orderedItems.length}) · ${sortMode === 'important' ? 'most important first' : 'newest first'}`}>
          {orderedItems.length === 0 ? <div className="text-sm text-slate-500">No alerts for this filter.</div> : (
            <div className="space-y-2">
              {(() => {
                const map = new Map<string, Json[]>()
                for (const a of orderedItems) {
                  const day = istDay(a.ts) || 'unknown'
                  if (!map.has(day)) map.set(day, [])
                  map.get(day)!.push(a)
                }
                return Array.from(map.entries()).map(([day, rows]) => (
                  <div key={day}>
                    <div className="mb-1 text-xs font-semibold text-slate-300">{day === 'unknown' ? 'Unknown date' : fmtDateIst(day)} · {rows.length}</div>
                    <div className="space-y-2">
                      {rows.map((a: Json) => (
                        <AlertItemCard key={Number(a.id)} a={a} onMarkRead={markRead} onNavigate={onNavigate}
                          expanded={Boolean(expandedIds[Number(a.id)])}
                          onToggle={() => setExpandedIds((prev) => ({ ...prev, [Number(a.id)]: !prev[Number(a.id)] }))} />
                      ))}
                    </div>
                  </div>
                ))
              })()}
            </div>
          )}
        </Card>
      )}
    </div>
  )
}

const SIGNAL_FACTOR_LABELS: Record<string, string> = {
  OI_BUILDUP: 'OI Buildup',
  OI_WALL: 'OI Wall',
  GEX_WALL: 'GEX Wall',
  GEX_WALL_BREACH: 'GEX Wall Breach',
  GEX_REGIME: 'GEX Regime',
  GEX_IMBALANCE: 'GEX Imbalance',
  OI_INTRADAY_TREND: 'OI Intraday Trend',
  PCR_REVERSAL: 'PCR Reversal',
  PCR_BIAS: 'PCR Bias',
  PCR_EXTREME: 'PCR Extreme',
  EXPECTED_MOVE: 'Expected Move',
  IV_CONTEXT: 'IV Context',
  IV_RANK: 'IV Rank',
  IV_RANK_EXTREME: 'IV Rank Extreme',
  IV_PREMIUM: 'IV Premium',
  OI_SUPPORT_RESISTANCE: 'OI S/R',
  POP_LADDER: 'POP Ladder',
  TERM_STRUCTURE: 'Term Structure',
  VIX_REGIME: 'VIX Regime',
  MAX_PAIN: 'Max Pain',
  MAX_PAIN_ALIGNMENT: 'Max Pain Alignment',
  RANGE_BOUND_SETUP: 'Range Bound Setup',
  SKEW_FADE_SETUP: 'Skew Fade',
  GAMMA_TRAP: 'Gamma Trap',
}

type SignalBucketKey = 'BULLISH' | 'BEARISH' | 'NEUTRAL'
interface SignalFactor { name: string; label: string; weight: number }

function prettySignalFactor(name: string): string {
  if (SIGNAL_FACTOR_LABELS[name]) return SIGNAL_FACTOR_LABELS[name]
  return name.toLowerCase().split('_').map((part) => part ? part[0].toUpperCase() + part.slice(1) : part).join(' ')
}

function signalFactorGroups(it: Json): Record<SignalBucketKey, SignalFactor[]> {
  const breakdown = (it.breakdown && typeof it.breakdown === 'object') ? it.breakdown as Record<string, number> : {}
  const categories = (it.categories && typeof it.categories === 'object') ? it.categories as Record<string, string[]> : {}
  const groups: Record<SignalBucketKey, SignalFactor[]> = { BULLISH: [], BEARISH: [], NEUTRAL: [] }
  for (const bucket of ['BULLISH', 'BEARISH', 'NEUTRAL'] as SignalBucketKey[]) {
    const weights = new Map<string, number>()
    for (const [key, value] of Object.entries(breakdown)) {
      const idx = key.indexOf(':')
      if (idx <= 0) continue
      if (key.slice(0, idx).toUpperCase() !== bucket) continue
      const name = key.slice(idx + 1)
      weights.set(name, (weights.get(name) || 0) + (Number(value) || 0))
    }
    const names = new Set<string>([...(categories[bucket] || []), ...weights.keys()])
    groups[bucket] = Array.from(names)
      .map((name) => ({ name, label: prettySignalFactor(name), weight: weights.get(name) || 0 }))
      .sort((a, b) => b.weight - a.weight || a.label.localeCompare(b.label))
  }
  return groups
}

function setupFromSignalObject(setupKey: string, value: any): AlertSetup | null {
  const raw = Array.isArray(value) ? value[0] : value
  if (!raw || typeof raw !== 'object') return null
  const triggers = (raw.triggers && typeof raw.triggers === 'object') ? raw.triggers as Record<string, string> : {}
  if (setupKey === 'RANGE_BOUND_SETUP') {
    const detail = Array.isArray(raw.conditions_detail) ? raw.conditions_detail.map(String) : []
    const spec: [string, string, string][] = [
      ['OVERPRICED_VOL', 'IV overpriced', 'R1 IV'],
      ['CEILING_AND_FLOOR', 'OI walls', 'R2 OI Walls'],
      ['NEUTRAL_MOMENTUM', 'Neutral momentum', 'R3 Momentum'],
      ['NO_INSTIT_PUSH', 'No institutional push', 'R4 Futures'],
      ['MAX_PAIN_MAGNET', 'Max pain magnet', 'R5 MaxPain'],
      ['GEX_POSITIVE_REGIME', 'GEX positive regime', 'R6 GEX'],
    ]
    const conditions = spec.map(([key, label, trigger]) => {
      const passed = detail.length > 0 ? detail.includes(key) : Boolean(triggers[trigger])
      return { label, passed, metric: triggers[trigger] || (passed ? undefined : 'not confirmed') }
    })
    const floor = Number(raw.put_wall_strike)
    const ceiling = Number(raw.call_wall_strike)
    const hasFloor = Number.isFinite(floor) && floor > 0
    const hasCeiling = Number.isFinite(ceiling) && ceiling > 0
    const dev = Number(raw.max_pain_dev_pct)
    const box: AlertBox | undefined = (hasFloor || hasCeiling) ? {
      floor: hasFloor ? floor : undefined,
      ceiling: hasCeiling ? ceiling : undefined,
      widthPct: hasFloor && hasCeiling ? ((ceiling - floor) / floor) * 100 : undefined,
      maxPainDevPct: Number.isFinite(dev) ? dev : undefined,
    } : undefined
    return {
      type: setupKey,
      title: `RANGE PREMIUM — ${String(raw.setup_type || '').toUpperCase() === 'STRANGLE' ? 'Strangle' : 'Iron Condor'}`,
      conditionsMet: Number(raw.conditions_met ?? conditions.filter((c) => c.passed).length),
      conditionsTotal: 6,
      conditions,
      box,
      mode: raw.mode ? String(raw.mode) : null,
    }
  }
  if (setupKey === 'GAMMA_TRAP') {
    const detail = Array.isArray(raw.conditions_detail) ? raw.conditions_detail.map(String) : []
    const spec: [string, string, string][] = [
      ['G1 Wall Breach', 'Wall Breach', 'G1 Wall Breach'],
      ['G2 Volume', 'Volume', 'G2 Volume'],
      ['G3 Futures', 'Futures', 'G3 Futures'],
      ['G4 IV Spike', 'IV Spike', 'G4 IV Spike'],
    ]
    const conditions = spec.map(([detailKey, label, trigger]) => {
      const passed = detail.length > 0 ? detail.some((d: string) => d.includes(detailKey)) : Boolean(triggers[trigger])
      return { label, passed, metric: triggers[trigger] || (passed ? undefined : 'not detected') }
    })
    return {
      type: setupKey,
      title: 'GAMMA TRAP — CLOSE SHORTS NOW',
      conditionsMet: Number(raw.conditions_met ?? conditions.filter((c) => c.passed).length),
      conditionsTotal: 4,
      conditions,
      direction: raw.direction ? String(raw.direction).toUpperCase() : null,
      mode: raw.mode ? String(raw.mode) : null,
    }
  }
  if (setupKey === 'SKEW_FADE_SETUP') {
    const spec: [string, string][] = [
      ['S1 Exhaustion', 'Exhaustion'],
      ['S2 SR Wall', 'SR wall'],
      ['S3 PCR Trap', 'PCR trap'],
    ]
    const conditions = spec.map(([trigger, label]) => {
      const metric = triggers[trigger]
      return { label, passed: Boolean(metric), metric: metric || undefined }
    })
    const fadeDirection = raw.fade_direction ? String(raw.fade_direction).toUpperCase() : null
    return {
      type: setupKey,
      title: `SKEW FADE — ${fadeDirection || ''} CREDIT SPREAD`.trim(),
      conditionsMet: Number(raw.conditions_met ?? conditions.filter((c) => c.passed).length),
      conditionsTotal: 3,
      conditions,
      direction: fadeDirection,
      tradeLine: fadeDirection && raw.panic_direction
        ? `Sell ${String(raw.panic_direction).toLowerCase()} side → ${fadeDirection} credit spread`
        : null,
      mode: raw.mode ? String(raw.mode) : null,
    }
  }
  return null
}

function signalSetupCard(it: Json): AlertSetup | null {
  const setups = (it.setups && typeof it.setups === 'object') ? it.setups as Json : {}
  const keys = Object.keys(setups)
  if (keys.length === 0) return null
  const setupKey = keys.find((k) => ['RANGE_BOUND_SETUP', 'GAMMA_TRAP', 'SKEW_FADE_SETUP'].includes(k)) || keys[0]
  return setupFromSignalObject(setupKey, setups[setupKey])
}

function SignalBucket({ bucket, factors }: { bucket: SignalBucketKey; factors: SignalFactor[] }) {
  const box = bucket === 'BULLISH'
    ? 'border-emerald-500/20 bg-emerald-500/5'
    : bucket === 'BEARISH'
      ? 'border-rose-500/20 bg-rose-500/5'
      : 'border-slate-700/60 bg-slate-950/40'
  const text = bucket === 'BULLISH' ? 'text-emerald-300' : bucket === 'BEARISH' ? 'text-rose-300' : 'text-slate-400'
  return (
    <div className={`rounded border p-2 ${box}`}>
      <div className="mb-1 flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider">
        <span className={text}>{bucket}</span>
        <span className="text-slate-500">{factors.length}</span>
      </div>
      {factors.length === 0 ? <div className="text-[11px] text-slate-500">No factors</div> : (
        <div className="space-y-0.5">
          {factors.map((f) => (
            <div key={f.name} className="flex items-center justify-between gap-2 border-t border-slate-800/60 pt-0.5 first:border-t-0 first:pt-0">
              <span className="truncate text-[11px] text-slate-200" title={f.name}>{f.label}</span>
              {f.weight > 0 && <span className="shrink-0 font-mono text-[10px] text-slate-400">{fmtNum(f.weight, 0)}</span>}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function SignalCard({ it }: { it: Json }) {
  const setupCard = useMemo(() => signalSetupCard(it), [it])
  const groups = useMemo(() => signalFactorGroups(it), [it])
  const priority = String(it.priority || 'INFO')
  const isRangeSetup = setupCard?.type === 'RANGE_BOUND_SETUP'
  const bullWeight = groups.BULLISH.reduce((sum, f) => sum + f.weight, 0)
  const bearWeight = groups.BEARISH.reduce((sum, f) => sum + f.weight, 0)
  const derivedDirection = bullWeight > bearWeight ? 'BULLISH' : bearWeight > bullWeight ? 'BEARISH' : 'NEUTRAL'
  const direction = isRangeSetup ? null : (setupCard?.direction || (it.dominant_sentiment ? String(it.dominant_sentiment).toUpperCase() : derivedDirection))
  const convictionRaw = it.confidence_pct != null ? Number(it.confidence_pct) : null
  const conviction = convictionRaw !== null && Number.isFinite(convictionRaw)
    ? convictionRaw
    : (bullWeight + bearWeight > 0 && direction !== 'NEUTRAL' ? ((direction === 'BULLISH' ? bullWeight : bearWeight) / (bullWeight + bearWeight)) * 100 : null)
  const directionTone = direction === 'BULLISH'
    ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
    : direction === 'BEARISH'
      ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
      : 'bg-slate-600/20 text-slate-300 ring-slate-600/40'
  const shadow = it.shadow && typeof it.shadow === 'object' ? it.shadow as Json : null
  const activeScore = it.total_score != null ? Number(it.total_score) : null
  const shadowScore = shadow?.total_score != null ? Number(shadow.total_score) : null
  const shadowDelta = activeScore !== null && shadowScore !== null ? shadowScore - activeScore : null
  const breakdownCount = it.breakdown && typeof it.breakdown === 'object' ? Object.keys(it.breakdown as Json).length : 0
  return (
    <Card title={`${String(it.symbol)} · ${String(it.mode)}`} right={
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Pill className={alertPriorityClass(priority)}>{priority}</Pill>
        {it.weights_version !== null && it.weights_version !== undefined && (
          <Pill className="bg-slate-600/20 text-slate-300 ring-slate-600/40">weights v{String(it.weights_version)}</Pill>
        )}
        <span className="text-slate-500">{it.ts ? fmtIst(String(it.ts)) : '—'}</span>
      </div>
    }>
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex items-baseline gap-1.5">
          <span className="font-mono text-2xl font-semibold text-slate-100">{fmtNum(activeScore, 1)}</span>
          <span className="text-[10px] uppercase tracking-wide text-slate-500">score</span>
        </div>
        {isRangeSetup ? (
          <Pill className="bg-sky-500/15 text-sky-300 ring-sky-500/30">Neutral · Range premium</Pill>
        ) : direction && <Pill className={directionTone}>{direction}</Pill>}
        {!isRangeSetup && conviction !== null && <span className="text-xs text-slate-400">{fmtNum(conviction, 1)}% conviction</span>}
        {!isRangeSetup && it.signal_alignment && <span className="text-[11px] text-slate-500">{String(it.signal_alignment)}</span>}
        {it.trend_found ? <Pill className="bg-emerald-500/15 text-emerald-300 ring-emerald-500/30">trend found</Pill> : null}
        {!isRangeSetup && it.base_score != null && (
          <span className="text-[11px] text-slate-500">
            base {fmtNum(it.base_score, 1)}
            {Number(it.alignment_bonus) > 0 ? ` · +${fmtNum(it.alignment_bonus, 1)} alignment` : ''}
          </span>
        )}
      </div>
      {!isRangeSetup && conviction !== null && (
        <div className="mt-1.5 h-1.5 w-full max-w-md overflow-hidden rounded bg-slate-800">
          <div className={direction === 'BULLISH' ? 'h-1.5 rounded bg-emerald-500' : direction === 'BEARISH' ? 'h-1.5 rounded bg-rose-500' : 'h-1.5 rounded bg-slate-400'}
            style={{ width: `${Math.max(0, Math.min(100, conviction))}%` }} />
        </div>
      )}
      {setupCard && <SetupCardView setup={setupCard} />}
      <div className="mt-3 grid gap-3 lg:grid-cols-3">
        {(['BULLISH', 'BEARISH', 'NEUTRAL'] as SignalBucketKey[]).map((bucket) => (
          <SignalBucket key={bucket} bucket={bucket} factors={groups[bucket]} />
        ))}
      </div>
      {shadow && (
        <div className="mt-3 flex flex-wrap items-center gap-2 rounded border border-violet-500/25 bg-violet-500/5 px-2 py-1.5 text-xs text-violet-200">
          <span className="text-[10px] font-semibold uppercase tracking-wider">Shadow weights v{String(shadow.source_version ?? 0)}</span>
          <span className="font-mono">score {fmtNum(shadowScore, 1)}</span>
          {shadowDelta !== null && (
            <span className={shadowDelta >= 0 ? 'text-emerald-300' : 'text-rose-300'}>
              {shadowDelta >= 0 ? '▲' : '▼'} {fmtNum(Math.abs(shadowDelta), 1)} vs active
            </span>
          )}
          {shadow.priority && <Pill className={alertPriorityClass(String(shadow.priority))}>{String(shadow.priority)}</Pill>}
        </div>
      )}
      {breakdownCount > 0 && (
        <div className="mt-1 text-[11px] text-slate-500">{breakdownCount} scored contributors · factors shown above sorted by weight</div>
      )}
    </Card>
  )
}

function SignalsPage({ onAuthFail }: { onAuthFail: () => void }) {
  const [data, setData] = useState<Json | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async () => {
    try {
      setData(await api<Json>('/api/v1/signals/latest'))
      setError(null)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [onAuthFail])
  useEffect(() => {
    void load()
    const t = window.setInterval(() => { void load() }, 30000)
    return () => window.clearInterval(t)
  }, [load])
  const items = (data?.items as Json[] | undefined) ?? []
  const orderedItems = useMemo(() => {
    const rank: Record<string, number> = { CRITICAL: 0, HIGH: 1, MEDIUM: 2, LOW: 3, INFO: 4 }
    return [...items].sort((a: Json, b: Json) => {
      const pa = rank[String(a.priority || '').toUpperCase()] ?? 9
      const pb = rank[String(b.priority || '').toUpperCase()] ?? 9
      if (pa !== pb) return pa - pb
      return Number(b.total_score ?? 0) - Number(a.total_score ?? 0)
    })
  }, [items])
  return (
    <div className="space-y-4">
      <ErrorBanner error={error} />
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
        <span className="flex flex-wrap items-center gap-2">
          <Pill className="bg-amber-500/15 text-amber-300 ring-amber-500/30">LEGACY CONTROL</Pill>
          Current scoring state per index/mode — production heuristics, not a validated strategy; alerts for triggered events live in Alerts.
        </span>
        <button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800">Refresh</button>
      </div>
      {orderedItems.length === 0 ? (
        <div className="text-sm text-slate-500">No scored index results in the analysis stream yet (live results appear during the session).</div>
      ) : orderedItems.map((it: Json, idx: number) => (
        <SignalCard key={`${String(it.symbol)}-${String(it.mode)}-${idx}`} it={it} />
      ))}
    </div>
  )
}

function RiskPage({ snapshot }: { snapshot: Json | null }) {
  const o = snapshot?.overview
  if (!o) return <div className="text-sm text-slate-400">Loading risk…</div>
  const account = o.account ?? {}
  const positions: Json[] = o.positions ?? []
  const limits = (o.risk_limits as Json | undefined) ?? {}
  const capital = Number(account.capital || 0)
  const riskUnitPct = Number(limits.risk_unit_pct ?? 0.01)
  const maxOpenR = Number(limits.max_open_r ?? 5)
  const maxPositions = Number(limits.max_positions ?? 6)
  const maxPerIndex = Number(limits.max_per_index ?? 2)
  const dailyStopNewR = Number(limits.daily_stop_new_entries_r ?? -2)
  const dailyFlattenR = Number(limits.daily_flatten_r ?? -3)
  const rUnit = capital * riskUnitPct
  const openR = Number(account.open_r_used || 0)
  const dailyPnl = Number(account.daily_realized_pnl ?? 0)
  const dailyLimit = dailyFlattenR * rUnit
  const dailyHalt = dailyStopNewR * rUnit
  const rPct = maxOpenR > 0 ? Math.min(100, Math.max(0, (openR / maxOpenR) * 100)) : 0
  const dayPct = dailyLimit < 0 ? Math.min(100, Math.max(0, (dailyPnl / dailyLimit) * 100)) : 0
  const haltPct = dailyLimit < 0 && dailyHalt < 0 ? Math.min(100, Math.max(0, (dailyHalt / dailyLimit) * 100)) : null
  const perIndex: Record<string, number> = {}
  for (const p of positions) {
    const sym = String(p.symbol || '?')
    perIndex[sym] = (perIndex[sym] ?? 0) + 1
  }
  const perIndexChips = Object.entries(perIndex).map(([sym, n]) => `${sym} ${n}/${maxPerIndex}`).join(' · ')
  return (
    <div className="space-y-4">
      <Card title="Exposure vs risk budget (configured limits)">
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          <KV label="Risk unit (1R)" value={fmtInr(rUnit)} />
          <KV label="Open R at risk" value={`${fmtNum(openR, 2)} / ${fmtNum(maxOpenR, 2)} R`} />
          <KV label="Open positions" value={<span>{positions.length} / {maxPositions}{perIndexChips ? <span className="ml-1 text-[11px] text-slate-400">({perIndexChips})</span> : null}</span>} />
          <KV label="Day P&L" value={<span className={dailyPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(dailyPnl, 2)}</span>} />
        </div>
        <div className="mt-3 space-y-2">
          <div>
            <div className="mb-1 flex justify-between text-[11px] text-slate-400"><span>Open max loss (budget {fmtNum(maxOpenR, 2)}R)</span><span>{fmtNum(openR, 2)}R</span></div>
            <div className="h-2 w-full rounded bg-slate-800"><div className="h-2 rounded bg-sky-500" style={{ width: `${rPct}%` }} /></div>
          </div>
          <div>
            <div className="mb-1 flex justify-between text-[11px] text-slate-400"><span>Daily P&amp;L vs stop (halt new {fmtInr(dailyHalt)} / flatten {fmtInr(dailyLimit)})</span><span>{fmtInr(dailyPnl, 2)}</span></div>
            <div className="relative h-2 w-full rounded bg-slate-800">
              <div className="h-2 rounded bg-amber-500" style={{ width: `${dayPct}%` }} />
              {haltPct !== null && (
                <div className="absolute -top-1 h-4 w-0.5 bg-rose-400" style={{ left: `${haltPct}%` }} title={`${fmtNum(dailyStopNewR, 2)}R entry halt (${fmtInr(dailyHalt)})`} />
              )}
            </div>
            {haltPct !== null && (
              <div className="relative h-3 text-[10px] text-rose-300/80">
                <span className="absolute -translate-x-1/2 whitespace-nowrap" style={{ left: `${haltPct}%` }}>▲ {fmtNum(dailyStopNewR, 2)}R halt new entries ({fmtInr(dailyHalt)})</span>
              </div>
            )}
          </div>
        </div>
        <div className="mt-2 text-[11px] text-slate-500">Configured limits: 1R = {fmtNum(riskUnitPct * 100, 2)}% capital; max open loss {fmtNum(maxOpenR, 2)}R; daily stop new entries {fmtNum(dailyStopNewR, 2)}R / flatten {fmtNum(dailyFlattenR, 2)}R; ≤{maxPositions} positions and ≤{maxPerIndex} per index. Values above are current exposure.</div>
      </Card>
      <Card title={`Open position risk (${positions.length})`}>
        {positions.length === 0 ? <div className="text-sm text-slate-500">No open positions.</div> : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs uppercase text-slate-500">
                <tr><th className="py-1">Symbol</th><th>Strategy</th><th>Expiry</th><th className="text-right">R multiple</th><th className="text-right">Max loss/lot</th><th className="text-right">Risk unit</th><th>Flag</th><th>Mark</th><th>Chain</th><th>Trigger</th></tr>
              </thead>
              <tbody>
                {positions.map((p: Json, i: number) => (
                  <tr key={p.position_id ?? i} className="border-t border-slate-800/60">
                    <td className="py-1 font-medium">{p.symbol}</td><td>{p.strategy}</td><td>{p.expiry}</td>
                    <td className="text-right font-mono">{fmtNum(p.r_multiple, 2)}</td><td className="text-right font-mono">{fmtInr(p.max_loss_per_lot)}</td><td className="text-right font-mono">{fmtInr(p.risk_unit)}</td>
                    <td>{p.risk_flag || '—'}</td><td>{p.mark_policy || '—'}</td>
                    <td>{p.chain_matches ? 'ok' : 'mismatch'}</td>
                    <td>{p.trigger_reason ? `${p.trigger_reason} (${p.trigger_streak ?? 0})` : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}

function OpsHealthCard({ onAuthFail }: { onAuthFail: () => void }) {
  const [health, setHealth] = useState<Json | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const load = useCallback(async () => {
    try { setHealth(await fetchOpsHealth()); setErr(null) } catch (e) {
      if (e instanceof ApiError && e.status === 401) onAuthFail()
      setErr(e instanceof Error ? e.message : 'ops health load failed')
    }
  }, [onAuthFail])
  useEffect(() => {
    void load()
    const t = window.setInterval(() => { void load() }, 30000)
    return () => window.clearInterval(t)
  }, [load])
  if (!health) return (
    <Card title="Capture, backups & host" right={<button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800">Retry</button>}>
      {err ? <ErrorBanner error={err} /> : <div className="text-sm text-slate-500">Loading ops health…</div>}
    </Card>
  )
  const cap = health.capture_today ?? {}
  const bk = health.backups ?? {}
  const host = health.host ?? {}
  const capTone = cap.status === 'CLEAN' ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
    : cap.status === 'DEGRADED' ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
      : 'bg-slate-500/15 text-slate-300 ring-slate-500/30'
  return (
    <Card title="Capture, backups & host" right={<button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800">Refresh</button>}>
      <ErrorBanner error={err} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <div>
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Capture today</div>
          <Pill className={capTone}>{String(cap.status ?? 'UNKNOWN')}</Pill>
          <div className="mt-1 text-xs text-slate-400">completeness {fmtNum(cap.completeness_pct, 1)}% · gap {fmtNum(cap.max_gap_sec, 0)}s</div>
        </div>
        <div>
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Backups</div>
          <Pill className={bk.last_push_ok ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30' : 'bg-rose-500/15 text-rose-300 ring-rose-500/30'}>
            {bk.target_configured ? (bk.last_push_ok ? 'PUSH OK' : 'PUSH FAIL') : 'TARGET UNSET'}
          </Pill>
          <div className="mt-1 text-xs text-slate-400">push {fmtIst(bk.last_push_ts)} · drill {bk.last_restore_drill_ok ? 'OK' : '—'} {fmtIst(bk.last_restore_drill_ts)}</div>
        </div>
        <div>
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Host CPU / Mem / Disk</div>
          <div className="font-mono text-sm text-slate-200">{fmtNum(host.cpu_pct, 1)}% / {fmtNum(host.mem_pct, 1)}% / {fmtNum(host.disk_pct, 1)}%</div>
        </div>
        <div>
          <div className="text-[10px] uppercase tracking-wide text-slate-500">Power</div>
          <div className="font-mono text-sm text-slate-200">
            AC {host.ac_online === null || host.ac_online === undefined ? '—' : host.ac_online ? 'ONLINE' : 'OFFLINE'} · battery {fmtNum(host.battery_pct, 0)}%
          </div>
        </div>
      </div>
    </Card>
  )
}

function OpsPage({ snapshot, onAuthFail }: { snapshot: Json | null; onAuthFail: () => void }) {
  const [ops, setOps] = useState<Json | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async () => {
    try { setOps(await api<Json>('/api/v1/ops/state')); setError(null) } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [onAuthFail])
  useEffect(() => {
    void load()
    const t = window.setInterval(() => { void load() }, 30000)
    return () => window.clearInterval(t)
  }, [load])
  const timers = ((ops?.timers as Json | undefined)?.items as Json[] | undefined) ?? []
  const timersError = (ops?.timers as Json | undefined)?.error as string | null | undefined
  const services = (snapshot?.overview?.services as Json[] | undefined) ?? []
  const archive = ops?.archive as Json | undefined
  const shadow = ops?.shadow as Json | undefined
  return (
    <div className="space-y-4">
      <OpsHealthCard onAuthFail={onAuthFail} />
      <ErrorBanner error={error} />
      <Card title="Research timers" right={<button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800">Refresh</button>}>
        {timersError && <div className="mb-2 text-xs text-amber-300">timer read error: {String(timersError)}</div>}
        {timers.length === 0 ? <div className="text-sm text-slate-500">No timer data.</div> : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500"><tr><th className="py-1">Timer</th><th>Activates</th><th>Next</th><th>Last</th></tr></thead>
            <tbody>
              {timers.map((t: Json, i: number) => (
                <tr key={i} className="border-t border-slate-800/60">
                  <td className="py-1 font-mono text-xs">{String(t.unit ?? '—')}</td>
                  <td className="font-mono text-xs text-slate-400">{String(t.activates ?? '—')}</td>
                  <td>{fmtIst(String(t.next ?? ''))}</td><td>{fmtIst(String(t.last ?? ''))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Archive"><div className="text-sm">{String(archive?.count ?? 0)} day(s)</div><div className="text-xs text-slate-500">latest {fmtValue((archive?.latest as Json | undefined)?.day)}</div></Card>
        <Card title="Shadow S-A"><div className="text-sm">{shadow?.present ? `${fmtValue(shadow.rows)} rows` : 'not present'}</div><div className="text-xs text-slate-500">modified {fmtIst(String(shadow?.modified ?? ''))}</div></Card>
      </div>
      <Card title={`Services (${services.filter((s: Json) => s.ok).length}/${services.length} healthy)`}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500"><tr><th className="py-1">Service</th><th>Status</th><th>Heartbeat age</th><th>Version</th><th>Commit</th></tr></thead>
            <tbody>
              {services.map((s: Json, i: number) => (
                <tr key={i} className="border-t border-slate-800/60">
                  <td className="py-1"><a href={`#/logs?unit=${logUnitForService(String(s.name))}`} className="text-sky-300 hover:underline">{String(s.name)}</a></td>
                  <td>{s.ok
                    ? <span className="inline-flex items-center gap-1.5 text-slate-400"><span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />{String(s.status)}</span>
                    : <Pill className="bg-rose-500/15 text-rose-300 ring-rose-500/30">{String(s.status)}</Pill>}</td>
                  <td>{fmtAge(s.age_s as number | null)}</td>
                  <td className="font-mono text-xs text-slate-400">{String(s.version ?? '—')}</td>
                  <td className="font-mono text-xs text-slate-500">{String(s.commit ?? '—')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  )
}

function WeightsPage({ session, snapshot, onAuthFail }: {
  session: Session
  snapshot: Json | null
  onAuthFail: () => void
}) {
  const [state, setState] = useState<Json | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [draft, setDraft] = useState<Json | null>(null)
  const [preview, setPreview] = useState<Json | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const headers = useMemo(() => ({ 'X-CSRF-Token': session.csrf }), [session.csrf])
  const phase = snapshot?.overview?.session?.phase
  const requiredConfirm = phase === 'open' ? 'ACTIVATE NOW' : 'ACTIVATE'

  const load = useCallback(async () => {
    try {
      setState(await api<Json>('/api/v1/config/weights'))
      setError(null)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    }
  }, [onAuthFail])
  useEffect(() => { void load() }, [load])

  async function openDraft(id: string) {
    setError(null); setMessage(null); setPreview(null)
    try {
      const d = await api<Json>(`/api/v1/config/weights/drafts/${encodeURIComponent(id)}`)
      setSelectedId(id); setDraft(JSON.parse(JSON.stringify(d.doc)))
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'draft load failed')
    }
  }

  async function newDraft() {
    setBusy(true); setError(null); setMessage(null); setPreview(null)
    try {
      const d = await api<Json>('/api/v1/config/weights/drafts', { method: 'POST', headers, body: JSON.stringify({ reason: '' }) })
      setSelectedId(d.draft_id); setDraft(JSON.parse(JSON.stringify(d.doc)))
      await load()
      setMessage(`Draft ${d.draft_id} created from v${d.base_version}`)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'draft create failed')
    } finally { setBusy(false) }
  }

  function setWeight(key: string, value: number) {
    setDraft((prev) => prev ? { ...prev, weights: { ...(prev.weights as Json), [key]: value } } : prev)
  }
  function setThreshold(path: string[], value: number) {
    setDraft((prev) => {
      if (!prev) return prev
      const th = JSON.parse(JSON.stringify(prev.thresholds ?? {}))
      let cur: any = th
      for (let i = 0; i < path.length - 1; i++) cur = cur[path[i]] ?? (cur[path[i]] = {})
      cur[path[path.length - 1]] = value
      return { ...prev, thresholds: th }
    })
  }

  async function saveDraft() {
    if (!selectedId || !draft) return
    setBusy(true); setError(null); setMessage(null)
    try {
      await api<Json>(`/api/v1/config/weights/drafts/${encodeURIComponent(selectedId)}`, { method: 'PUT', headers, body: JSON.stringify({ doc: draft }) })
      setMessage('Draft saved')
      await load()
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'save failed')
    } finally { setBusy(false) }
  }

  async function runPreview() {
    if (!selectedId) return
    setBusy(true); setError(null); setMessage(null)
    try {
      // save first so preview scores exactly what is in the editor
      await api(`/api/v1/config/weights/drafts/${encodeURIComponent(selectedId)}`, { method: 'PUT', headers, body: JSON.stringify({ doc: draft }) })
      setPreview(await api<Json>(`/api/v1/config/weights/drafts/${encodeURIComponent(selectedId)}/preview`, { method: 'POST', headers, body: JSON.stringify({ sessions: 3 }) }))
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'preview failed')
    } finally { setBusy(false) }
  }

  async function shadowDraft() {
    if (!selectedId) return
    setBusy(true); setError(null); setMessage(null)
    try {
      await api('/api/v1/config/weights/shadow', { method: 'POST', headers, body: JSON.stringify({ draft_id: selectedId }) })
      setMessage(`Shadow activated from draft ${selectedId}`)
      await load()
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'shadow failed')
    } finally { setBusy(false) }
  }

  async function activateDraft() {
    if (!selectedId) return
    const reason = window.prompt('Reason for activation (audited):')?.trim()
    if (!reason) return
    const confirm = window.prompt(`Type ${requiredConfirm} to activate weights from draft ${selectedId}`)
    if (!confirm || confirm.trim().toUpperCase() !== requiredConfirm) return
    setBusy(true); setError(null); setMessage(null)
    try {
      await api(`/api/v1/config/weights/drafts/${encodeURIComponent(selectedId)}`, { method: 'PUT', headers, body: JSON.stringify({ doc: draft }) })
      const res = await api<Json>(`/api/v1/config/weights/drafts/${encodeURIComponent(selectedId)}/activate`, { method: 'POST', headers, body: JSON.stringify({ reason, confirm }) })
      setMessage(`Activated weights v${(res.active as Json).version} (${Object.keys(res.changed as Json ?? {}).length} change(s))`)
      setSelectedId(null); setDraft(null); setPreview(null)
      await load()
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'activation failed')
    } finally { setBusy(false) }
  }

  async function discardDraft() {
    if (!selectedId) return
    if (!window.confirm(`Discard draft ${selectedId}?`)) return
    setBusy(true); setError(null); setMessage(null)
    try {
      await api(`/api/v1/config/weights/drafts/${encodeURIComponent(selectedId)}`, { method: 'DELETE', headers })
      setSelectedId(null); setDraft(null); setPreview(null); setMessage('Draft discarded')
      await load()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'discard failed')
    } finally { setBusy(false) }
  }

  async function rollback(version: number) {
    const reason = window.prompt(`Reason for rolling back to v${version} (audited):`)?.trim()
    if (!reason) return
    const confirm = window.prompt(`Type ${requiredConfirm} to roll back to v${version}`)
    if (!confirm || confirm.trim().toUpperCase() !== requiredConfirm) return
    setBusy(true); setError(null); setMessage(null)
    try {
      const res = await api<Json>('/api/v1/config/weights/rollback', { method: 'POST', headers, body: JSON.stringify({ version, reason, confirm }) })
      setMessage(`Rolled back — new active version v${(res.active as Json).version}`)
      await load()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'rollback failed')
    } finally { setBusy(false) }
  }

  async function clearShadow() {
    setBusy(true)
    try {
      await api('/api/v1/config/weights/shadow', { method: 'DELETE', headers })
      setMessage('Shadow cleared'); await load()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'shadow clear failed')
    } finally { setBusy(false) }
  }

  const active = state?.active as Json | null | undefined
  const shadow = state?.shadow as Json | null | undefined
  const defaults = (state?.defaults as Json | undefined) ?? {}
  const schema = (state?.schema as Json | undefined) ?? {}
  const groups = (schema.groups as Record<string, string[]> | undefined) ?? {}
  const drafts = (state?.drafts as Json[] | undefined) ?? []
  const versions = (state?.versions as Json[] | undefined) ?? []
  const acks = (state?.acks as Record<string, number> | undefined) ?? {}
  const activeWeights = ((active?.doc as Json | undefined)?.weights as Record<string, number> | undefined) ?? (defaults.weights as Record<string, number> | undefined) ?? {}
  const defaultWeights = (defaults.weights as Record<string, number> | undefined) ?? {}
  const draftWeights = (draft?.weights as Record<string, number> | undefined) ?? {}
  const draftThresholds = (draft?.thresholds as Json | undefined) ?? {}
  const reserved = new Set<string>((schema.reserved_zero as string[] | undefined) ?? [])

  return (
    <div className="space-y-4">
      <ErrorBanner error={error} />
      {message && <div className="rounded border border-emerald-700 bg-emerald-950/40 px-2 py-1 text-xs text-emerald-200">{message}</div>}
      <Card title="Active weights" right={<button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800">Refresh</button>}>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <KV label="Version" value={active ? `v${active.version}` : 'v0 (code defaults)'} />
          <KV label="Updated" value={active?.updated_at ? fmtIst(String(active.updated_at)) : '—'} />
          <KV label="By" value={active?.updated_by} />
          <KV label="Reason" value={active?.reason} />
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
          <span>Service acks:</span>
          {Object.keys(acks).length === 0 ? <span className="text-slate-500">none yet (workers ack within 5 s of loading)</span> :
            Object.entries(acks).map(([svc, ver]) => (
              <Pill key={svc} className={Number(active?.version) === Number(ver) ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30' : 'bg-amber-500/15 text-amber-300 ring-amber-500/30'}>
                {svc} → v{ver}
              </Pill>
            ))}
        </div>
        {shadow && (
          <div className="mt-2 flex flex-wrap items-center gap-2 rounded border border-violet-800/60 bg-violet-950/20 px-2 py-1 text-xs text-violet-200">
            Shadow active: draft {String(shadow.source_draft)} (source v{String(shadow.source_version)}, {fmtIst(String(shadow.created_at))})
            <button disabled={busy} onClick={() => void clearShadow()} className="rounded border border-violet-700 px-2 py-0.5 hover:bg-violet-900/40">Clear shadow</button>
          </div>
        )}
      </Card>

      <Card title="Drafts" right={<button disabled={busy} onClick={() => void newDraft()} className="rounded bg-sky-600 px-2 py-1 text-xs text-white hover:bg-sky-500 disabled:opacity-40">New draft from active</button>}>
        {drafts.length === 0 ? <div className="text-sm text-slate-500">No drafts. Create one to edit weights without touching the active version.</div> : (
          <div className="flex flex-wrap gap-2">
            {drafts.map((d: Json) => (
              <button key={String(d.draft_id)} onClick={() => void openDraft(String(d.draft_id))}
                className={`rounded border px-2 py-1 text-xs ${selectedId === d.draft_id ? 'border-sky-500 bg-sky-500/15 text-sky-200' : 'border-slate-700 text-slate-300 hover:bg-slate-800'}`}>
                {String(d.draft_id)} · base v{String(d.base_version)} · {fmtIst(String(d.updated_at))}
              </button>
            ))}
          </div>
        )}
        {draft && selectedId && (
          <div className="mt-3 flex flex-wrap gap-2">
            <button disabled={busy} onClick={() => void saveDraft()} className="rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800 disabled:opacity-40">Save draft</button>
            <button disabled={busy} onClick={() => void runPreview()} className="rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800 disabled:opacity-40">Preview (last 3 sessions)</button>
            <button disabled={busy} onClick={() => void shadowDraft()} className="rounded border border-violet-700 px-2 py-1 text-xs text-violet-200 hover:bg-violet-950/40 disabled:opacity-40">Activate shadow</button>
            <button disabled={busy} onClick={() => void activateDraft()} className="rounded bg-emerald-600 px-2 py-1 text-xs text-white hover:bg-emerald-500 disabled:opacity-40">Activate (type {requiredConfirm})</button>
            <button disabled={busy} onClick={() => void discardDraft()} className="rounded border border-rose-700 px-2 py-1 text-xs text-rose-200 hover:bg-rose-950/40 disabled:opacity-40">Discard draft</button>
          </div>
        )}
      </Card>

      {draft && (
        <>
          <Card title={`Thresholds — draft ${selectedId}`}>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              {['LOW', 'MEDIUM', 'HIGH', 'CRITICAL'].map((level) => (
                <label key={level} className="text-xs text-slate-400">{level} priority ≥
                  <input type="number" value={Number((draftThresholds.NOTIFICATION_PRIORITY as Json | undefined)?.[level] ?? 0)}
                    onChange={(e) => setThreshold(['NOTIFICATION_PRIORITY', level], Number(e.target.value))}
                    className="mt-1 block w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-sm text-slate-100" />
                </label>
              ))}
              <label className="text-xs text-slate-400">MIN score (intraday)
                <input type="number" value={Number(draftThresholds.MIN_NOTIFICATION_SCORE ?? 0)}
                  onChange={(e) => setThreshold(['MIN_NOTIFICATION_SCORE'], Number(e.target.value))}
                  className="mt-1 block w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-sm text-slate-100" />
              </label>
              <label className="text-xs text-slate-400">MIN score (positional)
                <input type="number" value={Number(draftThresholds.MIN_NOTIFICATION_SCORE_POSITIONAL ?? 0)}
                  onChange={(e) => setThreshold(['MIN_NOTIFICATION_SCORE_POSITIONAL'], Number(e.target.value))}
                  className="mt-1 block w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-sm text-slate-100" />
              </label>
              {['ALL_BULLISH', 'ALL_BEARISH', 'MIXED', 'CONFIRMATION'].map((k) => (
                <label key={k} className="text-xs text-slate-400">{k} bonus
                  <input type="number" step="0.05" value={Number((draftThresholds.SIGNAL_ALIGNMENT_BONUS as Json | undefined)?.[k] ?? 1)}
                    onChange={(e) => setThreshold(['SIGNAL_ALIGNMENT_BONUS', k], Number(e.target.value))}
                    className="mt-1 block w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-sm text-slate-100" />
                </label>
              ))}
            </div>
          </Card>
          {Object.entries(groups).map(([group, keys]) => (
            <Card key={group} title={`Weights — ${group} (${keys.length})`}>
              <div className="max-h-[45vh] overflow-auto">
                <table className="w-full text-sm">
                  <thead className="sticky top-0 bg-slate-900 text-left text-xs uppercase text-slate-500">
                    <tr><th className="py-1">Analysis</th><th>Default</th><th>Active</th><th>Draft</th></tr>
                  </thead>
                  <tbody>
                    {keys.map((key) => (
                      <tr key={key} className="border-t border-slate-800/60">
                        <td className="py-1 text-xs">{key}{reserved.has(key) && <span className="ml-1 text-slate-500">(reserved 0)</span>}</td>
                        <td className="text-xs text-slate-500">{String(defaultWeights[key] ?? '—')}</td>
                        <td className="text-xs text-slate-400">{String(activeWeights[key] ?? '—')}</td>
                        <td>
                          <input type="number" min={0} max={40} disabled={reserved.has(key)}
                            value={Number(draftWeights[key] ?? 0)}
                            onChange={(e) => setWeight(key, Number(e.target.value))}
                            className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-sm text-slate-100 disabled:opacity-40" />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          ))}
        </>
      )}

      {preview && (
        <Card title={`Preview — active v${String(preview.active_version)} vs draft`}>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
            <KV label="Samples" value={preview.samples} />
            <KV label="Active alerts" value={preview.active_alerts} />
            <KV label="Draft alerts" value={preview.draft_alerts} />
            <KV label="Changed alerts" value={preview.changed_alerts} />
            <KV label="Active mean" value={preview.active_mean_score} />
            <KV label="Draft mean" value={preview.draft_mean_score} />
          </div>
          <div className="mt-2 text-xs text-slate-400">Deltas: {Object.keys((preview.deltas as Json) ?? {}).length} field(s) changed</div>
          {(preview.top_changes as Json[] | undefined)?.length ? (
            <div className="mt-2 overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-left uppercase text-slate-500"><tr><th className="py-1">Time</th><th>Symbol</th><th>Mode</th><th>Active</th><th>Draft</th><th>Δ</th><th>Priorities</th></tr></thead>
                <tbody>
                  {(preview.top_changes as Json[]).map((c: Json, i: number) => (
                    <tr key={i} className="border-t border-slate-800/60">
                      <td className="py-0.5 text-slate-400">{String(c.ts).slice(11, 19)}</td>
                      <td>{String(c.symbol)}</td><td>{String(c.mode)}</td>
                      <td>{fmtNum(c.active_score, 1)}</td><td>{fmtNum(c.draft_score, 1)}</td>
                      <td className={Number(c.delta) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{Number(c.delta) >= 0 ? '+' : ''}{fmtNum(c.delta, 1)}</td>
                      <td className="text-slate-400">{String(c.active_priority)} → {String(c.draft_priority)}{c.active_alert !== c.draft_alert ? ' · alert change' : ''}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <div className="mt-2 text-xs text-slate-500">No stored analysis samples re-scored (analysis_history empty or no changes).</div>}
        </Card>
      )}

      <Card title="Versions">
        {versions.length === 0 ? <div className="text-sm text-slate-500">No activated versions yet (code defaults in effect, v0).</div> : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500"><tr><th className="py-1">Version</th><th>Updated</th><th>By</th><th>Reason</th><th>Parent</th><th></th></tr></thead>
            <tbody>
              {versions.map((v: Json) => (
                <tr key={String(v.version)} className="border-t border-slate-800/60">
                  <td className="py-1 font-medium">v{String(v.version)}{Number(active?.version) === Number(v.version) ? ' · active' : ''}</td>
                  <td>{fmtIst(String(v.updated_at ?? ''))}</td><td>{String(v.updated_by ?? '—')}</td>
                  <td className="text-slate-400">{String(v.reason ?? '—')}</td><td>{v.parent_version ? `v${String(v.parent_version)}` : '—'}</td>
                  <td>{Number(active?.version) !== Number(v.version) && (
                    <button disabled={busy} onClick={() => void rollback(Number(v.version))}
                      className="rounded border border-amber-700 px-2 py-0.5 text-xs text-amber-200 hover:bg-amber-950/40 disabled:opacity-40">Rollback</button>
                  )}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  )
}

function FiiFlowChart({ last5 }: { last5: Json[] }) {
  const option = useMemo(() => ({
    backgroundColor: 'transparent', tooltip: { trigger: 'axis' },
    legend: { top: 0, textStyle: { color: '#cbd5e1', fontSize: 11 } },
    grid: { left: 55, right: 15, top: 26, bottom: 26 },
    xAxis: { type: 'category', data: last5.map((r: Json) => String(r.date).slice(5)), axisLabel: { color: '#94a3b8', fontSize: 10 } },
    yAxis: { type: 'value', axisLabel: { color: '#94a3b8', fontSize: 10 }, splitLine: { lineStyle: { color: '#1e293b' } } },
    series: [
      { name: 'FII cash', type: 'bar', data: last5.map((r: Json) => r.fii_cash ?? null), itemStyle: { color: '#38bdf8' } },
      { name: 'DII cash', type: 'bar', data: last5.map((r: Json) => r.dii_cash ?? null), itemStyle: { color: '#f59e0b' } },
    ],
  }), [last5])
  return last5.length > 0 ? <EChart option={option} height={220} /> : <div className="text-xs text-slate-500">No 5-day FII/DII series.</div>
}

function DailySection({ doc, onOpenSectorRotation }: { doc: Json; onOpenSectorRotation?: (date: string) => void }) {
  const sections = (doc.sections as Json | undefined) ?? {}
  const fii = sections.fii_dii_activity as Json | undefined
  const participant = sections.fo_participant_oi as Json | undefined
  const sector = sections.sector_performance as Json | undefined
  const idx = sections.index_returns as Json | undefined
  const options = (doc.options_internals as Json | undefined) ?? {}
  const week52 = sections.week52 as Json | undefined
  const indices = ((doc.market as Json | undefined)?.indices as Json[] | undefined) ?? []
  const pDays = (participant?.last5 as Json[] | undefined) ?? []
  const [pIdx, setPIdx] = useState(0)
  const safeIdx = Math.min(pIdx, Math.max(0, pDays.length - 1))
  const pRows = pDays[safeIdx] as Json | undefined
  const pNames = pDays[0] ? Object.keys(pDays[0]).filter((k) => k !== 'date') : []
  const fiiP = pDays[safeIdx]?.FII as Json | undefined
  const fiiLongPct = fiiP && Number(fiiP.Long) + Number(fiiP.Short) > 0 ? (Number(fiiP.Long) / (Number(fiiP.Long) + Number(fiiP.Short))) * 100 : null
  const flowNode = (v: any) => {
    const n = toNumOrNull(v)
    if (n === null) return '—'
    return <span className={`font-mono ${n >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{n.toLocaleString('en-IN', { maximumFractionDigits: 1, minimumFractionDigits: 1, signDisplay: 'exceptZero' })}</span>
  }
  const biasNode = (v: any) => {
    const u = String(v || '').toUpperCase()
    const tone = u.includes('BULL') ? 'text-emerald-400' : u.includes('BEAR') ? 'text-rose-400' : 'text-slate-300'
    return <span className={tone}>{fmtValue(v)}</span>
  }
  return (
    <section id={`daily-${String(doc.date)}`} className="space-y-3">
      <Card title={`${fmtDateIst(String(doc.date))} · Day info`} right={<span className="text-xs text-slate-500">generated {fmtIst(String(doc.generated_at ?? ''))}</span>}>
        <div className="grid gap-2 sm:grid-cols-3">
          {indices.map((i: Json) => (
            <KV key={String(i.symbol)} label={String(i.symbol)} value={`${fmtSpot(i.spot)} · exp ${shortExpiry(i.expiry)} · IV ${fmtNum(i.atm_iv, 1)}% · PCR ${fmtNum(i.live_pcr, 2)}`} />
          ))}
        </div>
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="FII / DII flows">
          {!fii ? <div className="text-sm text-slate-500">No FII/DII data.</div> : (
            <>
              <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
                <KV label="Date" value={fii.date} />
                <KV label="FII cash (₹ Cr)" value={flowNode(fii.fii_cash_net)} />
                <KV label="DII cash (₹ Cr)" value={flowNode(fii.dii_cash_net)} />
                <KV label="5d FII cash (₹ Cr)" value={flowNode(fii.fii_cash_5d_sum)} />
                <KV label="FII index fut (₹ Cr)" value={flowNode(fii.fii_index_fut_net)} />
                <KV label="FII index opt (₹ Cr)" value={flowNode(fii.fii_index_opt_net)} />
                <KV label="Cash bias" value={biasNode(fii.bias_cash)} />
                <KV label="Index fut bias" value={biasNode(fii.bias_index_fut)} />
                <KV label="Stock fut / opt" value={<span className="font-mono">{flowNode(fii.fii_stock_fut_net)} <span className="text-slate-500">/</span> {flowNode(fii.fii_stock_opt_net)}</span>} />
              </div>
              <div className="mt-2"><FiiFlowChart last5={(fii.last5 as Json[] | undefined) ?? []} /></div>
            </>
          )}
        </Card>
        <Card title="Participant-wise OI"
          right={pDays.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1">
              {pDays.map((d: Json, i: number) => (
                <button key={String(d.date ?? i)} onClick={() => setPIdx(i)}
                  className={`rounded px-1.5 py-0.5 text-[11px] ${i === safeIdx
                    ? 'bg-sky-600 text-white'
                    : 'border border-slate-700 text-slate-300 hover:bg-slate-800'}`}>
                  {String(d.date ?? '—').slice(5)}
                </button>
              ))}
            </div>
          ) : undefined}>
          {!pRows ? <div className="text-sm text-slate-500">No participant OI data.</div> : (
            <>
              <div className="mb-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                <span>{String(pRows.date)} · Net / Long / Short contracts · {pDays.length} session(s) available</span>
                {fiiLongPct !== null && (
                  <Pill className={fiiLongPct >= 60 ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30' : fiiLongPct <= 40 ? 'bg-rose-500/15 text-rose-300 ring-rose-500/30' : 'bg-slate-600/20 text-slate-300 ring-slate-600/40'}>
                    FII long {fmtNum(fiiLongPct, 1)}% of gross
                  </Pill>
                )}
              </div>
              <table className="w-full text-sm">
                <thead className="text-left text-xs uppercase text-slate-500"><tr><th className="py-1">Participant</th><th className="text-right">Net</th><th className="text-right">Long</th><th className="text-right">Short</th></tr></thead>
                <tbody>
                  {pNames.map((name) => {
                    const val = pRows[name] as Json
                    return (
                      <tr key={name} className="border-t border-slate-800/60">
                        <td className="py-1">{name}</td>
                        <td className={`text-right font-mono ${Number(val?.Net) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>{fmtNum(val?.Net, 0)}</td>
                        <td className="text-right font-mono">{fmtNum(val?.Long, 0)}</td><td className="text-right font-mono">{fmtNum(val?.Short, 0)}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              {pDays.length > 1 && (
                <div className="mt-3 overflow-x-auto">
                  <div className="mb-1 text-[11px] uppercase tracking-wide text-slate-500">Net OI · last {pDays.length} sessions</div>
                  <table className="w-full text-xs">
                    <thead className="text-left text-slate-500">
                      <tr><th className="py-1">Date</th>{pNames.map((n) => <th key={n} className="text-right">{n}</th>)}</tr>
                    </thead>
                    <tbody>
                      {pDays.map((d: Json, di: number) => (
                        <tr key={String(d.date ?? di)} className={`border-t border-slate-800/60 ${di === safeIdx ? 'bg-sky-950/30' : ''}`}>
                          <td className="py-1 font-mono text-slate-400">{String(d.date ?? '—')}</td>
                          {pNames.map((n) => {
                            const netVal = (d[n] as Json | undefined)?.Net
                            return (
                              <td key={n} className={`text-right font-mono ${Number(netVal) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                                {fmtNum(netVal, 0)}
                              </td>
                            )
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </Card>
        <Card title="52-week High / Low">
          {!week52 ? <div className="text-sm text-slate-500">No 52-week data recorded for this date (written after EOD analysis).</div> : (
            <div className="grid gap-4 md:grid-cols-2">
              {(['highs', 'lows'] as const).map((key) => {
                const rows = (week52[key] as Json[] | undefined) ?? []
                return (
                  <div key={key}>
                    <div className="mb-1 text-xs uppercase text-slate-500">{key === 'highs' ? '52W Highs' : '52W Lows'} ({rows.length})</div>
                    {rows.length === 0 ? <div className="text-xs text-slate-500">None today.</div> : rows.slice(0, 15).map((r: Json) => (
                      <div key={String(r.symbol)} className="flex justify-between border-t border-slate-800/60 py-0.5 text-xs">
                        <span>{String(r.symbol)}</span>
                        <span>
                          <span className="font-mono">{fmtNum(r.price, 2)}</span>
                          {r.chg !== null && r.chg !== undefined && (
                            <span className={Number(r.chg) >= 0 ? ' ml-2 text-emerald-400' : ' ml-2 text-rose-400'}>
                              {Number(r.chg) >= 0 ? '+' : ''}{fmtNum(r.chg, 2)}%
                            </span>
                          )}
                        </span>
                      </div>
                    ))}
                  </div>
                )
              })}
            </div>
          )}
        </Card>
        <Card title="Sector performance" right={
          <button onClick={() => onOpenSectorRotation?.(String(doc.date))}
            className="rounded border border-slate-700 px-2 py-0.5 text-[11px] text-sky-300 hover:bg-slate-800">Open Sector Rotation →</button>
        }>
          {!sector ? <div className="text-sm text-slate-500">No sector data.</div> : (
            <div className="grid gap-4 md:grid-cols-2">
              {(['top_gainers', 'top_losers'] as const).map((key) => (
                <div key={key}>
                  <div className="mb-1 text-xs uppercase text-slate-500">{key.replace('_', ' ')}</div>
                  {((sector[key] as Json[] | undefined) ?? []).map((r: Json) => (
                    <div key={String(r.name)} className="flex justify-between border-t border-slate-800/60 py-0.5 text-xs">
                      <span>{String(r.name)}</span>
                      <span className={Number(r.chg) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{Number(r.chg) >= 0 ? '+' : ''}{fmtNum(r.chg, 2)}%</span>
                    </div>
                  ))}
                </div>
              ))}
              <div className="text-[11px] text-slate-500">Advancing {fmtValue(sector.advancing)} · Declining {fmtValue(sector.declining)} of {fmtValue(sector.total_sectors)} sectors</div>
            </div>
          )}
        </Card>
        <Card title="Index returns & options internals">
          {idx && (
            <div className="mb-2 grid gap-3 md:grid-cols-2">
              {(['top_gainers', 'top_losers'] as const).map((key) => (
                <div key={key}>
                  <div className="mb-1 text-xs uppercase text-slate-500">{key.replace('_', ' ')}</div>
                  {((idx[key] as Json[] | undefined) ?? []).slice(0, 5).map((r: Json) => (
                    <div key={String(r.name)} className="flex justify-between border-t border-slate-800/60 py-0.5 text-xs">
                      <span>{String(r.name)}</span>
                      <span className={Number(r.chg_pct) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{Number(r.chg_pct) >= 0 ? '+' : ''}{fmtNum(r.chg_pct, 2)}%</span>
                    </div>
                  ))}
                </div>
              ))}
            </div>
          )}
          {Object.keys(options).length > 0 && (
            <table className="w-full text-xs">
              <thead className="text-left uppercase text-slate-500"><tr><th className="py-1">Index</th><th>Spot</th><th>ATM IV</th><th>Straddle</th><th>PCR</th><th>Max pain</th></tr></thead>
              <tbody>
                {Object.entries(options).map(([sym, v]) => (
                  <tr key={sym} className="border-t border-slate-800/60">
                    <td className="py-0.5">{sym}</td><td>{fmtNum((v as Json).spot, 2)}</td>
                    <td>{fmtNum((v as Json).atm_iv, 2)}</td><td>{fmtNum((v as Json).atm_straddle, 1)}</td>
                    <td>{fmtNum((v as Json).live_pcr, 3)}</td><td>{fmtNum((v as Json).max_pain, 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {!idx && Object.keys(options).length === 0 && <div className="text-sm text-slate-500">No index/options data.</div>}
        </Card>
      </div>
      <details className="text-xs text-slate-500">
        <summary className="cursor-pointer">Raw day data (sources: {((doc.sources as Json[] | undefined) ?? []).map((s: Json) => `${String(s.name)}${s.ok ? '' : ' ✗'}`).join(', ')})</summary>
        <pre className="mt-1 max-h-64 overflow-auto rounded bg-slate-950 p-2 text-[10px] text-slate-400">{JSON.stringify(doc, null, 2)}</pre>
      </details>
    </section>
  )
}

function DailyPage({ onAuthFail }: { onAuthFail: () => void }) {
  const [docs, setDocs] = useState<Json[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [view, setView] = useState<'report' | 'rrg'>('report')
  const [rrgDate, setRrgDate] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const list = await api<Json>('/api/v1/daily')
      const dates = ((list.dates as string[] | undefined) ?? []).slice(0, 7)
      const loaded = await Promise.all(dates.map((d) => api<Json>(`/api/v1/daily/${encodeURIComponent(d)}`)))
      setDocs(loaded)
      setError(null)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onAuthFail()
      setError(err instanceof Error ? err.message : 'load failed')
    } finally { setLoading(false) }
  }, [onAuthFail])
  useEffect(() => { void load() }, [load])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-slate-200">Day Info</span>
        <div className="inline-flex rounded border border-slate-700 p-0.5 text-xs">
          <button onClick={() => setView('report')}
            className={`rounded px-2 py-1 ${view === 'report' ? 'bg-sky-500/20 text-sky-300' : 'text-slate-400 hover:text-slate-200'}`}>Daily Report</button>
          <button onClick={() => setView('rrg')}
            className={`rounded px-2 py-1 ${view === 'rrg' ? 'bg-sky-500/20 text-sky-300' : 'text-slate-400 hover:text-slate-200'}`}>Sector Rotation · RRG</button>
        </div>
        {view === 'report' && docs.map((d: Json) => (
          <a key={String(d.date)} href={`#daily-${String(d.date)}`}
            className="rounded border border-slate-700 px-2 py-0.5 text-xs text-slate-300 hover:bg-slate-800">{String(d.date)}</a>
        ))}
        {view === 'report' && (
          <button onClick={() => void load()} className="ml-auto rounded border border-slate-700 px-2 py-1 text-xs hover:bg-slate-800">Refresh</button>
        )}
      </div>
      {view === 'report' ? (
        <>
          <ErrorBanner error={error} />
          {loading && docs.length === 0 ? <div className="text-sm text-slate-400">Loading day info…</div> : null}
          {!loading && docs.length === 0 ? (
            <div className="text-sm text-slate-500">No day data yet — written by the EOD post-market run (~16:30 IST).</div>
          ) : docs.map((doc: Json) => (
            <DailySection key={String(doc.date)} doc={doc}
              onOpenSectorRotation={(date) => { setRrgDate(date); setView('rrg') }} />
          ))}
        </>
      ) : (
        <SectorRotationView onAuthFail={onAuthFail} initialDate={rrgDate} />
      )}
    </div>
  )
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [checking, setChecking] = useState(true)
  const [tab, setTabState] = useState<Tab>(() => tabFromHash())
  const setTab = useCallback((t: Tab) => {
    setTabState(t)
    if (window.location.hash !== `#/${t}`) window.location.hash = `#/${t}`
  }, [])
  useEffect(() => {
    const onHash = () => setTabState(tabFromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  const [marketSymbol, setMarketSymbol] = useState('NIFTY')
  const [toast, setToast] = useState<Json | null>(null)
  const [toastPaused, setToastPaused] = useState(false)
  const lastAlertRef = useRef<number | null>(null)
  const dismissedToastRef = useRef<Set<number>>(new Set())
  const { snapshot, connected, error } = useSnapshot(Boolean(session))
  const dismissToast = useCallback(() => {
    setToast((current) => {
      if (current) dismissedToastRef.current.add(Number(current.id))
      return null
    })
  }, [])

  useEffect(() => {
    api<Session>('/api/v1/auth/session')
      .then((s) => setSession(s))
      .catch(() => setSession(null))
      .finally(() => setChecking(false))
  }, [])

  const onLogout = useCallback(async () => {
    if (session) {
      try {
        await api('/api/v1/auth/logout', { method: 'POST', headers: { 'X-CSRF-Token': session.csrf } })
      } catch { /* session already gone */ }
    }
    setSession(null)
    setTab('overview')
  }, [session])

  const onAuthFail = useCallback(() => { setSession(null) }, [])
  const onAlertNavigate = useCallback((link: Json) => {
    const page = String(link?.page || '')
    if (page === 'market') {
      if (link.symbol) setMarketSymbol(String(link.symbol))
      setTab('market')
    } else if (page === 'positions') {
      setTab('positions')
    } else if (page === 'decision') {
      setTab('decisions')
    } else if (page === 'daily') {
      setTab('daily')
    }
  }, [])
  const latestAlert = snapshot?.overview?.alert_summary?.latest
  const latestAlertId = latestAlert ? Number(latestAlert.id) : null
  useEffect(() => {
    if (latestAlertId === null) return
    if (lastAlertRef.current === null) { lastAlertRef.current = latestAlertId; return }
    if (latestAlertId > lastAlertRef.current) {
      lastAlertRef.current = latestAlertId
      if (!dismissedToastRef.current.has(latestAlertId)) {
        setToastPaused(false)
        setToast(latestAlert)
      }
    }
  }, [latestAlertId, latestAlert])
  useEffect(() => {
    if (!toast || toastPaused) return
    const priority = parseAlertContent(toast).priority || String(toast.priority || '')
    const ttl = priority === 'CRITICAL' || priority === 'HIGH' ? 10000 : 6000
    const timer = window.setTimeout(dismissToast, ttl)
    return () => window.clearTimeout(timer)
  }, [toast, toastPaused, dismissToast])
  useEffect(() => {
    if (!toast) return
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') dismissToast() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [toast, dismissToast])
  const toastParsed = useMemo(() => (toast ? parseAlertContent(toast) : null), [toast])
  const toastPriority = toastParsed?.priority || String(toast?.priority || '')
  const toastTopFactor = toastParsed?.isAnalysis
    ? (toastParsed.bearish[0] || toastParsed.bullish[0] || toastParsed.neutral[0] || null)
    : null
  const toastDirection = toastParsed?.direction || (toast?.direction ? String(toast.direction).toUpperCase() : null)
  const toastChange = toastParsed?.changePct ?? null

  if (checking) return <div className="flex min-h-screen items-center justify-center text-slate-400">Loading…</div>
  if (!session) return <Login onLogin={setSession} />

  return (
    <div className="min-h-screen">
      <TopBar session={session} snapshot={snapshot} connected={connected} tab={tab} setTab={setTab}
        onLogout={() => void onLogout()} onAuthFail={onAuthFail} />
      <main className="mx-auto max-w-7xl space-y-4 p-4">
        <ErrorBanner error={error} />
        {tab === 'overview' && <OverviewPage snapshot={snapshot} onOpenMarket={(sym) => { setMarketSymbol(sym); setTab('market') }} />}
        {tab === 'positions' && <PositionsPage snapshot={snapshot} session={session} onAuthFail={onAuthFail} />}
        {tab === 'market' && <MarketPage onAuthFail={onAuthFail} initialSymbol={marketSymbol} />}
        {tab === 'signals' && <SignalsPage onAuthFail={onAuthFail} />}
        {tab === 'decisions' && <DecisionsPage onAuthFail={onAuthFail} />}
        {tab === 'alerts' && <AlertsPage session={session} snapshot={snapshot} onAuthFail={onAuthFail} onNavigate={onAlertNavigate} />}
        {tab === 'research' && <ResearchPage onAuthFail={onAuthFail} />}
        {tab === 'daily' && <DailyPage onAuthFail={onAuthFail} />}
        {tab === 'risk' && <RiskPage snapshot={snapshot} />}
        {tab === 'ops' && <OpsPage snapshot={snapshot} onAuthFail={onAuthFail} />}
        {tab === 'weights' && <WeightsPage session={session} snapshot={snapshot} onAuthFail={onAuthFail} />}
        {tab === 'config' && <ConfigPage session={session} onAuthFail={onAuthFail} />}
        {tab === 'audit' && <AuditPage onAuthFail={onAuthFail} />}
        {tab === 'logs' && <LogsPage onAuthFail={onAuthFail} />}
      </main>
      {toast && (
        <div
          role={toastPriority === 'CRITICAL' || toastPriority === 'HIGH' ? 'alert' : 'status'}
          onMouseEnter={() => setToastPaused(true)}
          onMouseLeave={() => setToastPaused(false)}
          onFocus={() => setToastPaused(true)}
          onBlur={() => setToastPaused(false)}
          className="fixed right-4 top-4 z-50 w-[calc(100vw-2rem)] max-w-sm rounded-lg border border-slate-700 bg-slate-900 p-3 text-left shadow-2xl">
          <div className="flex items-start gap-2">
            <button onClick={() => { setTab('alerts'); dismissToast() }}
              className="min-w-0 flex-1 rounded text-left focus:outline-none focus-visible:ring-1 focus-visible:ring-sky-500">
              <div className="flex flex-wrap items-center gap-2 text-[11px]">
                <Pill className={alertPriorityClass(toastPriority)}>{toastPriority}</Pill>
                <span className="text-slate-400">{String(toast.kind)}</span>
                {(toast.symbol || toastParsed?.symbol) && <span className="text-sky-300">{String(toast.symbol || toastParsed?.symbol)}</span>}
                {toastParsed?.price && (
                  <span className="font-mono text-slate-200">
                    {toastParsed.price}
                    {toastChange !== null && Number.isFinite(toastChange) && (
                      <span className={toastChange >= 0 ? ' ml-1 text-emerald-400' : ' ml-1 text-rose-400'}>
                        {toastChange >= 0 ? '▲' : '▼'} {toastChange >= 0 ? '+' : ''}{fmtNum(toastChange, 2)}%
                      </span>
                    )}
                  </span>
                )}
              </div>
              {toastParsed?.setupCard ? (
                <>
                  <div className="mt-1 flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-slate-100">{toastParsed.setupCard.title}</span>
                    <span className={toastParsed.setupCard.conditionsMet >= toastParsed.setupCard.conditionsTotal ? 'text-xs text-emerald-400' : 'text-xs text-amber-300'}>
                      {toastParsed.setupCard.conditionsMet}/{toastParsed.setupCard.conditionsTotal}
                    </span>
                  </div>
                  {toastParsed.setupCard.conditions.filter((c) => !c.passed).length > 0 && (
                    <div className="mt-0.5 truncate text-xs text-amber-300/90">
                      Not confirmed: {toastParsed.setupCard.conditions.filter((c) => !c.passed).map((c) => c.label).join(', ')}
                    </div>
                  )}
                </>
              ) : toastParsed?.isAnalysis ? (
                <>
                  <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
                    <span className="font-mono font-semibold text-slate-100">{fmtNum(toastParsed.score, 1)}</span>
                    {toastDirection && (
                      <span className={toastDirection === 'BULLISH' ? 'text-emerald-400' : toastDirection === 'BEARISH' ? 'text-rose-400' : 'text-slate-300'}>
                        {toastDirection}
                      </span>
                    )}
                    {toastParsed.convictionPct !== null && <span className="text-xs text-slate-400">{fmtNum(toastParsed.convictionPct, 1)}%</span>}
                  </div>
                  {toastTopFactor && (
                    <div className="mt-0.5 truncate text-xs text-slate-300">
                      {toastTopFactor.label}: {toastTopFactor.value}
                    </div>
                  )}
                </>
              ) : (
                <div className="mt-1 text-sm text-slate-100">{String(toast.title || '')}</div>
              )}
            </button>
            <button onClick={dismissToast} aria-label="Dismiss notification" title="Dismiss"
              className="-mr-1 -mt-1 rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100 focus:outline-none focus-visible:ring-1 focus-visible:ring-sky-500">
              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8" className="h-4 w-4" aria-hidden="true">
                <path d="M5 5l10 10M15 5L5 15" strokeLinecap="round" />
              </svg>
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
