/**
 * Frames in the /agents/sessions/send/ stream.
 *
 * The stream is plain text with out-of-band frames written as `\x00NAME:<json>\x00`
 * (TOKEN_USAGE, PRIVATE_RESULT, CONFIRMATION_REQUIRED). A network chunk can end in the middle of a
 * frame, so the parser buffers across chunks. Two rules matter for privacy:
 *  - a frame, known or not, is never shown as text, and
 *  - a frame that never finishes is dropped, not flushed as text.
 */
import type { PrivateResult, PrivateSendRequest } from "../types/agents";

export interface StreamFrame {
  name: string;
  payload: string;
}

/** A frame carrying a gated tool's approval prompt. */
export interface ConfirmationFrame {
  tool?: string;
  private_send?: PrivateSendRequest;
}

const NUL = "\x00";
/** Past this a half-received frame is abandoned (it cannot be a real one). */
const MAX_HELD_CHARS = 8_000_000;

export function createFrameParser() {
  let held = "";
  return {
    push(chunk: string): { text: string; frames: StreamFrame[] } {
      let buf = held + chunk;
      held = "";
      let text = "";
      const frames: StreamFrame[] = [];
      for (;;) {
        const open = buf.indexOf(NUL);
        if (open < 0) { text += buf; break; }
        text += buf.slice(0, open);
        const close = buf.indexOf(NUL, open + 1);
        if (close < 0) {
          held = buf.length - open > MAX_HELD_CHARS ? "" : buf.slice(open);
          break;
        }
        const raw = buf.slice(open + 1, close);
        const colon = raw.indexOf(":");
        if (colon > 0) frames.push({ name: raw.slice(0, colon), payload: raw.slice(colon + 1) });
        buf = buf.slice(close + 1);
      }
      return { text, frames };
    },
  };
}

export function parseFrame<T>(frame: StreamFrame): T | null {
  try { return JSON.parse(frame.payload) as T; } catch { return null; }
}

/** A well-formed PRIVATE_RESULT payload, or null. Rows are only ever read as data. */
export function asPrivateResult(v: unknown): PrivateResult | null {
  const r = v as Partial<PrivateResult> | null;
  if (!r || typeof r !== "object" || typeof r.id !== "string" || !Array.isArray(r.columns)) return null;
  return {
    id: r.id,
    title: typeof r.title === "string" ? r.title : "Results",
    source_tool: typeof r.source_tool === "string" ? r.source_tool : "",
    columns: r.columns.filter((c) => c && typeof c.key === "string").map((c) => ({ key: c.key, label: String(c.label ?? c.key) })),
    rows: Array.isArray(r.rows) ? r.rows : [],
    row_count: typeof r.row_count === "number" ? r.row_count : (Array.isArray(r.rows) ? r.rows.length : 0),
    truncated: !!r.truncated,
    created_at: typeof r.created_at === "string" ? r.created_at : "",
    expires_at: typeof r.expires_at === "string" ? r.expires_at : "",
    message_id: r.message_id ?? null,
  };
}

/**
 * Which cards belong under which message. Streamed cards stay with the message they arrived in;
 * stored ones go by `message_id`; anything left over is shown at the end. A card is never shown twice.
 */
export function placeResults(
  messages: Array<{ id?: number | undefined; privateResults?: PrivateResult[] | undefined }>,
  loaded: PrivateResult[],
): { perMessage: PrivateResult[][]; leftover: PrivateResult[] } {
  const seen = new Set<string>();
  const perMessage: PrivateResult[][] = messages.map((m) => {
    const own = (m.privateResults ?? []).filter((r) => !seen.has(r.id));
    own.forEach((r) => seen.add(r.id));
    return own;
  });
  const leftover: PrivateResult[] = [];
  for (const r of loaded) {
    if (seen.has(r.id)) continue;
    const i = r.message_id == null ? -1 : messages.findIndex((m) => m.id === r.message_id);
    seen.add(r.id);
    if (i >= 0) perMessage[i]!.push(r); else leftover.push(r);
  }
  return { perMessage, leftover };
}

export interface UsageFrame { input_tokens: number; output_tokens: number; cost_usd?: string }

export interface StreamedReply {
  /** The reply's text with every frame removed. */
  content: string;
  cards: PrivateResult[];
  privateSend?: PrivateSendRequest | undefined;
}

/**
 * Reads a /agents/sessions/send/ body to the end, calling `onUpdate` after each chunk with the text so far
 * and the private tables / approval prompt seen so far. Shared by every chat surface so none of them can
 * show a frame as text.
 */
export async function readAgentStream(
  reader: { read(): Promise<{ done: boolean; value?: Uint8Array | undefined }> },
  hooks: { onUpdate: (reply: StreamedReply) => void; onUsage?: (u: UsageFrame) => void },
): Promise<StreamedReply> {
  const decoder = new TextDecoder();
  const parser = createFrameParser();
  const reply: StreamedReply = { content: "", cards: [] };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    const { text, frames } = parser.push(decoder.decode(value, { stream: true }));
    for (const frame of frames) {
      if (frame.name === "TOKEN_USAGE") {
        const u = parseFrame<UsageFrame>(frame);
        if (u) hooks.onUsage?.(u);
      } else if (frame.name === "PRIVATE_RESULT") {
        const card = asPrivateResult(parseFrame<unknown>(frame));
        if (card && !reply.cards.some((c) => c.id === card.id)) reply.cards = [...reply.cards, card];
      } else if (frame.name === "CONFIRMATION_REQUIRED") {
        const ask = parseFrame<ConfirmationFrame>(frame)?.private_send;
        if (ask) reply.privateSend = ask;
      }
    }
    reply.content += text;
    hooks.onUpdate({ ...reply });
  }
  return reply;
}
