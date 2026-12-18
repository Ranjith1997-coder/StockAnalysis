export type AlertStance = 'BULLISH' | 'BEARISH' | 'NEUTRAL'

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
  rawBody: string
  hasMore: boolean
}

export const PRIORITY_ORDER: Record<string, number> = {
  CRITICAL: 0,
  HIGH: 1,
  MEDIUM: 2,
  LOW: 3,
  INFO: 4,
}

const HEADER_RE = /\[(CRITICAL|HIGH|MEDIUM|LOW|INFO)\]\s*([A-Z0-9&._-]+):\s*([\d,]+(?:\.\d+)?)\s*(?:🟢|🔴|⚪)?\s*\(([+-]?\d+(?:\.\d+)?)%\)/i
const SCORE_RE = /^Score:\s*([+-]?\d+(?:\.\d+)?)\s*\|\s*(BULLISH|BEARISH|NEUTRAL)\s*\(([\d.]+)%\)/i
const ALIGN_RE = /^Alignment:\s*(.+)$/i
const SECTION_RE = /^(BULLISH|BEARISH|NEUTRAL):?$/i
const LEVEL_RANGE_RE = /Range\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*[-–]\s*([0-9]+(?:\.[0-9]+)?)/i
const LEVEL_S_RE = /\bS\s*=\s*([0-9]+(?:\.[0-9]+)?)/i
const LEVEL_R_RE = /\bR\s*=\s*([0-9]+(?:\.[0-9]+)?)/i

function normSpace(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

function stripLeadingDecor(value: string): string {
  return value.replace(/^[^\p{L}\p{N}\[(]+/u, '').trim()
}

function cleanLine(value: string): string {
  return stripLeadingDecor(value).replace(/^[-–—•*]+\s*/, '').trim()
}

function fmtLevel(raw: string): string {
  const num = Number(raw)
  if (!Number.isFinite(num)) return raw
  return num.toLocaleString('en-IN', { maximumFractionDigits: 2 })
}

function parseLevels(valueRaw: string): AlertLevels | null {
  const range = valueRaw.match(LEVEL_RANGE_RE)
  const support = valueRaw.match(LEVEL_S_RE)
  const resistance = valueRaw.match(LEVEL_R_RE)
  if (!range && !support && !resistance) return null
  return {
    range: range ? `${fmtLevel(range[1])}–${fmtLevel(range[2])}` : undefined,
    support: support ? fmtLevel(support[1]) : undefined,
    resistance: resistance ? fmtLevel(resistance[1]) : undefined,
  }
}

function makeFactor(labelRaw: string, valueRaw: string): AlertFactor | null {
  const label = normSpace(stripLeadingDecor(labelRaw))
  if (!label) return null
  let value = normSpace(valueRaw)
  let badge: string | undefined
  const bracket = value.match(/^(.*?)\s*\[([^\]]+)\]\s*$/)
  if (bracket) {
    value = bracket[1].trim()
    badge = normSpace(bracket[2])
  }
  const paren = value.match(/^(.*?)\s*\(([A-Z][A-Z0-9_ /-]{1,29})\)\s*$/)
  if (!badge && paren && !/[0-9%]/.test(paren[2])) {
    value = paren[1].trim()
    badge = normSpace(paren[2])
  }
  let detail: string | undefined
  const split = value.match(/^(.+?)\s+[-–—]\s+(.+)$/)
  if (split) {
    value = split[1].trim()
    detail = split[2].trim()
  }
  return {
    label,
    value,
    badge,
    detail: detail || undefined,
  }
}

function appendDetail(factor: AlertFactor | null, text: string): void {
  if (!factor) return
  const clean = normSpace(cleanLine(text))
  if (!clean) return
  factor.detail = factor.detail ? `${factor.detail} · ${clean}` : clean
}

function toNumber(raw: string | undefined): number | undefined {
  if (!raw) return undefined
  const num = Number(raw.replace(/,/g, ''))
  return Number.isFinite(num) ? num : undefined
}

function parseSetupCard(lines: string[], rawBody: string, header: RegExpMatchArray | null,
                        alertSetup: string): AlertSetup | null {
  let kindLabel: string | null = null
  let setupTitle: string | null = null
  let conditionsMet: number | null = null
  let conditionsTotal: number | null = null
  for (const line of lines) {
    const clean = cleanLine(line)
    if (!clean) continue
    const m = clean.match(/^(RANGE PREMIUM|GAMMA TRAP|SKEW FADE)\s*[—–-]+\s*(.+?)\s*\[(\d+)\s*\/\s*(\d+)\]/i)
    if (m) {
      kindLabel = m[1].toUpperCase()
      setupTitle = normSpace(m[2])
      conditionsMet = Number(m[3])
      conditionsTotal = Number(m[4])
      break
    }
  }
  if (!kindLabel) return null
  const type = kindLabel === 'RANGE PREMIUM'
    ? 'RANGE_BOUND_SETUP'
    : kindLabel === 'GAMMA TRAP'
      ? 'GAMMA_TRAP'
      : 'SKEW_FADE_SETUP'
  const conditions: AlertCondition[] = []
  let floor: number | undefined
  let ceiling: number | undefined
  let widthPct: number | undefined
  let direction: string | null = null
  let tradeLine: string | null = null
  let mode: string | null = null
  for (const rawLine of lines) {
    const trimmed = rawLine.trim()
    if (!trimmed) continue
    const mark = /^✅/.test(trimmed) ? true : /^❌/.test(trimmed) ? false : null
    if (mark !== null) {
      const text = trimmed.replace(/^(✅|❌)\s*/, '')
      const split = text.match(/^(.+?)\s+[—–-]\s+(.+)$/)
      const label = normSpace(cleanLine(split ? split[1] : text))
      const metric = split ? normSpace(cleanLine(split[2])) : undefined
      if (label) conditions.push({ label, metric, passed: mark })
      continue
    }
    const clean = cleanLine(trimmed)
    if (/^Box:/i.test(clean)) {
      const nums = [...clean.matchAll(/[0-9][0-9,]*(?:\.[0-9]+)?/g)].map((m) => toNumber(m[0])).filter((v): v is number => v !== undefined)
      if (nums.length >= 2) {
        floor = nums[0]
        ceiling = nums[1]
      } else if (nums.length === 1) {
        floor = nums[0]
      }
      const w = clean.match(/\(([\d.]+)%\s*wide\)/i)
      if (w) widthPct = Number(w[1])
      continue
    }
    if (/^(?:Put\s+)?Floor:/i.test(clean)) {
      const nums = [...clean.matchAll(/[0-9][0-9,]*(?:\.[0-9]+)?/g)].map((m) => toNumber(m[0])).filter((v): v is number => v !== undefined)
      if (nums.length) floor = nums[0]
      continue
    }
    if (/^(?:Call\s+)?Ceiling:/i.test(clean)) {
      const nums = [...clean.matchAll(/[0-9][0-9,]*(?:\.[0-9]+)?/g)].map((m) => toNumber(m[0])).filter((v): v is number => v !== undefined)
      if (nums.length) ceiling = nums[0]
      continue
    }
    const dirMatch = clean.match(/^Direction:\s*(.+)$/i)
    if (dirMatch) {
      const found = cleanLine(dirMatch[1]).match(/\b(BULLISH|BEARISH)\b/i)
      if (found) direction = found[1].toUpperCase()
      continue
    }
    const tradeMatch = clean.match(/^Trade:\s*(.+)$/i)
    if (tradeMatch) {
      tradeLine = normSpace(cleanLine(tradeMatch[1]))
      continue
    }
    const modeMatch = clean.match(/^Mode:\s*(.+)$/i)
    if (modeMatch) {
      mode = normSpace(modeMatch[1]).replace(/\s+/g, ' ')
    }
  }
  const headerPrice = header ? toNumber(header[3]) : undefined
  const maxPainMatch = rawBody.match(/([0-9]+(?:\.[0-9]+)?)%\s+(above|below)\s+max pain\s+([0-9,]+(?:\.[0-9]+)?)/i)
  const maxPain = maxPainMatch ? toNumber(maxPainMatch[3]) : undefined
  const maxPainDevPct = maxPainMatch
    ? (maxPainMatch[2].toLowerCase() === 'below' ? -1 : 1) * Number(maxPainMatch[1])
    : undefined
  const box: AlertBox | undefined = (floor !== undefined || ceiling !== undefined || headerPrice !== undefined)
    ? { floor, ceiling, widthPct, spot: headerPrice, maxPain, maxPainDevPct }
    : undefined
  if (!direction && type === 'SKEW_FADE_SETUP') {
    const found = (setupTitle || '').match(/\b(BULLISH|BEARISH)\b/i)
      || (tradeLine || '').match(/\b(BULLISH|BEARISH)\b/i)
    if (found) direction = found[1].toUpperCase()
  }
  const total = conditionsTotal ?? conditions.length
  const met = conditionsMet ?? conditions.filter((c) => c.passed).length
  return {
    type,
    title: `${kindLabel} — ${setupTitle || alertSetup}`,
    conditionsMet: met,
    conditionsTotal: total,
    conditions,
    box: type === 'RANGE_BOUND_SETUP' ? box : undefined,
    direction,
    tradeLine,
    mode,
  }
}

function finalizeFactor(factor: AlertFactor): AlertFactor {
  const detail = factor.detail ? normSpace(factor.detail) : undefined
  return {
    label: factor.label,
    value: normSpace(factor.value).slice(0, 120),
    badge: factor.badge,
    detail: detail ? (detail.length > 260 ? `${detail.slice(0, 257)}…` : detail) : undefined,
  }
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
    rawBody: '',
    hasMore: hiddenCount > 0,
  }
}

export function parseAlertContent(alert: Record<string, any>): ParsedAlert {
  const structured = parseStructuredPayload(alert)
  if (structured) return structured
  const title = String(alert.title || '')
  const rawBody = String(alert.body_text || '')
  const payloadMeta = (alert.payload && typeof alert.payload === 'object' && alert.payload.meta) || {}
  const lines = rawBody.replace(/\r\n/g, '\n').split('\n')
  const headerSource = title || lines[0] || ''
  const header = headerSource.match(HEADER_RE)
  const titlePriority = header?.[1]?.toUpperCase() || null
  const symbol = String(
    alert.symbol || header?.[2] || (title.match(/\[[A-Z]+\]\s*([A-Z0-9&._-]+):/)?.[1] ?? '')
  ).trim().toUpperCase()
  const price = header?.[3] ? String(Number(header[3].replace(/,/g, '')).toLocaleString('en-IN', { maximumFractionDigits: 2 })) : null
  const changePct = header?.[4] != null ? Number(header[4]) : null

  let score: number | null = null
  let direction: string | null = null
  let convictionPct: number | null = null
  let alignment: string | null = null
  let sawScoreLine = false
  let currentStance: AlertStance | null = null
  let lastFactor: AlertFactor | null = null
  const bullish: AlertFactor[] = []
  const bearish: AlertFactor[] = []
  const neutral: AlertFactor[] = []
  const cleanedLines: string[] = []
  let levels: AlertLevels | null = null
  let sawSection = false

  const titleNorm = cleanLine(title)
  const buckets: Record<AlertStance, AlertFactor[]> = { BULLISH: bullish, BEARISH: bearish, NEUTRAL: neutral }

  for (const rawLine of lines) {
    const indent = (rawLine.match(/^\s*/)?.[0].length) ?? 0
    const trimmed = rawLine.trim()
    if (!trimmed) continue
    const stripped = cleanLine(trimmed)
    if (!stripped) continue

    const headerMatch = trimmed.match(HEADER_RE)
    if (headerMatch) continue
    if (titleNorm && (stripped === titleNorm || rawLine.trim() === title.trim())) continue

    const scoreMatch = stripped.match(SCORE_RE)
    if (scoreMatch) {
      score = Number(scoreMatch[1])
      direction = scoreMatch[2].toUpperCase()
      convictionPct = Number(scoreMatch[3])
      sawScoreLine = true
      lastFactor = null
      continue
    }
    const alignMatch = stripped.match(ALIGN_RE)
    if (alignMatch) {
      alignment = normSpace(alignMatch[1])
      lastFactor = null
      continue
    }
    const sectionMatch = stripped.match(SECTION_RE)
    if (sectionMatch) {
      currentStance = sectionMatch[1].toUpperCase() as AlertStance
      sawSection = true
      lastFactor = null
      continue
    }

    if (currentStance) {
      if (indent >= 4 && lastFactor) {
        appendDetail(lastFactor, trimmed)
        continue
      }
      const factorMatch = stripped.match(/^([^:]+):\s*(.*)$/)
      if (factorMatch) {
        const label = factorMatch[1]
        const value = factorMatch[2]
        if (/^OI\s*S\/R$/i.test(normSpace(label))) {
          const parsedLevels = parseLevels(value)
          if (parsedLevels) {
            levels = parsedLevels
            lastFactor = null
            continue
          }
        }
        const factor = makeFactor(label, value)
        if (factor) {
          buckets[currentStance].push(factor)
          lastFactor = factor
        }
        continue
      }
      if (indent <= 3) {
        const withBadge = stripped.match(/^(.+?)\s*\[([^\]]+)\]\s*(.*)$/)
        if (withBadge) {
          const rest = normSpace(withBadge[3])
          const split = rest.match(/^(.+?)\s+[-–—]\s+(.+)$/)
          const factor: AlertFactor = {
            label: normSpace(withBadge[1]),
            value: split ? split[1].trim() : rest,
            badge: normSpace(withBadge[2]),
            detail: split?.[2]?.trim(),
          }
          if (factor.label) {
            buckets[currentStance].push(factor)
            lastFactor = factor
            continue
          }
        }
        const metric = stripped.match(/^(.+?)\s+([A-Za-z_][\w\s/-]*=.*)$/)
        if (metric) {
          const factor = makeFactor(metric[1], metric[2])
          if (factor) {
            buckets[currentStance].push(factor)
            lastFactor = factor
            continue
          }
        }
      }
      if (lastFactor) {
        appendDetail(lastFactor, trimmed)
        continue
      }
    }

    if (!sawSection) {
      cleanedLines.push(cleanLine(trimmed))
    }
  }

  const finalize = (items: AlertFactor[]) => items.map(finalizeFactor).filter((f) => f.value || f.detail)
  const bullishOut = finalize(bullish)
  const bearishOut = finalize(bearish)
  const neutralOut = finalize(neutral)
  const isAnalysis = sawSection && (bullishOut.length + bearishOut.length + neutralOut.length > 0 || levels !== null)

  if (!isAnalysis) {
    cleanedLines.length = 0
    for (const line of lines) {
      const trimmed = line.trim()
      if (!trimmed) continue
      if (titleNorm && cleanLine(trimmed) === titleNorm) continue
      if (/^[➖—=_*~-]{3,}$/.test(trimmed)) continue
      const headerMatch = trimmed.match(HEADER_RE)
      if (headerMatch) continue
      const clean = cleanLine(trimmed)
      if (clean) cleanedLines.push(clean)
    }
  }

  if (!sawScoreLine) {
    if (alert.score != null && Number.isFinite(Number(alert.score))) score = Number(alert.score)
    if (!direction && alert.direction) direction = String(alert.direction).toUpperCase()
    if (!direction && payloadMeta.direction) direction = String(payloadMeta.direction).toUpperCase()
  }
  if (score == null && payloadMeta.score != null && Number.isFinite(Number(payloadMeta.score))) score = Number(payloadMeta.score)

  const setupCard = parseSetupCard(
    lines,
    rawBody,
    header,
    String(alert.setup || payloadMeta.setup || ''),
  )

  const hiddenCount =
    Math.max(0, bullishOut.length - 2) + Math.max(0, bearishOut.length - 2) + Math.max(0, neutralOut.length - 3)
  return {
    symbol,
    price,
    changePct,
    priority: titlePriority || (alert.priority ? String(alert.priority).toUpperCase() : null),
    score,
    direction,
    convictionPct,
    alignment,
    isAnalysis,
    setupCard,
    bullish: bullishOut,
    bearish: bearishOut,
    neutral: neutralOut,
    levels,
    cleanedLines,
    rawBody,
    hasMore: hiddenCount > 0,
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
