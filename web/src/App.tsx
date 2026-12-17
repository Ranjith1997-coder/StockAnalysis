import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError, fmtAge, fmtInr, fmtIst, fmtNum, type Session } from './api'

type Tab = 'overview' | 'positions' | 'decisions' | 'config' | 'audit' | 'logs'
type Json = Record<string, any>

const TABS: { id: Tab; label: string }[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'positions', label: 'Positions' },
  { id: 'decisions', label: 'Decisions' },
  { id: 'config', label: 'Config' },
  { id: 'audit', label: 'Audit' },
  { id: 'logs', label: 'Logs' },
]

const LOG_UNITS = [
  'stockanalysis-market-data',
  'stockanalysis-paper-trading',
  'stockanalysis-analysis-engine',
  'stockanalysis-volatility-engine',
  'stockanalysis-data-gateway',
  'stockanalysis-signal-intelligence',
  'stockanalysis-ui',
]

function todayIst(): string {
  return new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' })
}

function dqTone(dq: string): string {
  if (dq === 'OK') return 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
  if (dq === 'DEGRADED') return 'bg-amber-500/15 text-amber-300 ring-amber-500/30'
  if (dq === 'STALE') return 'bg-rose-500/15 text-rose-300 ring-rose-500/30'
  return 'bg-slate-500/15 text-slate-300 ring-slate-500/30'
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

function TopBar({ session, snapshot, tab, setTab, onLogout }: {
  session: Session; snapshot: Json | null; tab: Tab; setTab: (t: Tab) => void; onLogout: () => void
}) {
  const overview = snapshot?.overview
  const indices: Json[] = overview?.indices ?? []
  return (
    <header className="sticky top-0 z-20 border-b border-slate-800 bg-slate-950/95 backdrop-blur">
      <div className="flex flex-wrap items-center gap-3 px-4 py-2">
        <span className="text-sm font-semibold text-slate-100">StockAnalysis</span>
        {overview && (
          <Pill className={overview.session?.phase === 'open'
            ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
            : 'bg-slate-500/15 text-slate-300 ring-slate-500/30'}>
            {overview.session?.phase ?? '—'} · {fmtIst(overview.as_of).slice(-8)}
          </Pill>
        )}
        {overview && (
          <Pill className={overview.entry_gate === 'OPEN'
            ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
            : 'bg-rose-500/15 text-rose-300 ring-rose-500/30'}>
            entries: {overview.entry_gate}
          </Pill>
        )}
        <div className="flex flex-1 flex-wrap items-center gap-2 text-xs text-slate-300">
          {indices.map((idx) => (
            <span key={idx.symbol} className="flex items-center gap-1.5 rounded border border-slate-800 px-2 py-1">
              <span className="font-medium text-slate-200">{idx.symbol}</span>
              <span>{fmtNum(idx.spot, 2)}</span>
              <span className={(idx.change_pct ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                {idx.change_pct !== null && idx.change_pct !== undefined ? `${idx.change_pct >= 0 ? '+' : ''}${fmtNum(idx.change_pct, 2)}%` : ''}
              </span>
              <span className="text-slate-500">exp {idx.expiry || '—'}</span>
              <Pill className={dqTone(idx.dq)}>{idx.dq}</Pill>
            </span>
          ))}
        </div>
        <span className="text-xs text-slate-500">{overview?.session?.deployed_sha ?? ''}</span>
        <span className="text-xs text-slate-400">{session.subject}</span>
        <button onClick={onLogout} className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800">
          Sign out
        </button>
      </div>
      <nav className="flex gap-1 overflow-x-auto px-3 pb-1">
        {TABS.map((t) => (
          <button key={t.id} onClick={() => setTab(t.id)}
            className={`rounded-t px-3 py-1.5 text-sm ${tab === t.id
              ? 'bg-slate-900 text-sky-300 ring-1 ring-inset ring-slate-700'
              : 'text-slate-400 hover:bg-slate-900/60 hover:text-slate-200'}`}>
            {t.label}
          </button>
        ))}
      </nav>
    </header>
  )
}

function OverviewPage({ snapshot }: { snapshot: Json | null }) {
  const o = snapshot?.overview
  if (!o) return <div className="text-sm text-slate-400">Loading overview…</div>
  const account = o.account ?? {}
  const positions: Json[] = snapshot?.positions?.positions ?? []
  const services: Json[] = o.services ?? []
  const ops = o.ops ?? {}
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <Card title="Market / data quality" className="lg:col-span-2">
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase text-slate-500">
            <tr><th className="py-1">Index</th><th>Spot</th><th>Expiry</th><th>DTE</th><th>ATM IV</th><th>PCR</th><th>Keyed legs</th><th>Agg age</th><th>DQ</th></tr>
          </thead>
          <tbody>
            {(o.indices ?? []).map((idx: Json) => (
              <tr key={idx.symbol} className="border-t border-slate-800/60">
                <td className="py-1.5 font-medium">{idx.symbol}</td>
                <td>{fmtNum(idx.spot, 2)}</td>
                <td>{idx.expiry || '—'}</td>
                <td>{idx.dte_business ?? '—'}</td>
                <td>{fmtNum(idx.atm_iv, 2)}</td>
                <td>{fmtNum(idx.live_pcr, 3)}</td>
                <td>{idx.keyed_fields ?? 0}</td>
                <td>{fmtAge(idx.agg_age_s)}</td>
                <td><Pill className={dqTone(idx.dq)}>{idx.dq}</Pill></td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>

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
                <tr key={p.position_id} className="border-t border-slate-800/60">
                  <td className="py-1.5 font-medium">{p.symbol}</td>
                  <td>{p.strategy}</td>
                  <td>{p.expiry}</td>
                  <td>{fmtInr(p.entry_credit, 2)}</td>
                  <td className={(p.unrealized_est ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(p.unrealized_est, 2)}</td>
                  <td>{fmtNum(p.r_multiple, 2)}</td>
                  <td>{p.mark_policy || '—'}</td>
                  <td>{p.chain_matches ? <Pill className="bg-emerald-500/15 text-emerald-300 ring-emerald-500/30">ok</Pill>
                    : <Pill className="bg-rose-500/15 text-rose-300 ring-rose-500/30">mismatch</Pill>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      <Card title="Services">
        <div className="space-y-1 text-sm">
          {services.map((s: Json) => (
            <div key={s.name} className="flex items-center justify-between border-t border-slate-800/60 py-1 first:border-t-0">
              <span className="text-slate-300">{s.name}</span>
              <span className="flex items-center gap-2 text-xs">
                <span className="text-slate-500">{fmtAge(s.age_s)}</span>
                <Pill className={s.ok ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30' : 'bg-rose-500/15 text-rose-300 ring-rose-500/30'}>
                  {s.status}
                </Pill>
              </span>
            </div>
          ))}
        </div>
      </Card>

      <Card title="Latest decisions" className="lg:col-span-2">
        {(o.alerts ?? []).length === 0 ? <div className="text-sm text-slate-500">No decisions recorded today.</div> : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr><th className="py-1">Time</th><th>Symbol</th><th>Strategy</th><th>Action</th><th>Reason</th><th>Lots</th></tr>
            </thead>
            <tbody>
              {(o.alerts ?? []).map((a: Json, i: number) => (
                <tr key={i} className="border-t border-slate-800/60">
                  <td className="py-1 text-slate-400">{fmtIst(a.ts).slice(-8)}</td>
                  <td>{a.symbol}</td>
                  <td>{a.strategy}</td>
                  <td>{a.action}</td>
                  <td className="text-slate-400">{a.reason || '—'}</td>
                  <td>{a.lots ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      <Card title="Data & ops">
        <div className="space-y-2 text-sm">
          <div>Capture today: {ops.capture?.present
            ? <span>{ops.capture.files} files · {ops.capture.chain_keys} chain keys</span>
            : <span className="text-slate-500">manifest not written yet</span>}</div>
          <div>Archive days: {ops.archive?.count ?? 0} {ops.archive?.latest ? `(latest ${ops.archive.latest.day})` : ''}</div>
          <div>Shadow S-A: {ops.shadow?.present ? `${ops.shadow.rows ?? '?'} rows` : 'not present'}</div>
          <div>Backup target: {ops.backup_target_configured
            ? <Pill className="bg-emerald-500/15 text-emerald-300 ring-emerald-500/30">configured</Pill>
            : <Pill className="bg-amber-500/15 text-amber-300 ring-amber-500/30">not configured</Pill>}</div>
        </div>
      </Card>
    </div>
  )
}

function PositionsPage({ snapshot }: { snapshot: Json | null }) {
  const positions: Json[] = snapshot?.positions?.positions ?? []
  if (!snapshot) return <div className="text-sm text-slate-400">Loading positions…</div>
  if (positions.length === 0) return <div className="text-sm text-slate-500">No open positions.</div>
  return (
    <div className="space-y-4">
      {positions.map((p: Json) => (
        <Card key={p.position_id} title={`${p.symbol} · ${p.strategy} · exp ${p.expiry}`}
          right={<span className="text-xs text-slate-400">
            R {fmtNum(p.r_multiple, 2)} · risk unit {fmtInr(p.risk_unit)} · max loss/lot {fmtInr(p.max_loss_per_lot)} · mark {p.mark_policy || '—'}
          </span>}>
          {!p.chain_matches && (
            <div className="mb-2 rounded border border-rose-700 bg-rose-950/40 px-2 py-1 text-xs text-rose-200">
              Chain expiry {p.chain_expiry || 'missing'} does not match position expiry {p.expiry}
            </div>
          )}
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr><th className="py-1">Strike</th><th>Side</th><th>Lots</th><th>Entry</th><th>Mark</th><th>Source</th><th>Bid / Ask</th><th>Age</th><th>Live</th></tr>
            </thead>
            <tbody>
              {(p.legs ?? []).map((leg: Json, i: number) => (
                <tr key={i} className="border-t border-slate-800/60">
                  <td className="py-1 font-medium">{leg.strike} {leg.option_type}</td>
                  <td>{leg.side}</td>
                  <td>{leg.lots}</td>
                  <td>{fmtNum(leg.entry_premium, 2)}</td>
                  <td>{fmtNum(leg.current_premium, 2)}</td>
                  <td>{leg.current_source || '—'}</td>
                  <td>{fmtNum(leg.bid, 2)} / {fmtNum(leg.ask, 2)}</td>
                  <td>{fmtAge(leg.quote_age_s)}</td>
                  <td>{leg.live_found ? 'yes' : <span className="text-amber-400">no</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="mt-2 flex flex-wrap gap-4 text-xs text-slate-400">
            <span>Entry credit {fmtInr(p.entry_credit, 2)}</span>
            <span>Est. unrealized <span className={(p.unrealized_est ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}>{fmtInr(p.unrealized_est, 2)}</span></span>
            <span>Trigger {p.trigger_reason || '—'} (streak {p.trigger_streak ?? 0})</span>
            <span>Source {p.signal_source || '—'}</span>
            {p.risk_flag ? <span className="text-amber-300">flag: {p.risk_flag}</span> : null}
          </div>
        </Card>
      ))}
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
      <div className="text-xs text-slate-200">{fmtValue(value)}</div>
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
  }, [date, action, symbol, onAuthFail])

  useEffect(() => { void load() }, [load])
  useEffect(() => { setExpanded(null); setDetails({}); setDetailErrors({}) }, [date])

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
        </div>
        <ErrorBanner error={error} />
        {rejections.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {rejections.map((r: Json, i: number) => (
              <Pill key={i} className="bg-slate-700/30 text-slate-300 ring-slate-600/40">
                {r.symbol}:{r.strategy}:{r.reason} · {r.count}
              </Pill>
            ))}
          </div>
        )}
      </Card>
      <Card title={`Decisions ${date}${missing ? ' (no file)' : ` (${items.length})`}`}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-slate-500">
              <tr><th className="py-1"></th><th>Time</th><th>Symbol</th><th>Strategy</th><th>Action</th><th>Reason</th><th>Lots</th><th>Spot</th><th>Max loss/lot</th><th>R</th><th>Flag</th><th>Mark</th><th>PINN z</th></tr>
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
            {Object.entries(state.schema as Record<string, Json>).map(([key, meta]) => (
              <tr key={key} className="border-t border-slate-800/60">
                <td className="py-1 font-medium">{key}</td>
                <td>{state.values?.[key] !== undefined ? String(state.values[key]) : <span className="text-slate-500">default</span>}</td>
                <td className="text-xs text-slate-400">{meta.type} [{meta.min}, {meta.max}]</td>
                <td>
                  <input value={edits[key] ?? ''} onChange={(e) => setEdits((p) => ({ ...p, [key]: e.target.value }))}
                    placeholder={state.values?.[key] !== undefined ? String(state.values[key]) : ''}
                    className="w-28 rounded border border-slate-700 bg-slate-950 px-2 py-1" />
                </td>
                <td>
                  <button disabled={edits[key] === undefined || edits[key] === '' || !reason.trim()}
                    onClick={() => void save(key)}
                    className="rounded bg-sky-600 px-2 py-1 text-xs text-white hover:bg-sky-500 disabled:opacity-40">Apply</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <Card title="Phase 0 flags — read-only (systemd / .env)">
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase text-slate-500">
            <tr><th className="py-1">Flag</th><th>Env var</th><th>Default</th><th>Note</th></tr>
          </thead>
          <tbody>
            {(state.flags ?? []).map((f: Json) => (
              <tr key={f.key} className="border-t border-slate-800/60">
                <td className="py-1 font-medium">{f.key}</td><td className="text-slate-400">{f.env}</td>
                <td>{f.default}</td><td className="text-slate-400">{f.note}</td>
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
  const [unit, setUnit] = useState(LOG_UNITS[0])
  const [lines, setLines] = useState(200)
  const [text, setText] = useState('')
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
  return (
    <Card title="Service logs" right={
      <div className="flex gap-2 text-xs">
        <select value={unit} onChange={(e) => setUnit(e.target.value)} className="rounded border border-slate-700 bg-slate-950 px-2 py-1">
          {LOG_UNITS.map((u) => <option key={u} value={u}>{u}</option>)}
        </select>
        <input type="number" min={10} max={500} value={lines} onChange={(e) => setLines(Number(e.target.value))}
          className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1" />
        <button onClick={() => void load()} className="rounded border border-slate-700 px-2 py-1 hover:bg-slate-800">Reload</button>
      </div>
    }>
      <ErrorBanner error={error} />
      <pre className="max-h-[70vh] overflow-auto whitespace-pre-wrap rounded bg-slate-950 p-3 text-xs text-slate-300">{text}</pre>
    </Card>
  )
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [checking, setChecking] = useState(true)
  const [tab, setTab] = useState<Tab>('overview')
  const { snapshot, connected, error } = useSnapshot(Boolean(session))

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
  const liveTone = useMemo(() => connected
    ? 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30'
    : 'bg-amber-500/15 text-amber-300 ring-amber-500/30', [connected])

  if (checking) return <div className="flex min-h-screen items-center justify-center text-slate-400">Loading…</div>
  if (!session) return <Login onLogin={setSession} />

  return (
    <div className="min-h-screen">
      <TopBar session={session} snapshot={snapshot} tab={tab} setTab={setTab} onLogout={() => void onLogout()} />
      <main className="mx-auto max-w-7xl space-y-4 p-4">
        <div className="flex items-center justify-between text-xs text-slate-500">
          <span>as of {snapshot?.overview?.as_of ? fmtIst(snapshot.overview.as_of) : '—'}</span>
          <Pill className={liveTone}>{connected ? 'live' : 'reconnecting'}</Pill>
        </div>
        <ErrorBanner error={error} />
        {tab === 'overview' && <OverviewPage snapshot={snapshot} />}
        {tab === 'positions' && <PositionsPage snapshot={snapshot} />}
        {tab === 'decisions' && <DecisionsPage onAuthFail={onAuthFail} />}
        {tab === 'config' && <ConfigPage session={session} onAuthFail={onAuthFail} />}
        {tab === 'audit' && <AuditPage onAuthFail={onAuthFail} />}
        {tab === 'logs' && <LogsPage onAuthFail={onAuthFail} />}
      </main>
    </div>
  )
}
