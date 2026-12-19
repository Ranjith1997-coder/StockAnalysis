export type Session = { subject: string; csrf: string; expires_at: number }

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function api<T>(path: string, opts: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(opts.headers as Record<string, string> | undefined) }
  if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json'
  const res = await fetch(path, { credentials: 'same-origin', ...opts, headers })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch { /* non-JSON error body */ }
    throw new ApiError(res.status, detail)
  }
  return (await res.json()) as T
}

export function fmtInr(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return new Intl.NumberFormat('en-IN', {
    style: 'currency', currency: 'INR', maximumFractionDigits: digits,
    minimumFractionDigits: digits,
  }).format(value)
}

export function fmtNum(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return Number(value).toLocaleString('en-IN', { maximumFractionDigits: digits })
}

export function fmtAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '—'
  if (seconds < 1) return '<1s'
  if (seconds < 60) return `${Math.round(seconds)}s`
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`
  return `${Math.round(seconds / 3600)}h`
}

export function fmtIst(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', hour12: false,
    day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

export function fmtTimeIst(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return d.toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata', hour12: false,
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  })
}

export function fmtDateIst(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso.length === 10 ? `${iso}T00:00:00+05:30` : iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  return d.toLocaleDateString('en-IN', {
    timeZone: 'Asia/Kolkata', weekday: 'short', day: '2-digit',
    month: 'short', year: 'numeric',
  })
}

export function istDay(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' })
}

export function epochToIso(epoch: number | null | undefined): string | null {
  if (epoch === null || epoch === undefined || !Number.isFinite(Number(epoch))) return null
  return new Date(Number(epoch) * 1000).toISOString()
}

export type GlobalHealth = {
  data_health: string
  max_gap_sec: number | null
  auth_ok: boolean
  backup_ok: boolean
  backup_last_ts: string | null
  backup_reason?: string | null
  event_today: {
    tier: string
    name?: string | null
    stand_down: boolean
    has_tentative: boolean
    events?: any[]
    next_event?: { event_date: string; event_name: string; tier: string; is_tentative: boolean } | null
  }
}

export type SaLive = {
  status: string
  bnf_pct_from_open: number | null
  trigger_pct: number
  target_i15_spread_pct: number | null
  target_i15_oi: number | null
  i15_pass: boolean | null
}

export type SseSnapshot = {
  overview?: Record<string, any>
  positions?: Record<string, any>
  global_health?: GlobalHealth
  sa_live?: SaLive
}

export function fetchResearchGovernance(): Promise<Record<string, any>> {
  return api('/api/v1/research/governance')
}

export function fetchOpsHealth(): Promise<Record<string, any>> {
  return api('/api/v1/ops/health')
}

export function fetchCockpit(): Promise<Record<string, any>> {
  return api('/api/v1/cockpit')
}

export function fetchUpcomingEvents(days = 14): Promise<Record<string, any>> {
  return api(`/api/v1/events/upcoming?days=${days}`)
}
