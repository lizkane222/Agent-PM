import { describe, it, expect } from "vitest";
import { asPrivateResult, createFrameParser, placeResults, readAgentStream } from "../chatStream";
import { mockPrivateResult } from "../../test/handlers/agents";

const f = (name: string, p: unknown) => `\x00${name}:${typeof p === "string" ? p : JSON.stringify(p)}\x00`;

describe("createFrameParser", () => {
  it("separates text from frames in one chunk", () => {
    const p = createFrameParser();
    expect(p.push(`a${f("X", { n: 1 })}b`)).toEqual({ text: "ab", frames: [{ name: "X", payload: '{"n":1}' }] });
  });

  it("holds a frame that is split across chunks, byte for byte", () => {
    const whole = `hi ${f("PRIVATE_RESULT", { s: "tail" })} ho`;
    for (let cut = 1; cut < whole.length; cut++) {
      const p = createFrameParser();
      const a = p.push(whole.slice(0, cut));
      const b = p.push(whole.slice(cut));
      expect(a.text + b.text, `cut ${cut}`).toBe("hi  ho");
      expect([...a.frames, ...b.frames]).toHaveLength(1);
    }
  });

  it("drops an unfinished frame instead of showing it", () => {
    const p = createFrameParser();
    expect(p.push("x \x00PRIVATE_RESULT:{\"email\":\"a@b.co\"")).toEqual({ text: "x ", frames: [] });
  });

  it("drops a frame it does not recognise from the text too (still reported to the caller)", () => {
    const out = createFrameParser().push(`a${f("MYSTERY", "{}")}b`);
    expect(out.text).toBe("ab");
    expect(out.frames[0]!.name).toBe("MYSTERY");
  });

  it("passes plain text through untouched", () => {
    expect(createFrameParser().push("just words — ünïcode")).toEqual({ text: "just words — ünïcode", frames: [] });
  });
});

describe("asPrivateResult", () => {
  it("accepts a full payload and rejects junk", () => {
    expect(asPrivateResult(mockPrivateResult())!.rows).toHaveLength(3);
    expect(asPrivateResult(null)).toBeNull();
    expect(asPrivateResult({ id: 3 })).toBeNull();
    expect(asPrivateResult({ id: "x", columns: "nope" })).toBeNull();
  });
  it("tolerates missing optional fields", () => {
    const r = asPrivateResult({ id: "x", columns: [{ key: "a" }] })!;
    expect(r).toMatchObject({ title: "Results", rows: [], row_count: 0, truncated: false, columns: [{ key: "a", label: "a" }] });
  });
});

describe("placeResults", () => {
  const a = mockPrivateResult({ id: "a", message_id: 2 });
  const b = mockPrivateResult({ id: "b", message_id: null });
  const c = mockPrivateResult({ id: "c", message_id: 99 });
  it("matches by message id, streamed cards stay put, leftovers go to the end, no duplicates", () => {
    const streamed = mockPrivateResult({ id: "s" });
    const out = placeResults([{ id: 1 }, { id: 2 }, { privateResults: [streamed] }], [a, b, c, { ...streamed, message_id: 7 }]);
    expect(out.perMessage.map((m) => m.map((r) => r.id))).toEqual([[], ["a"], ["s"]]);
    expect(out.leftover.map((r) => r.id)).toEqual(["b", "c"]);
  });
});

describe("readAgentStream", () => {
  const enc = new TextEncoder();
  const readerOf = (chunks: string[]) => { let i = 0; return { read: async () => (i < chunks.length ? { done: false, value: enc.encode(chunks[i++]) } : { done: true }) }; };

  it("reports text, usage and cards", async () => {
    const seen: string[] = [];
    let usage = 0;
    const out = await readAgentStream(readerOf(["a", f("PRIVATE_RESULT", mockPrivateResult()), f("TOKEN_USAGE", { input_tokens: 4, output_tokens: 5 }), "b"]), {
      onUpdate: (r) => seen.push(r.content), onUsage: (u) => { usage = u.input_tokens + u.output_tokens; },
    });
    expect(out.content).toBe("ab");
    expect(out.cards).toHaveLength(1);
    expect(usage).toBe(9);
    expect(seen.at(-1)).toBe("ab");
  });

  it("a repeated card id is kept once", async () => {
    const card = mockPrivateResult();
    const out = await readAgentStream(readerOf([f("PRIVATE_RESULT", card), f("PRIVATE_RESULT", card)]), { onUpdate: () => {} });
    expect(out.cards).toHaveLength(1);
  });

  it("surfaces an approval prompt", async () => {
    const ask = { result_id: "r", title: "T", row_count: 2, columns: ["a"] };
    const out = await readAgentStream(readerOf([f("CONFIRMATION_REQUIRED", { private_send: ask })]), { onUpdate: () => {} });
    expect(out.privateSend).toEqual(ask);
  });
});
