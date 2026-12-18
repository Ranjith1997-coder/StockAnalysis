export interface AlertFactor {
  label: string
  value: string
  badge?: string
  detail?: string
}

export interface AlertLevels {
  support?: string
  resistance?: string
  range?: string
}

export interface AlertCondition {
  label: string
  metric?: string
  passed: boolean
}

export interface AlertBox {
  floor?: number
  ceiling?: number
  widthPct?: number
  spot?: number
  maxPain?: number
  maxPainDevPct?: number
}

export interface AlertSetup {
  type: string
  title: string
  conditionsMet: number
  conditionsTotal: number
  conditions: AlertCondition[]
  box?: AlertBox
  direction?: string | null
  tradeLine?: string | null
  mode?: string | null
}

export interface ParsedAlert {
  symbol: string
  price: string | null
  changePct: number | null
  priority: string | null
  score: number | null
  direction: string | null
  convictionPct: number | null
  alignment: string | null
  isAnalysis: boolean
  setupCard: AlertSetup | null
  bullish: AlertFactor[]
  bearish: AlertFactor[]
  neutral: AlertFactor[]
  levels: AlertLevels | null
  cleanedLines: string[]
  hasMore: boolean
}

export const PRIORITY_ORDER: Record<string, number> = {
  CRITICAL: 0,
  HIGH: 1,
  MEDIUM: 2,
  LOW: 3,
  INFO: 4,
}

function mapStructuredFactor(raw: any): AlertFactor | null {
  if (!raw || typeof raw !== 'object') return null
  const label = String(raw.label || '').trim()
  if (!label) return null
  const badge = raw.badge ? String(raw.badge) : undefined
  const detail = raw.detail ? String(raw.detail) : undefined
  return { label, value: String(raw.value ?? ''), badge, detail }
}

function mapStructuredSetup(raw: any): AlertSetup | null {
  if (!raw || typeof raw !== 'object' || !raw.type) return null
  const boxRaw = raw.box && typeof raw.box === 'object' ? raw.box : null
  const box: AlertBox | undefined = boxRaw ? {
    floor: boxRaw.floor != null ? Number(boxRaw.floor) : undefined,
    ceiling: boxRaw.ceiling != null ? Number(boxRaw.ceiling) : undefined,
    widthPct: boxRaw.width_pct != null ? Number(boxRaw.width_pct) : (boxRaw.widthPct != null ? Number(boxRaw.widthPct) : undefined),
    spot: boxRaw.spot != null ? Number(boxRaw.spot) : undefined,
    maxPain: boxRaw.max_pain != null ? Number(boxRaw.max_pain) : (boxRaw.maxPain != null ? Number(boxRaw.maxPain) : undefined),
    maxPainDevPct: boxRaw.max_pain_dev_pct != null ? Number(boxRaw.max_pain_dev_pct) : (boxRaw.maxPainDevPct != null ? Number(boxRaw.maxPainDevPct) : undefined),
  } : undefined
  const conditions: AlertCondition[] = Array.isArray(raw.conditions)
    ? raw.conditions.map((c: any) => ({
        label: String(c?.label || '').trim(),
        metric: c?.metric ? String(c.metric) : undefined,
        passed: Boolean(c?.passed),
      })).filter((c: AlertCondition) => c.label)
    : []
  return {
    type: String(raw.type),
    title: String(raw.title || raw.type),
    conditionsMet: Number(raw.conditions_met ?? raw.conditionsMet ?? conditions.filter((c) => c.passed).length),
    conditionsTotal: Number(raw.conditions_total ?? raw.conditionsTotal ?? conditions.length),
    conditions,
    box: raw.type === 'RANGE_BOUND_SETUP' ? box : undefined,
    direction: raw.direction ? String(raw.direction).toUpperCase() : null,
    tradeLine: raw.trade_line || raw.tradeLine || null,
    mode: raw.mode || null,
  }
}

function parseStructuredPayload(alert: Record<string, any>): ParsedAlert | null {
  const payload = alert.payload && typeof alert.payload === 'object' ? alert.payload : null
  const structured = payload && typeof payload.structured === 'object' ? payload.structured : null
  if (!structured) return null
  const factors = structured.factors && typeof structured.factors === 'object' ? structured.factors : {}
  const mapFactors = (raw: any): AlertFactor[] => (
    Array.isArray(raw) ? raw.map(mapStructuredFactor).filter((f: AlertFactor | null): f is AlertFactor => f !== null) : []
  )
  const bullish = mapFactors(factors.BULLISH)
  const bearish = mapFactors(factors.BEARISH)
  const neutral = mapFactors(factors.NEUTRAL)
  const setupCard = mapStructuredSetup(structured.setup_data)
  const levelsRaw = structured.levels && typeof structured.levels === 'object' ? structured.levels : null
  const levels: AlertLevels | null = levelsRaw ? {
    support: levelsRaw.support ? String(levelsRaw.support) : undefined,
    resistance: levelsRaw.resistance ? String(levelsRaw.resistance) : undefined,
    range: levelsRaw.range ? String(levelsRaw.range) : undefined,
  } : null
  const textLines = Array.isArray(structured.text_lines)
    ? structured.text_lines.map((line: any) => String(line)).filter((line: string) => line.trim())
    : []
  const hiddenCount = Math.max(0, bullish.length - 2) + Math.max(0, bearish.length - 2) + Math.max(0, neutral.length - 3)
  return {
    symbol: String(structured.symbol || alert.symbol || '').trim().toUpperCase(),
    price: structured.price != null ? String(structured.price) : null,
    changePct: structured.change_pct != null && Number.isFinite(Number(structured.change_pct)) ? Number(structured.change_pct) : null,
    priority: structured.priority ? String(structured.priority).toUpperCase() : (alert.priority ? String(alert.priority).toUpperCase() : null),
    score: structured.score != null && Number.isFinite(Number(structured.score)) ? Number(structured.score) : (alert.score != null ? Number(alert.score) : null),
    direction: structured.direction ? String(structured.direction).toUpperCase() : null,
    convictionPct: structured.conviction_pct != null && Number.isFinite(Number(structured.conviction_pct)) ? Number(structured.conviction_pct) : null,
    alignment: structured.alignment ? String(structured.alignment) : null,
    isAnalysis: Boolean(structured.is_analysis),
    setupCard,
    bullish,
    bearish,
    neutral,
    levels,
    cleanedLines: textLines,
    hasMore: hiddenCount > 0,
  }
}

export function parseAlertContent(alert: Record<string, any>): ParsedAlert {
  const structured = parseStructuredPayload(alert)
  if (structured) return structured
  return {
    symbol: String(alert.symbol || '').trim().toUpperCase(),
    price: null,
    changePct: null,
    priority: alert.priority ? String(alert.priority).toUpperCase() : null,
    score: alert.score != null && Number.isFinite(Number(alert.score)) ? Number(alert.score) : null,
    direction: alert.direction ? String(alert.direction).toUpperCase() : null,
    convictionPct: null,
    alignment: null,
    isAnalysis: false,
    setupCard: null,
    bullish: [],
    bearish: [],
    neutral: [],
    levels: null,
    cleanedLines: [],
    hasMore: false,
  }
}

export function compareAlertsByImportance(a: Record<string, any>, b: Record<string, any>): number {
  const parsedA = parseAlertContent(a)
  const parsedB = parseAlertContent(b)
  const pa = PRIORITY_ORDER[String(parsedA.priority || a.priority || '').toUpperCase()] ?? 9
  const pb = PRIORITY_ORDER[String(parsedB.priority || b.priority || '').toUpperCase()] ?? 9
  if (pa !== pb) return pa - pb
  const aa = a.action_required ? 0 : 1
  const ab = b.action_required ? 0 : 1
  if (aa !== ab) return aa - ab
  const sa = Number(parsedA.score ?? a.score ?? 0)
  const sb = Number(parsedB.score ?? b.score ?? 0)
  if (sa !== sb) return sb - sa
  const ratioA = parsedA.setupCard && parsedA.setupCard.conditionsTotal > 0
    ? parsedA.setupCard.conditionsMet / parsedA.setupCard.conditionsTotal
    : -1
  const ratioB = parsedB.setupCard && parsedB.setupCard.conditionsTotal > 0
    ? parsedB.setupCard.conditionsMet / parsedB.setupCard.conditionsTotal
    : -1
  if (ratioA !== ratioB) return ratioB - ratioA
  const ta = Date.parse(String(a.ts || '')) || 0
  const tb = Date.parse(String(b.ts || '')) || 0
  return tb - ta
}

export function compareAlertGroupsByImportance(a: Record<string, any>, b: Record<string, any>): number {
  const pa = PRIORITY_ORDER[String(a.highest_priority || '').toUpperCase()] ?? 9
  const pb = PRIORITY_ORDER[String(b.highest_priority || '').toUpperCase()] ?? 9
  if (pa !== pb) return pa - pb
  const sa = Number(a.latest_score ?? 0)
  const sb = Number(b.latest_score ?? 0)
  if (sa !== sb) return sb - sa
  return String(b.last_ts || '').localeCompare(String(a.last_ts || ''))
}
