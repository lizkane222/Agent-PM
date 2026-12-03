/** The footer chat shows the agent's private tables to the user and never sends them back. */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { server } from "../../test/msw-server";
import { mockPrivateResult } from "../../test/handlers/agents";

vi.mock("@twilio/voice-sdk", () => ({ Device: class {}, Call: class {} }));
vi.mock("../VoiceButton", () => ({ default: () => null }));

import TranscriptFooter from "../TranscriptFooter";
import { storeTokens } from "../../lib/auth";

const SEND = "/api/v1/agents/sessions/send/";
const enc = new TextEncoder();
const frame = (name: string, payload: unknown) => `\x00${name}:${JSON.stringify(payload)}\x00`;
const SECRET = "ada@siemens.example";
function streamOf(chunks: string[]) {
  return new HttpResponse(new ReadableStream<Uint8Array>({ start(c) { chunks.forEach((t) => c.enqueue(enc.encode(t))); c.close(); } }), { headers: { "X-Session-Id": "5" } });
}

async function say(text: string) {
  const box = screen.getByRole("textbox");
  fireEvent.change(box, { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
}
async function openTranscript() {
  fireEvent.click(await screen.findByRole("button", { name: /Show \(/ }));
}

beforeEach(() => {
  localStorage.clear();
  storeTokens({ access: "jwt-abc" });
  Element.prototype.scrollIntoView = vi.fn();
});

describe("TranscriptFooter — private results", () => {
  it("shows the table as a card and keeps frames out of the text", async () => {
    server.use(http.post(SEND, () => streamOf(["I found 3 — shown below.", frame("PRIVATE_RESULT", mockPrivateResult()), frame("TOKEN_USAGE", { input_tokens: 1, output_tokens: 2 })])));
    render(<MemoryRouter><TranscriptFooter /></MemoryRouter>);
    await say("list the emails");
    await openTranscript();
    const card = await screen.findByTestId("private-result");
    expect(within(card).getByText(SECRET)).toBeInTheDocument();
    expect(screen.getByText("I found 3 — shown below.")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("TOKEN_USAGE");
    expect(document.body.textContent).not.toContain("PRIVATE_RESULT");
  });

  it("the next request carries only what the person typed", async () => {
    const bodies: string[] = [];
    server.use(http.post(SEND, async ({ request }) => {
      bodies.push(await request.text());
      return bodies.length === 1 ? streamOf([frame("PRIVATE_RESULT", mockPrivateResult()), "Shown below."]) : streamOf(["ok"]);
    }));
    render(<MemoryRouter><TranscriptFooter /></MemoryRouter>);
    await say("list the emails");
    await openTranscript();
    await screen.findByTestId("private-result");
    await waitFor(() => expect(screen.getByRole("textbox")).toBeEnabled());
    await say("thanks");
    await waitFor(() => expect(bodies).toHaveLength(2));
    for (const b of bodies) { expect(b).not.toContain(SECRET); expect(b).not.toContain("Lovelace"); }
    expect(JSON.parse(bodies[1]!)).toMatchObject({ message: "thanks", session_id: 5 });
    expect(JSON.stringify({ ...localStorage })).not.toContain(SECRET);
  });

  it("asks before Claude reads records; declining sends a no and leaves the draft alone", async () => {
    const bodies: Array<{ message: string }> = [];
    server.use(http.post(SEND, async ({ request }) => {
      bodies.push((await request.json()) as { message: string });
      return bodies.length === 1
        ? streamOf(["Want me to read them?", frame("CONFIRMATION_REQUIRED", { private_send: { result_id: "pr-1", title: "Siemens contacts", row_count: 14, columns: ["Email"] } })])
        : streamOf(["Fine."]);
    }));
    render(<MemoryRouter><TranscriptFooter /></MemoryRouter>);
    await say("summarise");
    await openTranscript();
    const prompt = await screen.findByTestId("private-send-prompt");
    expect(prompt).toHaveTextContent("Send 14 Siemens contacts to Claude?");
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "my half-typed draft" } });
    fireEvent.click(within(prompt).getByRole("button", { name: "Don't send" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]!.message).toBe("No, don't send those records to Claude.");
    expect(await screen.findByText("Fine.")).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("my half-typed draft");
  });
});
