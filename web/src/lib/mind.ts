/**
 * The journal, as the bot serves it at GET /mind: one reflection per turn.
 * Nothing here is invented: when the bot cannot be reached the page says so
 * and shows no turns.
 */

import { readApi } from './api'
import { isValidTotals, type Totals } from './ledger'

export type Trigger = 'mention' | 'chart' | 'morning' | 'moon' | 'calendar' | 'task' | 'narrative' | 'article' | 'quote' | 'lore'
export type Tone = 'friendly' | 'neutral' | 'negative' | 'hostile' | 'confused'
export type Outcome = 'posted' | 'dry-run' | 'skipped' | 'held' | 'failed'

export interface ToolCall {
  name: string
  /** One line on what came back, never the raw payload. */
  result: string
}

export interface Reflection {
  id: string
  at: string
  trigger: Trigger
  /** What arrived. Handles are left out on purpose. */
  incoming: string
  tone: Tone
  /** What memory said about the person and the topic, summarised. */
  recalled: string[]
  tools: ToolCall[]
  /** The reasoning, in the account's own words. */
  thinking: string
  /** The reply, chart caption, or task output. */
  said: string
  /** Things it decided against, and why. */
  declined: string[]
  outcome: Outcome
  outcomeNote?: string
}

export interface MindFeed {
  /** `unavailable` when the bot could not be reached; the rest is then empty. */
  source: 'live' | 'unavailable'
  generatedAt: string
  status: {
    mode: 'langgraph' | 'simple'
    dryRun: boolean
    model: string
    queue: { pending: number; done: number; failed: number }
  }
  /** The running token count, when the bot has a ledger; undefined when unknown, never zeros. */
  totals?: Totals
  reflections: Reflection[]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function isTimestamp(value: unknown): value is string {
  return typeof value === 'string' && !Number.isNaN(Date.parse(value))
}

function isValidStatus(value: unknown): value is MindFeed['status'] {
  if (!isRecord(value) || !isRecord(value.queue)) return false
  return (
    (value.mode === 'langgraph' || value.mode === 'simple') &&
    typeof value.dryRun === 'boolean' &&
    typeof value.model === 'string' &&
    isCount(value.queue.pending) &&
    isCount(value.queue.done) &&
    isCount(value.queue.failed)
  )
}
const TRIGGERS: Trigger[] = ['mention', 'chart', 'morning', 'moon', 'calendar', 'task', 'narrative', 'article', 'quote', 'lore']

const TONES: Tone[] = ['friendly', 'neutral', 'negative', 'hostile', 'confused']

const OUTCOMES: Outcome[] = ['posted', 'dry-run', 'skipped', 'held', 'failed']

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((v) => typeof v === 'string')
}

function isValidToolCall(value: unknown): value is ToolCall {
  return isRecord(value) && typeof value.name === 'string' && typeof value.result === 'string'
}

function isValidReflection(value: unknown): value is Reflection {
  if (!isRecord(value)) return false
  return (
    typeof value.id === 'string' &&
    isTimestamp(value.at) &&
    typeof value.trigger === 'string' && (TRIGGERS as string[]).includes(value.trigger) &&
    typeof value.incoming === 'string' &&
    typeof value.tone === 'string' && (TONES as string[]).includes(value.tone) &&
    isStringArray(value.recalled) &&
    Array.isArray(value.tools) && value.tools.every(isValidToolCall) &&
    typeof value.thinking === 'string' &&
    typeof value.said === 'string' &&
    isStringArray(value.declined) &&
    typeof value.outcome === 'string' && (OUTCOMES as string[]).includes(value.outcome) &&
    (value.outcomeNote === undefined || typeof value.outcomeNote === 'string')
  )
}

/** The live feed is GET /mind on the bot. Unreachable, it is empty and says so. */
export async function loadMind(): Promise<MindFeed> {
  const feed = await readApi<MindFeed>('/mind', {
    check: (body) =>
      isRecord(body) &&
      isTimestamp(body.generatedAt) &&
      Array.isArray(body.reflections) &&
      body.reflections.every(isValidReflection) &&
      // One reflection per id, and none dated after the feed that
      // carries it: a repeated id is the same turn shown twice, and a
      // future turn is one the bot has not had yet.
      new Set(body.reflections.map((r) => (r as Reflection).id)).size === body.reflections.length &&
      body.reflections.every((r) => Date.parse((r as Reflection).at) <= Date.parse(body.generatedAt as string)) &&
      isValidStatus(body.status) &&
      (body.totals === undefined || isValidTotals(body.totals)),
  })
  if (!feed) {
    return {
      source: 'unavailable',
      generatedAt: new Date().toISOString(),
      status: { mode: 'langgraph', dryRun: false, model: '—', queue: { pending: 0, done: 0, failed: 0 } },
      reflections: [],
    }
  }
  return { ...feed, source: 'live' }
}

