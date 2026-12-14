import { afterEach, describe, expect, it, vi } from "vitest"
import { apiUrl } from "./api"
import { compactTokens, grandTotal, loadLedger, loadTotals } from "./ledger"
import { loadMind } from "./mind"

const saved = { api: process.env.MIND_API_URL, feed: process.env.MIND_FEED_URL }

afterEach(() => {
  vi.unstubAllGlobals()
  process.env.MIND_API_URL = saved.api
  process.env.MIND_FEED_URL = saved.feed
  if (saved.api === undefined) delete process.env.MIND_API_URL
  if (saved.feed === undefined) delete process.env.MIND_FEED_URL
})

function unset() {
  delete process.env.MIND_API_URL
  delete process.env.MIND_FEED_URL
}

describe("token totals when the ledger API is unreachable", () => {
  it("loadTotals reports no totals, never zeros, when MIND_API_URL is unset", async () => {
    unset()
    const result = await loadTotals()
    expect(result.source).toBe("unavailable")
    expect(result.totals).toBeUndefined()
  })

  it("loadTotals reports no totals when the API refuses the connection", async () => {
    process.env.MIND_API_URL = "http://127.0.0.1:9"
    const result = await loadTotals()
    expect(result.source).toBe("unavailable")
    expect(result.totals).toBeUndefined()
  })

  it("loadLedger reports no totals and no rows when unreachable", async () => {
    unset()
    const feed = await loadLedger()
    expect(feed.source).toBe("unavailable")
    expect(feed.totals).toBeUndefined()
    expect(feed.entries).toEqual([])
  })

  it("loadMind reports no totals when unreachable", async () => {
    unset()
    const feed = await loadMind()
    expect(feed.source).toBe("unavailable")
    expect(feed.totals).toBeUndefined()
  })
})

describe("malformed upstream API payloads and blank env fallback", () => {
  it("apiUrl falls back to MIND_FEED_URL when MIND_API_URL is blank", () => {
    process.env.MIND_API_URL = "   "
    process.env.MIND_FEED_URL = "https://bot.example/mind/"
    expect(apiUrl("/ledger?limit=1")).toBe("https://bot.example/ledger?limit=1")
  })

  it("apiUrl rejects non-http(s), malformed, credentialed, or query/fragment bases and strips repeated trailing slashes", () => {
    const badUrls = [
      "file:///etc/passwd",
      "ftp://bot.example",
      "javascript:alert(1)",
      "not a url",
      "https://user:pass@bot.example",
      "https://bot.example/api?token=secret",
      "https://bot.example/api#frag",
    ]
    process.env.MIND_FEED_URL = "https://fallback.example/mind"
    for (const bad of badUrls) {
      process.env.MIND_API_URL = bad
      expect(apiUrl("/ledger?limit=1"), bad).toBeUndefined()
    }

    delete process.env.MIND_API_URL
    for (const bad of [
      ...badUrls,
      "https://user:pass@bot.example/mind",
      "https://bot.example/mind?token=x",
      "https://bot.example/mind#frag",
    ]) {
      process.env.MIND_FEED_URL = bad
      expect(apiUrl("/ledger?limit=1"), bad).toBeUndefined()
    }

    process.env.MIND_API_URL = "https://bot.example///"
    expect(apiUrl("/ledger?limit=1")).toBe("https://bot.example/ledger?limit=1")

    delete process.env.MIND_API_URL
    process.env.MIND_FEED_URL = "https://bot.example/v1/mind///"
    expect(apiUrl("/ledger?limit=1")).toBe("https://bot.example/v1/ledger?limit=1")

    process.env.MIND_FEED_URL = "https://bot.example//mind"
    expect(apiUrl("/ledger?limit=1")).toBe("https://bot.example/ledger?limit=1")

    process.env.MIND_FEED_URL = "https://bot.example/v1//mind///"
    expect(apiUrl("/ledger?limit=1")).toBe("https://bot.example/v1/ledger?limit=1")
  })

  it("loadTotals and loadLedger treat malformed totals shapes as unavailable instead of crashing grandTotal", async () => {
    process.env.MIND_API_URL = "https://bot.example"
    for (const payload of [
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: "not-an-object" },
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: {} },
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1, tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 } } } } },
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1, tokens: null }, brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } } } } },
      // Fractional counts, parts larger than their whole (reasoning is
      // part of output, cached is part of input), and a total that is not
      // input plus output are not real figures.
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1.5, tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 } }, brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } } } } },
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1, tokens: { input: 1, output: 1, reasoning: 2, cached: 0, total: 2 } }, brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } } } } },
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1, tokens: { input: 1, output: 1, reasoning: 0, cached: 2, total: 2 } }, brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } } } } },
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1, tokens: { input: 0.5, output: 1, reasoning: 0, cached: 0, total: 2 } }, brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } } } } },
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1, tokens: { input: 10, output: 5, reasoning: 0, cached: 0, total: 999 } }, brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } } } } },
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1, tokens: { input: 10, output: 5, reasoning: 0, cached: 0, total: 3 } }, brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } } } } },
      // A lane dated after the payload was generated counts a call
      // from the payload's own future.
      { generatedAt: "2026-12-09T00:00:00Z", entries: [], totals: { lanes: { mascot: { calls: 1, tokens: { input: 10, output: 5, reasoning: 0, cached: 0, total: 15 }, first: "2026-12-08T00:00:00Z", last: "2026-12-10T00:00:00Z" }, brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } } } } },
    ]) {
      vi.stubGlobal("fetch", vi.fn(async () => Response.json(payload)))
      const totals = await loadTotals()
      expect(totals.source).toBe("unavailable")
      const ledger = await loadLedger()
      expect(ledger.source).toBe("unavailable")
    }

    const goodTotals = {
      lanes: {
        mascot: { calls: 2, tokens: { input: 10, output: 5, reasoning: 0, cached: 0, total: 15 } },
        brain: { calls: 1, tokens: { input: 3, output: 2, reasoning: 0, cached: 0, total: 5 } },
      },
      sources: {},
    }
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "2026-12-09T00:00:00Z", totals: goodTotals, entries: [] })))
    const ok = await loadTotals()
    expect(ok.source).toBe("live")
    if (ok.source === "live") {
      expect(grandTotal(ok.totals)).toEqual({
        calls: 3,
        tokens: { input: 13, output: 7, reasoning: 0, cached: 0, total: 20 },
      })
    }
  })

  it("loadMind treats payloads missing valid status or queue as unavailable", async () => {
    process.env.MIND_API_URL = "https://bot.example"
    for (const payload of [
      { reflections: [] },
      { reflections: [], status: null },
      { reflections: [], status: { mode: "langgraph", dryRun: false, model: "m" } },
      { reflections: [], status: { mode: "langgraph", dryRun: false, model: "m", queue: { pending: 0, done: 0, failed: 0 } }, totals: "bad" },
      { generatedAt: "2026-12-09T00:00:00Z", reflections: [], status: { mode: "langgraph", dryRun: false, model: "m", queue: { pending: 0.5, done: 0, failed: 0 } } },
      { generatedAt: "2026-12-09T00:00:00Z", reflections: [], status: { mode: "langgraph", dryRun: false, model: "m", queue: { pending: 0, done: 1.5, failed: 0 } } },
      { generatedAt: "2026-12-09T00:00:00Z", reflections: [], status: { mode: "langgraph", dryRun: false, model: "m", queue: { pending: 0, done: 0, failed: 2 ** 53 } } },
      { generatedAt: "not-a-date", reflections: [], status: { mode: "langgraph", dryRun: false, model: "m", queue: { pending: 0, done: 0, failed: 0 } } },
    ]) {
      vi.stubGlobal("fetch", vi.fn(async () => Response.json(payload)))
      const feed = await loadMind()
      expect(feed.source).toBe("unavailable")
    }
  })
  it("loadLedger treats malformed ledger entries as unavailable, loadTotals does not need them", async () => {
    process.env.MIND_API_URL = "https://bot.example"

    const goodEntry = {
      id: "r1",
      at: "2026-12-09T00:00:00Z",
      lane: "mascot",
      source: "reply",
      model: "m",
      tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 },
    }

    const goodTotals = {
      lanes: {
        mascot: { calls: 1, tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 } },
        brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } },
      },
      sources: {},
    }

    for (const entries of [
      [null],
      [{ ...goodEntry, tokens: null }],
      [{ ...goodEntry, lane: "other" }],
      [{ ...goodEntry, tokens: { ...goodEntry.tokens, total: -1 } }],
      [{ ...goodEntry, at: "not-a-date" }],
      ["not-an-entry"],
    ]) {
      vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "2026-12-09T00:00:00Z", totals: goodTotals, entries })))

      const totals = await loadTotals()
      expect(totals.source).toBe("live")

      const ledger = await loadLedger()
      expect(ledger.source).toBe("unavailable")
      expect(ledger.entries).toEqual([])
    }

    // A generatedAt that is not a time is no feed either, like loadMind's.
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "not-a-date", totals: goodTotals, entries: [goodEntry] })))
    expect((await loadLedger()).source).toBe("unavailable")

    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "2026-12-09T00:00:00Z", totals: goodTotals, entries: [goodEntry] })))

    const ok = await loadLedger()
    expect(ok.source).toBe("live")
    expect(ok.entries).toEqual([goodEntry])
  })

  it("loadTotals treats a malformed per-source totals value as unavailable", async () => {
    process.env.MIND_API_URL = "https://bot.example"

    const badSources = {
      lanes: {
        mascot: { calls: 1, tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 } },
        brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } },
      },
      sources: { reply: { calls: "1", tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 } } },
    }

    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "2026-12-09T00:00:00Z", totals: badSources, entries: [] })))

    const totals = await loadTotals()
    expect(totals.source).toBe("unavailable")

    const ledger = await loadLedger()
    expect(ledger.source).toBe("unavailable")

    // first/last name the oldest/newest call counted; words that are not
    // a time would sort as one in countingSince/lastCall.
    for (const bad of [{ first: "whenever" }, { last: "whenever" }]) {
      const totals = {
        lanes: {
          mascot: { calls: 1, tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 }, ...bad },
          brain: { calls: 0, tokens: { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 } },
        },
        sources: {},
      }
      vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "2026-12-09T00:00:00Z", totals, entries: [] })))
      expect((await loadTotals()).source).toBe("unavailable")
      expect((await loadLedger()).source).toBe("unavailable")
    }

    // The oldest call counted cannot sit after the newest, and a lane with
    // no calls counted spent no tokens and has no call to date.
    const zero = { input: 0, output: 0, reasoning: 0, cached: 0, total: 0 }
    for (const mascot of [
      { calls: 2, tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 }, first: "2026-12-10T00:00:00Z", last: "2026-12-09T00:00:00Z" },
      { calls: 0, tokens: { input: 1, output: 1, reasoning: 0, cached: 0, total: 2 } },
      { calls: 0, tokens: zero, first: "2026-12-09T00:00:00Z" },
    ]) {
      const totals = { lanes: { mascot, brain: { calls: 0, tokens: zero } }, sources: {} }
      vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "2026-12-09T00:00:00Z", totals, entries: [] })))
      expect((await loadTotals()).source).toBe("unavailable")
      expect((await loadLedger()).source).toBe("unavailable")
    }
  })

  it("loadMind treats malformed reflections as unavailable", async () => {
    process.env.MIND_API_URL = "https://bot.example"

    const status = { mode: "langgraph", dryRun: false, model: "m", queue: { pending: 0, done: 0, failed: 0 } }

    const goodReflection = {
      id: "r1",
      at: "2026-12-09T00:00:00Z",
      trigger: "mention",
      incoming: "hello",
      tone: "friendly",
      recalled: [],
      tools: [],
      thinking: "thinking",
      said: "hi",
      declined: [],
      outcome: "posted",
    }

    for (const reflections of [
      [null],
      [{ ...goodReflection, trigger: "bogus" }],
      [{ ...goodReflection, tone: "loud" }],
      [{ ...goodReflection, recalled: "not-an-array" }],
      [{ ...goodReflection, tools: [{ name: "t" }] }],
      [{ ...goodReflection, outcome: "maybe" }],
      [{ ...goodReflection, at: "not-a-date" }],
      // The same turn twice, and a turn dated after the feed itself.
      [goodReflection, goodReflection],
      [{ ...goodReflection, at: "2026-12-10T00:00:00Z" }],
    ]) {
      vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "2026-12-09T00:00:00Z", status, reflections })))

      const feed = await loadMind()
      expect(feed.source).toBe("unavailable")
      expect(feed.reflections).toEqual([])
    }

    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ generatedAt: "2026-12-09T00:00:00Z", status, reflections: [goodReflection] })))

    const ok = await loadMind()
    expect(ok.source).toBe("live")
    expect(ok.reflections).toEqual([goodReflection])
  })

  it("compactTokens promotes a count that would round to a thousand of its unit", () => {
    expect(compactTokens(9_999)).toBe("9,999")
    expect(compactTokens(412_000)).toBe("412k")
    expect(compactTokens(999_499)).toBe("999k")
    // 999,500 rounds to 1000k and 999,999,999 to 1000.0M: the next
    // unit up is where those counts belong.
    expect(compactTokens(999_500)).toBe("1.0M")
    expect(compactTokens(999_999)).toBe("1.0M")
    expect(compactTokens(38_900_000)).toBe("38.9M")
    expect(compactTokens(999_949_999)).toBe("999.9M")
    expect(compactTokens(999_950_000)).toBe("1.00B")
    expect(compactTokens(999_999_999)).toBe("1.00B")
    expect(compactTokens(1_200_000_000)).toBe("1.20B")
  })
})

