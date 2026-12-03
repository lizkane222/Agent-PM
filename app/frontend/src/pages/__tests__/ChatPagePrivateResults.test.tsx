/**
 * Customer and people data the agent kept out of Claude: the chat shows it to the user as a card,
 * and none of it travels back to the server in the conversation text.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { server } from "../../test/msw-server";
import { mockAgentSessions, mockPrivateResult } from "../../test/handlers/agents";
import type { AgentSession } from "../../types";

vi.mock("../../components/pagebuilder/PageBuilder", () => ({ default: () => <div /> }));
vi.mock("../../assets/icons/Conversation.svg?react", () => ({ default: () => <svg /> }));

import ChatPage from "../ChatPage";
import { storeTokens } from "../../lib/auth";

const SEND = "/api/v1/agents/sessions/send/";
const enc = new TextEncoder();
const frame = (name: string, payload: unknown) => `\x00${name}:${JSON.stringify(payload)}\x00`;
const SECRET = "ada@siemens.example";

/** A response whose body arrives in the given chunks, one read each. */
function streamOf(chunks: string[], headers: Record<string, string> = { "X-Session-Id": "5" }) {
  const body = new ReadableStream<Uint8Array>({
    start(c) { chunks.forEach((t) => c.enqueue(enc.encode(t))); c.close(); },
  });
  return new HttpResponse(body, { headers });
}

const session = (messages: AgentSession["messages"]): AgentSession =>
  ({ ...mockAgentSessions[0]!, id: 5, title: "Contacts chat", messages });
const msg = (id: number, role: "user" | "assistant", content: string) =>
  ({ id, role, content, input_tokens: 0, output_tokens: 0, tool_calls: [], created_at: "2026-11-10T10:00:00Z" });

function serve(sessions: AgentSession[]) {
  server.use(
    http.get("/api/v1/agents/sessions/", () => HttpResponse.json({ results: sessions, count: sessions.length })),
    // The page re-reads a session after a send (X-Session-Id).
    http.get("/api/v1/agents/sessions/5/", () => HttpResponse.json(session([]))),
  );
}
const renderPage = () => render(<MemoryRouter><ChatPage /></MemoryRouter>);

async function type(text: string) {
  await userEvent.type(screen.getByPlaceholderText(/Or just start typing|Type a message/), text);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
}

let clip: string[] = [];
beforeEach(() => {
  clip = [];
  localStorage.clear(); sessionStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
  const b64 = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, "");
  storeTokens({ access: `${b64({ alg: "none" })}.${b64({ exp: Math.floor(Date.now() / 1000) + 3600 })}.sig` });
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn(async (t: string) => { clip.push(t); }) } });
});
afterEach(() => vi.restoreAllMocks());

describe("ChatPage — private results in the stream", () => {
  it("renders the card where the frame arrived, and the reply text without any frame", async () => {
    serve([]);
    server.use(http.post(SEND, () => streamOf([
      "Looking those up. ",
      frame("PRIVATE_RESULT", mockPrivateResult({ message_id: null })),
      "I found 3 addresses — they're shown below.",
    ])));
    renderPage();
    await screen.findByText("Agent PM is ready");
    await type("list the Siemens emails");
    const card = await screen.findByTestId("private-result");
    expect(within(card).getByText(SECRET)).toBeInTheDocument();
    const bubble = screen.getAllByTestId("chat-message").find((m) => m.getAttribute("data-role") === "assistant")!;
    expect(bubble).toHaveTextContent("Looking those up. I found 3 addresses — they're shown below.");
    expect(bubble.textContent).not.toContain(SECRET);
    expect(bubble.textContent).not.toContain("PRIVATE_RESULT");
    expect(bubble.textContent).not.toContain("\x00");
  });

  it("handles a frame split across network chunks", async () => {
    serve([]);
    const whole = frame("PRIVATE_RESULT", mockPrivateResult());
    const cut = Math.floor(whole.length / 2);
    server.use(http.post(SEND, () => streamOf(["Found. ", whole.slice(0, cut), whole.slice(cut), " Done."])));
    renderPage();
    await screen.findByText("Agent PM is ready");
    await type("go");
    expect(await screen.findByTestId("private-result")).toBeInTheDocument();
    const bubble = screen.getAllByTestId("chat-message").find((m) => m.getAttribute("data-role") === "assistant")!;
    expect(bubble).toHaveTextContent("Found. Done.");
  });

  it("never shows a half-received frame as text", async () => {
    serve([]);
    server.use(http.post(SEND, () => streamOf(["Hello ", `\x00PRIVATE_RESULT:{"id":"x","rows":[{"email":"${SECRET}"`])));
    renderPage();
    await screen.findByText("Agent PM is ready");
    await type("go");
    const bubble = (await screen.findAllByTestId("chat-message")).find((m) => m.getAttribute("data-role") === "assistant")!;
    await waitFor(() => expect(bubble).toHaveTextContent("Hello"));
    expect(document.body.textContent).not.toContain(SECRET);
    expect(screen.queryByTestId("private-result")).toBeNull();
  });

  it("the card data is not in the next request, the copied message, storage, or the console", async () => {
    serve([]);
    const bodies: string[] = [];
    let n = 0;
    server.use(http.post(SEND, async ({ request }) => {
      bodies.push(await request.text());
      n++;
      return n === 1
        ? streamOf([frame("PRIVATE_RESULT", mockPrivateResult()), "I found 3 addresses — they're shown below."])
        : streamOf(["ok"]);
    }));
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((k) => vi.spyOn(console, k).mockImplementation(() => {}));
    renderPage();
    await screen.findByText("Agent PM is ready");
    await type("list the Siemens emails");
    await screen.findByTestId("private-result");
    await waitFor(() => expect(screen.getAllByTitle("Copy message").length).toBeGreaterThan(0));

    await type("thanks");
    await waitFor(() => expect(bodies).toHaveLength(2));
    for (const b of bodies) {
      expect(b).not.toContain(SECRET);
      expect(b).not.toContain("Ada Lovelace");
      expect(b).not.toContain("PRIVATE_RESULT");
    }
    expect(JSON.parse(bodies[1]!)).toEqual({ message: "thanks", session_id: 5 });

    // Message copy buttons copy the words, never the table.
    const copyButtons = screen.getAllByTitle("Copy message");
    for (const btn of copyButtons) await userEvent.click(btn);
    expect(clip.length).toBe(copyButtons.length);
    expect(clip).toContain("I found 3 addresses — they're shown below.");
    for (const c of clip) expect(c).not.toContain(SECRET);

    const stored = JSON.stringify({ ...localStorage, ...sessionStorage });
    expect(stored).not.toContain(SECRET);
    expect(stored).not.toContain("Lovelace");
    for (const s of spies) for (const call of s.mock.calls) expect(JSON.stringify(call)).not.toContain(SECRET);
  });
});

describe("ChatPage — reopening a session", () => {
  it("shows stored cards under their message, and unattached ones at the end", async () => {
    serve([session([msg(10, "user", "list emails"), msg(11, "assistant", "I found 3 addresses — they're shown below.")])]);
    server.use(http.get("/api/v1/agents/sessions/5/private-results/", () => HttpResponse.json({ results: [
      mockPrivateResult({ id: "a", title: "Attached table", message_id: 11 }),
      mockPrivateResult({ id: "b", title: "Loose table", message_id: null }),
    ] })));
    renderPage();
    const attached = await screen.findByRole("region", { name: "Attached table (private)" });
    const loose = await screen.findByRole("region", { name: "Loose table (private)" });
    const reply = screen.getByText(/I found 3 addresses/);
    expect(reply.compareDocumentPosition(attached) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(attached.compareDocumentPosition(loose) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("forgetting a stored card deletes it and shows it as removed in place", async () => {
    serve([session([msg(11, "assistant", "here")])]);
    let live = [mockPrivateResult({ id: "a", message_id: 11 })];
    server.use(
      http.get("/api/v1/agents/sessions/5/private-results/", () => HttpResponse.json({ results: live })),
      http.delete("/api/v1/agents/private-results/a/", () => { live = []; return new HttpResponse(null, { status: 204 }); }),
    );
    renderPage();
    await screen.findByTestId("private-result");
    await userEvent.click(screen.getByRole("button", { name: "Forget" }));
    expect(await screen.findByTestId("private-result-removed")).toBeInTheDocument();
    expect(live).toEqual([]);
    expect(screen.queryByText("Ada Lovelace")).toBeNull();
  });

  it("an empty list leaves the transcript exactly as it was", async () => {
    serve([session([msg(11, "assistant", "plain reply")])]);
    renderPage();
    expect(await screen.findByText("plain reply")).toBeInTheDocument();
    expect(screen.queryByTestId("private-result")).toBeNull();
  });
});

describe("ChatPage — asking before Claude reads records", () => {
  const ask = { tool: "send_private_result_to_claude", private_send: { result_id: "pr-1", title: "Siemens contacts", row_count: 14, columns: ["Name", "Email"] } };

  async function openPrompt() {
    serve([]);
    const bodies: Array<{ message: string }> = [];
    server.use(http.post(SEND, async ({ request }) => {
      bodies.push((await request.json()) as { message: string });
      return bodies.length === 1
        ? streamOf(["I can send them if you like. ", frame("CONFIRMATION_REQUIRED", ask)])
        : streamOf(["Understood."]);
    }));
    renderPage();
    await screen.findByText("Agent PM is ready");
    await type("summarise those contacts");
    const prompt = await screen.findByTestId("private-send-prompt");
    return { prompt, bodies };
  }

  it("renders a distinct prompt with the count and the consent line", async () => {
    const { prompt } = await openPrompt();
    expect(prompt).toHaveTextContent("Send 14 Siemens contacts to Claude?");
    expect(prompt).toHaveTextContent("Claude will read these records. They won't be sent otherwise.");
    expect(within(prompt).getByRole("button", { name: "Send to Claude" })).toBeInTheDocument();
    expect(within(prompt).getByRole("button", { name: "Don't send" })).toBeInTheDocument();
    expect(screen.getAllByTestId("chat-message")[1]!.textContent).not.toContain("CONFIRMATION_REQUIRED");
  });

  it("'Send to Claude' sends an explicit yes as the user's next message", async () => {
    const { prompt, bodies } = await openPrompt();
    await userEvent.click(within(prompt).getByRole("button", { name: "Send to Claude" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]!.message).toBe("Yes, send those records to Claude.");
    expect(await screen.findByText("You chose to send them to Claude.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send to Claude" })).toBeNull();
  });

  it("'Don't send' declines, sends nothing but the refusal, and the conversation carries on", async () => {
    const { prompt, bodies } = await openPrompt();
    await userEvent.click(within(prompt).getByRole("button", { name: "Don't send" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]!.message).toBe("No, don't send those records to Claude.");
    expect(await screen.findByText("Understood.")).toBeInTheDocument();
    expect(screen.getByText(/Claude has not seen them/)).toBeInTheDocument();
    // The box still works afterwards.
    expect(screen.getByPlaceholderText(/Type a message/)).toBeEnabled();
  });
});
