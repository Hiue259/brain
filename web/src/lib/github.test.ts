import { afterEach, describe, expect, it, vi } from "vitest"
import { listTree } from "./github"

afterEach(() => vi.unstubAllGlobals())

describe("listTree", () => {
  it("lists the paths of a complete tree", async () => {
    vi.stubGlobal("fetch", async () =>
      Response.json({ tree: [{ path: "2026/11/2026-11-11.jsonl", type: "blob", mode: "100644" }], truncated: false }),
    )
    expect(await listTree("tiny-terminal/diary", "receipts", 600)).toEqual({
      status: "ok",
      paths: ["2026/11/2026-11-11.jsonl"],
    })
  })

  it("calls a truncated tree unavailable instead of listing part of it as the whole", async () => {
    vi.stubGlobal("fetch", async () =>
      Response.json({ tree: [{ path: "2026/01/2026-01-01.jsonl", type: "blob", mode: "100644" }], truncated: true }),
    )
    expect(await listTree("tiny-terminal/diary", "receipts", 600)).toEqual({ status: "unavailable" })
  })

  it("calls a malformed tree entry or non-boolean truncated flag unavailable instead of leaking non-string paths", async () => {
    for (const payload of [
      { tree: [{ path: 123, type: "blob", mode: "100644" }], truncated: false },
      { tree: [{ path: "2026/01/2026-01-01.jsonl" }], truncated: false },
      { tree: [{ path: "2026/01/2026-01-01.jsonl", type: "blob" }], truncated: false },
      { tree: [{ path: "2026/01/2026-01-01.jsonl", type: "blob", mode: "100644" }], truncated: 0 },
    ]) {
      vi.stubGlobal("fetch", async () => Response.json(payload))
      expect(await listTree("tiny-terminal/diary", "receipts", 600)).toEqual({ status: "unavailable" })
    }
  })

  it("calls a tree that names one path twice unavailable, not two files", async () => {
    vi.stubGlobal("fetch", async () =>
      Response.json({
        tree: [
          { path: "2026/12/2026-12-12.jsonl", type: "blob", mode: "100644" },
          { path: "2026/12/2026-12-12.jsonl", type: "blob", mode: "100644" },
        ],
        truncated: false,
      }),
    )
    expect(await listTree("tiny-terminal/diary", "receipts", 600)).toEqual({ status: "unavailable" })
  })

  it("lists only files, so a directory or submodule named like one is not read as one", async () => {
    vi.stubGlobal("fetch", async () =>
      Response.json({
        tree: [
          { path: "2026", type: "tree", mode: "040000" },
          { path: "2026/12/2026-12-12.jsonl", type: "tree", mode: "040000" },
          { path: "2026/12/2026-12-11.jsonl", type: "blob", mode: "100644" },
          { path: "2026/12/2026-12-10.jsonl", type: "commit", mode: "160000" },
        ],
        truncated: false,
      }),
    )
    expect(await listTree("tiny-terminal/diary", "receipts", 600)).toEqual({
      status: "ok",
      paths: ["2026/12/2026-12-11.jsonl"],
    })
  })

  it("lists only regular files, so a symlink named like one is not read as one", async () => {
    vi.stubGlobal("fetch", async () =>
      Response.json({
        tree: [
          { path: "2026/12/2026-12-12.jsonl", type: "blob", mode: "120000" },
          { path: "2026/12/2026-12-11.jsonl", type: "blob", mode: "100644" },
          { path: "2026/12/2026-12-10.jsonl", type: "blob", mode: "100755" },
        ],
        truncated: false,
      }),
    )
    expect(await listTree("tiny-terminal/diary", "receipts", 600)).toEqual({
      status: "ok",
      paths: ["2026/12/2026-12-11.jsonl", "2026/12/2026-12-10.jsonl"],
    })
  })
})
