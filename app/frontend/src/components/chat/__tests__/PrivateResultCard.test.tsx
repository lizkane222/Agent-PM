import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { http, HttpResponse } from "msw";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { server } from "../../../test/msw-server";
import { mockPrivateResult } from "../../../test/handlers/agents";
import PrivateResultCard from "../PrivateResultCard";

let clip: string[] = [];
beforeEach(() => {
  clip = [];
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn(async (t: string) => { clip.push(t); }) } });
});
afterEach(() => vi.restoreAllMocks());

describe("PrivateResultCard", () => {
  it("shows the title, count, privacy note, expiry and the rows", () => {
    render(<PrivateResultCard result={mockPrivateResult({ expires_at: new Date(Date.now() + 5.5 * 86_400_000).toISOString() })} />);
    expect(screen.getByText("Siemens contacts")).toBeInTheDocument();
    expect(screen.getByText("3 rows")).toBeInTheDocument();
    expect(screen.getByText(/Shown to you only — Claude can't see this/)).toBeInTheDocument();
    expect(screen.getByText(/Kept for 6 days/)).toBeInTheDocument();
    expect(screen.getByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Email" })).toBeInTheDocument();
  });

  it("links emails with mailto and rel=noopener noreferrer, and nothing else", () => {
    render(<PrivateResultCard result={mockPrivateResult()} />);
    const link = screen.getByRole("link", { name: "ada@siemens.example" });
    expect(link).toHaveAttribute("href", "mailto:ada@siemens.example");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getAllByRole("link")).toHaveLength(3);
  });

  it("does not make a mailto link from an address that carries extra mail headers", () => {
    render(<PrivateResultCard result={mockPrivateResult({ rows: [{ name: "x", email: "a@b.co?bcc=evil@x.co", group: "g" }], row_count: 1 })} />);
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("renders cell values as text, never HTML", () => {
    const evil = '<img src=x onerror="window.__pwn=1">';
    const { container } = render(<PrivateResultCard result={mockPrivateResult({ rows: [{ name: evil, email: "", group: "<b>bold</b>" }], row_count: 1 })} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByText(evil)).toBeInTheDocument();
    expect(screen.getByText("<b>bold</b>")).toBeInTheDocument();
  });

  it("Copy all copies a tab-separated table with a header row", async () => {
    render(<PrivateResultCard result={mockPrivateResult()} />);
    await userEvent.click(screen.getByRole("button", { name: "Copy all" }));
    expect(clip[0]).toBe(
      "Name\tEmail\tGroup\nAda Lovelace\tada@siemens.example\tEngineering\nGrace Hopper\tgrace@siemens.example\tEngineering\nAlan Turing\talan@siemens.example\tResearch",
    );
    expect(await screen.findByText("Copied 3 rows.")).toBeInTheDocument();
  });

  it("Copy column copies one value per line, or a comma-separated list", async () => {
    render(<PrivateResultCard result={mockPrivateResult()} />);
    await userEvent.click(screen.getByRole("button", { name: "Copy column" }));
    await userEvent.click(screen.getByRole("button", { name: "Copy Email column, one per line" }));
    expect(clip[0]).toBe("ada@siemens.example\ngrace@siemens.example\nalan@siemens.example");
    await userEvent.click(screen.getByRole("button", { name: "Copy Email column, comma-separated" }));
    expect(clip[1]).toBe("ada@siemens.example, grace@siemens.example, alan@siemens.example");
  });

  it("comma-separated copy drops blanks and duplicates", async () => {
    const rows = [{ name: "a", email: "x@y.co", group: "" }, { name: "b", email: "", group: "" }, { name: "c", email: "x@y.co", group: "" }];
    render(<PrivateResultCard result={mockPrivateResult({ rows, row_count: 3 })} />);
    await userEvent.click(screen.getByRole("button", { name: "Copy column" }));
    await userEvent.click(screen.getByRole("button", { name: "Copy Email column, comma-separated" }));
    expect(clip[0]).toBe("x@y.co");
  });

  it("the filter narrows the table and the copy follows what is shown", async () => {
    render(<PrivateResultCard result={mockPrivateResult()} />);
    await userEvent.type(screen.getByLabelText("Filter Siemens contacts"), "research");
    expect(screen.queryByText("Ada Lovelace")).toBeNull();
    expect(screen.getByText("Alan Turing")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Copy all" }));
    expect(clip[0]).toContain("Alan Turing");
    expect(clip[0]).not.toContain("Ada");
    await userEvent.clear(screen.getByLabelText("Filter Siemens contacts"));
    await userEvent.type(screen.getByLabelText("Filter Siemens contacts"), "zzz");
    expect(screen.getByText("No rows match your filter.")).toBeInTheDocument();
  });

  it("tells the user when copying is refused", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn(async () => { throw new Error("denied"); }) } });
    render(<PrivateResultCard result={mockPrivateResult()} />);
    await userEvent.click(screen.getByRole("button", { name: "Copy all" }));
    expect(await screen.findByText(/Couldn't copy/)).toBeInTheDocument();
  });

  it("downloads the CSV through the authenticated client as a blob", async () => {
    let asked = "";
    server.use(http.get("/api/v1/agents/private-results/:id/export/", ({ request, params }) => {
      asked = `${params["id"]}?${new URL(request.url).searchParams.get("fmt")}`;
      return new HttpResponse("Name,Email\r\nAda,ada@x.co\r\n", { headers: { "Content-Type": "text/csv" } });
    }));
    const create = vi.fn((_b: Blob) => "blob:fake");
    const revoke = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { configurable: true, value: create });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revoke });
    const clicked: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) { clicked.push(`${this.download}|${this.href}`); });
    render(<PrivateResultCard result={mockPrivateResult()} />);
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    await waitFor(() => expect(clicked).toHaveLength(1));
    expect(asked).toBe("pr-1?csv");
    expect(clicked[0]).toBe("Siemens_contacts.csv|blob:fake");
    expect(create.mock.calls[0]![0]).toBeInstanceOf(Blob);
    expect(revoke).toHaveBeenCalledWith("blob:fake");
  });

  it("says so when the download fails", async () => {
    server.use(http.get("/api/v1/agents/private-results/:id/export/", () => new HttpResponse(null, { status: 404 })));
    render(<PrivateResultCard result={mockPrivateResult()} />);
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    expect(await screen.findByText(/Couldn't download the CSV/)).toBeInTheDocument();
  });

  it("Forget deletes it and replaces the card with Removed", async () => {
    const deleted: string[] = [];
    server.use(http.delete("/api/v1/agents/private-results/:id/", ({ params }) => { deleted.push(String(params["id"])); return new HttpResponse(null, { status: 204 }); }));
    render(<PrivateResultCard result={mockPrivateResult()} />);
    await userEvent.click(screen.getByRole("button", { name: "Forget" }));
    expect(await screen.findByTestId("private-result-removed")).toHaveTextContent("Removed");
    expect(deleted).toEqual(["pr-1"]);
    expect(screen.queryByText("Ada Lovelace")).toBeNull();
  });

  it("Forget uses the supplied handler, and keeps the card if it fails", async () => {
    const onForget = vi.fn().mockRejectedValue(new Error("nope"));
    render(<PrivateResultCard result={mockPrivateResult()} onForget={onForget} />);
    await userEvent.click(screen.getByRole("button", { name: "Forget" }));
    expect(onForget).toHaveBeenCalledWith("pr-1");
    expect(await screen.findByText(/Couldn't remove it/)).toBeInTheDocument();
    expect(screen.getByText("Ada Lovelace")).toBeInTheDocument();
  });

  it("a truncated result with no inline rows loads them over REST", async () => {
    const full = mockPrivateResult({ truncated: true, row_count: 3 });
    server.use(http.get("/api/v1/agents/private-results/pr-1/", () => HttpResponse.json(full)));
    render(<PrivateResultCard result={{ ...full, rows: [] }} />);
    expect(await screen.findByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.queryByText(/Showing first/)).toBeNull();
  });

  it("shows 'Showing first N of M' with Load all when more exist, and loads them", async () => {
    const inline = mockPrivateResult({ truncated: true, row_count: 5 });
    const all = { ...inline, rows: [...inline.rows, { name: "Four", email: "four@x.co", group: "g" }, { name: "Five", email: "five@x.co", group: "g" }] };
    server.use(http.get("/api/v1/agents/private-results/pr-1/", () => HttpResponse.json(all)));
    render(<PrivateResultCard result={inline} />);
    expect(screen.getByText("Showing first 3 of 5")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Load all" }));
    expect(await screen.findByText("Five")).toBeInTheDocument();
    expect(screen.queryByText(/Showing first/)).toBeNull();
  });

  it("reports a failed row load", async () => {
    server.use(http.get("/api/v1/agents/private-results/pr-1/", () => new HttpResponse(null, { status: 404 })));
    render(<PrivateResultCard result={mockPrivateResult({ truncated: true, rows: [], row_count: 9 })} />);
    expect(await screen.findByText(/Couldn't load the rows/)).toBeInTheDocument();
  });

  it("shows an empty state", () => {
    render(<PrivateResultCard result={mockPrivateResult({ rows: [], row_count: 0 })} />);
    expect(screen.getByText("0 rows")).toBeInTheDocument();
    expect(screen.getByText("No rows.")).toBeInTheDocument();
  });

  it("uses theme variables only (no fixed light colours) so dark mode works", () => {
    const src = readFileSync(join(__dirname, "..", "PrivateResultCard.tsx"), "utf8");
    expect(src).not.toMatch(/background(?:Color)?\s*:\s*["'](?:#fff|#ffffff|#f9fafb|#f3f4f6|#fafafa)["']/i);
    expect(src).not.toMatch(/dangerouslySetInnerHTML/);
    const surfaces = [...src.matchAll(/background(?:Color)?:\s*"([^"]*)"/g)].map((m) => m[1]);
    for (const s of surfaces) expect(s === "transparent" || s!.startsWith("var(")).toBe(true);
  });

  it("scrolls inside a bounded box with a sticky header", () => {
    render(<PrivateResultCard result={mockPrivateResult()} />);
    const header = screen.getByRole("columnheader", { name: "Name" });
    expect(header.style.position).toBe("sticky");
    expect((header.closest("div") as HTMLElement).style.maxHeight).toBe("320px");
    expect(within(screen.getByTestId("private-result")).getByRole("table")).toBeInTheDocument();
  });
});
