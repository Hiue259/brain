/**
 * The home page's data as one snapshot. GitHub Pages serves the page as plain
 * files, so nothing is read at request time: the page renders once at build
 * time from this snapshot (src/lib/load-snapshot.ts) and the browser never
 * fetches it again.
 *
 * A snapshot is public input like everything else the page reads, so
 * checkSnapshot tells a well-formed one from anything else.
 */

import type { Receipts } from './receipts'
import { realDate, STAT_METRICS, type StatSource, type Stats } from './stats'

export type HomeSnapshot = {
  generatedAt: string
  receipts: Receipts
  stats: Stats
}

/** The top-level keys the snapshot must carry, every one an object. */
const KEYS: (keyof HomeSnapshot)[] = ['receipts', 'stats']

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v)
}

const RECEIPT_SOURCES = new Set(['live', 'unavailable'])
const STATS_SOURCES = new Set(['live', 'missing', 'unavailable'])
const STAT_SOURCES = new Set<string>(Object.keys(STAT_METRICS))

function isSafeHttpsUrl(value: unknown): value is string {
  if (typeof value !== 'string') return false
  try {
    const parsed = new URL(value)
    return parsed.protocol === 'https:' && !parsed.username && !parsed.password
  } catch {
    return false
  }
}

function isReceiptEntry(value: unknown): boolean {
  if (!isObject(value)) return false
  // The same shape parseReceipts accepts: seq counts from 1, kind is the
  // dotted word the counter prints, and at is a time. Anything looser
  // lets a snapshot put its own words where the latest receipt reads:
  // an unknown kind and an unparseable time are both printed as-is.
  return (
    typeof value.seq === 'number' &&
    Number.isSafeInteger(value.seq) &&
    value.seq >= 1 &&
    typeof value.kind === 'string' &&
    /^[a-z.-]{1,40}$/.test(value.kind) &&
    typeof value.at === 'string' &&
    !Number.isNaN(Date.parse(value.at)) &&
    (value.url === undefined || isSafeHttpsUrl(value.url))
  )
}

function isGitHubUrl(value: unknown): value is string {
  if (typeof value !== 'string') return false
  try {
    const parsed = new URL(value)
    return (
      parsed.origin === 'https://github.com' &&
      !parsed.username &&
      !parsed.password &&
      parsed.pathname.length > 1
    )
  } catch {
    return false
  }
}

function isTallyEntry(value: unknown): boolean {
  if (!isObject(value)) return false
  return (
    typeof value.kind === 'string' &&
    /^[a-z.-]{1,40}$/.test(value.kind) &&
    typeof value.count === 'number' &&
    Number.isSafeInteger(value.count) &&
    value.count >= 1
  )
}

function isWindow(value: unknown): boolean {
  if (value === undefined) return true
  if (!isObject(value)) return false
  return (
    typeof value.from === 'string' &&
    !Number.isNaN(Date.parse(value.from)) &&
    typeof value.count === 'number' &&
    Number.isSafeInteger(value.count) &&
    value.count >= 1 &&
    typeof value.complete === 'boolean'
  )
}

function isStatEntry(value: unknown): boolean {
  if (!isObject(value) || typeof value.source !== 'string' || !STAT_SOURCES.has(value.source)) {
    return false
  }
  const allowedMetrics: readonly string[] = STAT_METRICS[value.source as StatSource]
  return (
    typeof value.metric === 'string' &&
    allowedMetrics.includes(value.metric) &&
    typeof value.value === 'number' &&
    Number.isSafeInteger(value.value) &&
    value.value >= 0
  )
}

/** A live snapshot's figures must agree with each other: the chain head is
 * the highest seq (head 0 is unstamped, assemble derives it), the tally rows
  * add up to the window's count, and a complete window covers the whole chain.
  * A live snapshot with no window must carry no tally or latest entries, unless head is 0. */
function isConsistentReceipts(receipts: Record<string, unknown>): boolean {
    const latest = receipts.latest as Array<{ seq: number; kind: string }>
    const tally = receipts.tally as Array<{ kind: string; count: number }>
    // assemble reads one receipt per seq and tallies one row per kind, so a
    // repeated seq or kind is a snapshot it never produced: the page would
    // list the same receipt twice and split one kind over two tally rows.
    if (new Set(latest.map((entry) => entry.seq)).size !== latest.length) return false
    // assemble sorts the latest newest first, and the counter prints
    // latest[0] as the newest receipt: an ascending list is a snapshot it
    // never produced, and would call an older receipt the latest.
    if (latest.some((entry, i) => i > 0 && entry.seq > latest[i - 1].seq)) return false
    if (new Set(tally.map((row) => row.kind)).size !== tally.length) return false
    // An unavailable chain carries nothing: loadReceipts answers it with no
    // head, no latest and no tally, and the X section lists latest X acts
    // without asking the source, so entries riding on an unavailable
    // snapshot would print as my latest acts while the counter says the
    // receipts could not be read.
    if (receipts.source !== 'live') {
      return receipts.head === undefined && latest.length === 0 && tally.length === 0 && receipts.window === undefined
    }
    const head = receipts.head as number
    if (head > 0 && latest.some((entry) => entry.seq > head)) return false
    const window = receipts.window as { count: number; complete: boolean } | undefined
    if (window === undefined) return head === 0 || tally.length === 0 && latest.length === 0
    // The window counts receipts read from the chain, so it cannot hold
    // more of them than the chain's head seq: the counter would print a
    // head of 3 over a tally of the last 11. Head 0 is unstamped (above),
    // so only a stamped head bounds the window.
    if (head > 0 && window.count > head) return false
    // The latest list is cut from the same receipts the window counted
    // (assemble slices it out of them), so it cannot list more of them
    // than the window holds: the page would show two newest receipts
    // over a tally of one.
    if (latest.length > window.count) return false
    // The tally counts those same receipts by kind, so the latest cannot
    // list more of a kind than its tally row holds (or a kind with no row
    // at all): the page would show two replies over a tally of two posts.
    const tallied = new Map(tally.map((row) => [row.kind, row.count]))
    const listed = new Map<string, number>()
    for (const entry of latest) listed.set(entry.kind, (listed.get(entry.kind) ?? 0) + 1)
    if ([...listed].some(([kind, count]) => count > (tallied.get(kind) ?? 0))) return false
    if (tally.reduce((sum, row) => sum + row.count, 0) !== window.count) return false
    if (window.complete && window.count !== head) return false
    // A complete window read every seq from 1 to the head, and assemble
    // cuts the latest from those receipts newest first, so the latest
    // runs down from the head with no gap: a complete snapshot whose
    // latest starts below the head, or skips a seq, would print an older
    // receipt as the latest thing I did under "all of them".
    if (window.complete && window.count > 0 && latest.length === 0) return false
    if (window.complete && latest.some((entry, i) => entry.seq !== head - i)) return false
    return true
}

/** The snapshot if it has the expected shape, otherwise undefined. */
export function checkSnapshot(body: unknown): HomeSnapshot | undefined {
  if (!isObject(body) || typeof body.generatedAt !== 'string' || Number.isNaN(Date.parse(body.generatedAt))) {
    return undefined
  }
  for (const key of KEYS) {
    if (!isObject(body[key])) return undefined
  }
  const receipts = body.receipts as Record<string, unknown>
  if (
    typeof receipts.source !== 'string' ||
    !RECEIPT_SOURCES.has(receipts.source) ||
    !isGitHubUrl(receipts.url) ||
    !Array.isArray(receipts.latest) ||
    !receipts.latest.every(isReceiptEntry) ||
    !Array.isArray(receipts.tally) ||
    !receipts.tally.every(isTallyEntry) ||
    !isWindow(receipts.window)
  ) {
    return undefined
  }
  if (
    receipts.source === 'live' &&
    (typeof receipts.head !== 'number' || !Number.isSafeInteger(receipts.head) || receipts.head < 0)
  ) {
    return undefined
  }
    if (!isConsistentReceipts(receipts)) {
          return undefined
    }
  const stats = body.stats as Record<string, unknown>
  if (typeof stats.source !== 'string' || !STATS_SOURCES.has(stats.source) || !isGitHubUrl(stats.url)) {
    return undefined
  }
  if (
    stats.source === 'live' &&
    (!realDate(stats.date) ||
      // parseStats refuses a future-dated snapshot (the date is the UTC
      // day the numbers were read), and the page prints it as "as of":
      // a snapshot carrying one is not one it produced.
      stats.date > new Date().toISOString().slice(0, 10) ||
      !Array.isArray(stats.stats) ||
      !stats.stats.every(isStatEntry) ||
      // parseStats reads each source's metric once, so a repeated
      // source-and-metric row is not a snapshot it produced: the page
      // would show whichever of the two values it happened to find first.
      new Set((stats.stats as Array<{ source: string; metric: string }>).map((stat) => `${stat.source}:${stat.metric}`))
        .size !== stats.stats.length)
  ) {
    return undefined
  }
  return body as HomeSnapshot
}
