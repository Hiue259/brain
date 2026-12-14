/**
 * The inference ledger: one row per model call, and the running token count.
 *
 * Served at GET /ledger by Teeny's previous runtime (MIND_API_URL), which no
 * longer runs; the current spine serves no such API. Each row is what
 * the model was shown short of the system prompt, what it reasoned, what came
 * back, and what it cost. The prompt is committed to by digest and never
 * served. Nothing here is invented: when the bot cannot be reached there are
 * no totals at all (never zeros) and the page says so or leaves the widget out.
 */

import { readApi } from './api'

/** Who spent the tokens. */
export type Lane = 'mascot' | 'brain'

export interface Tokens {
  input: number
  output: number
  /** Output tokens the provider reported as reasoning. Part of `output`. */
  reasoning: number
  /** Input tokens served from cache. Part of `input`. */
  cached: number
  total: number
}

export interface LedgerMessage {
  role: 'user' | 'assistant' | 'tool'
  tool?: string
  text: string
}

export interface Inference {
  id: string
  at: string
  lane: Lane
  /** A surface on the mascot's lane (`reply`, `chart`, `judge`...), an agent id on the brain's. */
  source: string
  /** The brain's own word for the call. */
  kind?: string
  model: string
  input?: LedgerMessage[]
  reasoning?: string
  output?: string
  tokens: Tokens
  responseId?: string
  digest?: string
  promptDigest?: string
  durationMs?: number
}

export interface LaneTotals {
  calls: number
  tokens: Tokens
  first?: string
  last?: string
}

export interface Totals {
  lanes: Record<Lane, LaneTotals>
  sources: Record<string, LaneTotals>
}

export interface LedgerFeed {
  /** `unavailable` when the bot could not be reached: no totals, no rows. */
  source: 'live' | 'unavailable'
  generatedAt: string
  /** Undefined when unavailable: an unknown count is not a count of zero. */
  totals?: Totals
  entries: Inference[]
}

/**
 * The two lanes the bot keeps: `mascot` is the account itself -- every reply,
 * chart, morning post, judge and critic call -- and `brain` is the
 * brain's own agents and scheduled playbooks. The
 * counter shows them as one figure; the ledger tells them apart by source.
 */
export const LANE_META: Record<Lane, { name: string; blurb: string }> = {
  mascot: { name: 'the account', blurb: 'replies, charts, the morning post, the judge and the critic' },
  brain: { name: 'the brain', blurb: 'the agents behind the playbooks and the scheduled jobs' },
}

export const LANES: Lane[] = ['mascot', 'brain']

export function zeroTokens(): Tokens {
  return { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 }
}

/** Every token in every lane, as one figure. */
export function grandTotal(totals: Totals): { calls: number; tokens: Tokens } {
  const calls = LANES.reduce((sum, lane) => sum + totals.lanes[lane].calls, 0)
  const tokens = LANES.reduce<Tokens>(
    (sum, lane) => {
      const t = totals.lanes[lane].tokens
      return {
        input: sum.input + t.input,
        output: sum.output + t.output,
        reasoning: sum.reasoning + t.reasoning,
        cached: sum.cached + t.cached,
        total: sum.total + t.total,
      }
    },
    zeroTokens(),
  )
  return { calls, tokens }
}

/** The oldest call counted, across lanes; undefined until there is one. */
export function countingSince(totals: Totals): string | undefined {
  return LANES.map((lane) => totals.lanes[lane].first)
    .filter((v): v is string => Boolean(v))
    .sort()[0]
}

/** The newest call counted, across lanes. */
export function lastCall(totals: Totals): string | undefined {
  return LANES.map((lane) => totals.lanes[lane].last)
    .filter((v): v is string => Boolean(v))
    .sort()
    .reverse()[0]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isNonNegativeNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

function isTimestamp(value: unknown): value is string {
  return typeof value === 'string' && !Number.isNaN(Date.parse(value))
}

/** Token and call counts are whole numbers; a fractional count is a malformed payload, not a figure to show. */
function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function isValidTokens(value: unknown): value is Tokens {
  if (!isRecord(value)) return false
  return (
    isCount(value.input) &&
    isCount(value.output) &&
    isCount(value.reasoning) &&
    isCount(value.cached) &&
    isCount(value.total) &&
    // Reasoning is part of output and cached is part of input (see Tokens):
    // a part larger than its whole cannot be shown as a real count. Nor can
    // a total that is not input plus output: the counter would show a figure
    // its own breakdown does not add up to.
    value.reasoning <= value.output &&
    value.cached <= value.input &&
    value.total === value.input + value.output
  )
}

function isValidLaneTotals(value: unknown, generatedAt?: string): value is LaneTotals {
  if (!isRecord(value)) return false
  if (
    !isCount(value.calls) ||
    !isValidTokens(value.tokens) ||
    !(value.first === undefined || isTimestamp(value.first)) ||
    !(value.last === undefined || isTimestamp(value.last))
  ) {
    return false
  }
  // first/last name the oldest/newest call counted: no calls counted means
  // no tokens spent and no call to date, and the oldest cannot sit after
  // the newest. Either shape is a malformed payload, not a figure to show.
  if (value.calls === 0) return value.tokens.total === 0 && value.first === undefined && value.last === undefined
  if (value.first !== undefined && value.last !== undefined && Date.parse(value.first) > Date.parse(value.last)) return false
  // A call counted in this payload cannot be dated after the payload
  // itself was generated.
  return generatedAt === undefined || [value.first, value.last].every((at) => at === undefined || Date.parse(at) <= Date.parse(generatedAt))
}

function isValidInference(value: unknown): value is Inference {
  if (!isRecord(value)) return false
  return (
    typeof value.id === 'string' &&
    isTimestamp(value.at) &&
    (value.lane === 'mascot' || value.lane === 'brain') &&
    typeof value.source === 'string' &&
    typeof value.model === 'string' &&
    isValidTokens(value.tokens) &&
    (value.kind === undefined || typeof value.kind === 'string') &&
    (value.input === undefined || (Array.isArray(value.input) && value.input.every((m) => isRecord(m) && typeof m.text === 'string' && (m.role === 'user' || m.role === 'assistant' || m.role === 'tool') && (m.tool === undefined || typeof m.tool === 'string')))) &&
    (value.reasoning === undefined || typeof value.reasoning === 'string') &&
    (value.output === undefined || typeof value.output === 'string') &&
    (value.responseId === undefined || typeof value.responseId === 'string') &&
    (value.digest === undefined || typeof value.digest === 'string') &&
    (value.promptDigest === undefined || typeof value.promptDigest === 'string') &&
    (value.durationMs === undefined || isNonNegativeNumber(value.durationMs))
  )
}

export function isValidTotals(value: unknown, generatedAt?: string): value is Totals {
  if (!isRecord(value) || !isRecord(value.lanes)) return false
  if (value.sources !== undefined && (!isRecord(value.sources) || !Object.values(value.sources).every((lane) => isValidLaneTotals(lane, generatedAt)))) return false
  return LANES.every((lane) => Object.hasOwn(value.lanes as Record<string, unknown>, lane) && isValidLaneTotals((value.lanes as Record<string, unknown>)[lane], generatedAt))
}

/** The live ledger is GET /ledger on the bot. Unreachable, it is empty and says so. */
export async function loadLedger(options: { limit?: number; lane?: Lane } = {}): Promise<LedgerFeed> {
  const query = new URLSearchParams({ limit: String(options.limit ?? 60) })
  if (options.lane) query.set('lane', options.lane)
  const feed = await readApi<LedgerFeed>(`/ledger?${query}`, {
    check: (body) => isRecord(body) && isTimestamp(body.generatedAt) && Array.isArray(body.entries) && body.entries.every(isValidInference) && isValidTotals(body.totals, body.generatedAt as string),
  })
  if (!feed) return { source: 'unavailable', generatedAt: new Date().toISOString(), entries: [] }
  return { ...feed, source: 'live' }
}

export type TotalsReading = { source: 'live'; totals: Totals } | { source: 'unavailable'; totals?: undefined }

/** The totals alone, never cached: what the counter polls. Unreachable, there is no figure at all. */
export async function loadTotals(): Promise<TotalsReading> {
  const feed = await readApi<LedgerFeed>('/ledger?limit=1', {
    revalidate: 0,
    check: (body) => isRecord(body) && isValidTotals(body.totals, isTimestamp(body.generatedAt) ? body.generatedAt : undefined),
  })
  return feed?.totals ? { source: 'live', totals: feed.totals } : { source: 'unavailable' }
}

export function formatTokens(n: number): string {
  return new Intl.NumberFormat('en-US').format(Math.round(n))
}

/** 1.2M, 38.9M, 412k: for a place where the full number would not fit. */
export function compactTokens(n: number): string {
  // A count just under a unit can round up to a thousand of the unit
  // below it (999,999 is 1000k, 999,999,999 is 1000.0M): promote those
  // to the next unit, where they read as 1.0M and 1.00B.
  if (n >= 999_950_000) return `${(n / 1_000_000_000).toFixed(2)}B`
  if (n >= 999_500) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 10_000) return `${Math.round(n / 1_000)}k`
  return formatTokens(n)
}
