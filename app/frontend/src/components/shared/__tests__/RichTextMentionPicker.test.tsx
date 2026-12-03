/**
 * RichTextMentionEditor — @ and @# picker feedback.
 *
 * The reported bug was "typing @# does nothing". It wasn't that the trigger
 * failed: the dropdown was gated on `activeItems.length > 0`, and
 * `search/views.py::global_search` returns [] for a term under 2 characters —
 * so `@#` (and `@#a`) rendered no element at all, with no hint that a longer
 * query was needed.
 *
 * Runs against the REAL TipTap editor: the trigger lives in ProseMirror's
 * onUpdate, so a stub would prove nothing. Text is delivered by paste because
 * ProseMirror ignores synthetic per-character keydown in jsdom.
 */
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { server } from "../../../test/msw-server";
import RichTextMentionEditor from "../RichTextMentionEditor";

/** The contenteditable ProseMirror node inside the editor. */
function pm(): HTMLElement {
  const el = document.querySelector(".ProseMirror");
  if (!el) throw new Error("ProseMirror node did not render");
  return el as HTMLElement;
}

/** ProseMirror does not act on synthetic keydown, but it does handle paste. */
function type(text: string) {
  fireEvent.paste(pm(), {
    clipboardData: {
      getData: (t: string) => (t === "text/plain" ? text : ""),
      types: ["text/plain"],
      files: [],
    },
  });
}

function renderEditor(props: Partial<React.ComponentProps<typeof RichTextMentionEditor>> = {}) {
  const onChange = vi.fn();
  const utils = render(
    <RichTextMentionEditor value="" onChange={onChange} placeholder="Add a note…" {...props} />
  );
  return { onChange, ...utils };
}

const dropdown = () => document.querySelector("[data-mention-dropdown]");

describe("@# record picker", () => {
  it("tells you to keep typing instead of rendering nothing (the reported bug)", async () => {
    renderEditor();
    type("@#");

    await waitFor(() => {
      expect(screen.getByText(/Type at least 2 characters to search records/i)).toBeInTheDocument();
    });
    expect(dropdown()).toBeInTheDocument();
  });

  it("still shows the hint at one character, since the backend would return nothing", async () => {
    renderEditor();
    type("@#a");

    await waitFor(() => {
      expect(screen.getByText(/Type at least 2 characters/i)).toBeInTheDocument();
    });
  });

  it("lists matching records once the query is long enough", async () => {
    renderEditor();
    type("@#ac");

    await waitFor(() => {
      expect(screen.getByText("Acme Corp")).toBeInTheDocument();
    });
    expect(screen.getByText("Finish Q3 review")).toBeInTheDocument();
  });

  it("says so when a long-enough query matches nothing", async () => {
    server.use(http.get("*/api/v1/search/", () => HttpResponse.json({ results: [] })));
    renderEditor();
    type("@#zzzz");

    await waitFor(() => {
      expect(screen.getByText(/No results for/i)).toBeInTheDocument();
    });
  });

  it("inserts the record as a link and reports it to onReferenceInsert", async () => {
    const onReferenceInsert = vi.fn();
    const onChange = vi.fn();
    render(<RichTextMentionEditor value="" onChange={onChange} onReferenceInsert={onReferenceInsert} />);
    type("@#ac");

    const option = await screen.findByText("Acme Corp");
    fireEvent.mouseDown(option);

    await waitFor(() => expect(onReferenceInsert).toHaveBeenCalledTimes(1));
    expect(onReferenceInsert.mock.calls[0][0]).toMatchObject({
      resource_type: "account",
      resource_id: 1,
      label: "Acme Corp",
      url: "/accounts/1",
    });
    // The href must reach the note body, since that is what the renderer
    // matches references against on read.
    const html = onChange.mock.calls.at(-1)?.[0] ?? "";
    expect(html).toContain('href="/accounts/1"');
  });

  it("closes the picker on Escape", async () => {
    renderEditor();
    type("@#ac");
    await screen.findByText("Acme Corp");

    fireEvent.keyDown(pm(), { key: "Escape" });

    await waitFor(() => expect(dropdown()).not.toBeInTheDocument());
  });
});

describe("@ user picker", () => {
  it("lists team members", async () => {
    renderEditor();
    type("@");

    await waitFor(() => expect(dropdown()).toBeInTheDocument());
  });

  it("renders above the z-50 layer that modals and side panels occupy", async () => {
    renderEditor();
    type("@#");

    await waitFor(() => expect(dropdown()).toBeInTheDocument());
    // A z-50 dropdown is painted under any z-50 panel that contains it.
    expect(Number((dropdown() as HTMLElement).style.zIndex)).toBeGreaterThan(100);
  });
});

describe("@# record picker — account names and staying on screen", () => {
  it("shows the account each record belongs to, so same-named records can be told apart", async () => {
    server.use(http.get("*/api/v1/search/", () => HttpResponse.json({ results: [
      { type: "action_item", type_label: "Action item", id: 1, title: "Kickoff", detail: "", account: "Acme Corp", meta: "", url: "/a", accent: "" },
      { type: "action_item", type_label: "Action item", id: 2, title: "Kickoff", detail: "", account: "Beta Inc", meta: "", url: "/b", accent: "" },
    ] })));
    renderEditor();
    type("@#kick");
    await waitFor(() => expect(screen.getAllByText("Kickoff")).toHaveLength(2));
    const tags = screen.getAllByTestId("mention-ref-account").map((n) => n.textContent);
    expect(tags).toEqual(["Action item · Acme Corp", "Action item · Beta Inc"]);
  });

  describe("with real layout numbers", () => {
    const protoSaved: Record<string, PropertyDescriptor | undefined> = {};
    function stub(name: string, get: (this: HTMLElement) => unknown) {
      protoSaved[name] = Object.getOwnPropertyDescriptor(HTMLElement.prototype, name);
      Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get });
    }
    function restore() {
      for (const [k, d] of Object.entries(protoSaved)) {
        if (d) Object.defineProperty(HTMLElement.prototype, k, d); else delete (HTMLElement.prototype as unknown as Record<string, unknown>)[k];
      }
    }
    const rect = (top: number, left = 20) => ({ top, bottom: top + 30, left, right: left + 300, width: 300, height: 30, x: left, y: top, toJSON() {} }) as DOMRect;
    function layout(anchorTop: number, anchorLeft = 20) {
      stub("offsetParent", function () { return this.parentElement; });
      stub("offsetHeight", function () { return this.hasAttribute("data-mention-dropdown") ? 230 : 176; });
      stub("offsetWidth", () => 260);
      stub("scrollHeight", () => 400);
      vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(() => rect(anchorTop, anchorLeft));
    }
    afterEach(() => { restore(); vi.restoreAllMocks(); });

    it("flips below when there is no room above the editor", async () => {
      layout(40);                       // 40px from the top of a 768px window
      renderEditor();
      type("@#ac");
      await waitFor(() => expect(screen.getByText("Acme Corp")).toBeInTheDocument());
      await waitFor(() => expect(dropdown()?.getAttribute("data-placement")).toBe("below"));
    });

    it("shortens the list when neither side has room", async () => {
      layout(150);                      // 142px above, 232px below in a 420px window
      vi.stubGlobal("innerHeight", 420);
      renderEditor();
      type("@#ac");
      await waitFor(() => expect(screen.getByText("Acme Corp")).toBeInTheDocument());
      await waitFor(() => {
        const list = dropdown()?.querySelector(".overflow-y-auto") as HTMLElement;
        expect(parseInt(list.style.maxHeight, 10)).toBeLessThan(176);
      });
      vi.unstubAllGlobals();
    });

    it("slides left instead of running off the right edge", async () => {
      layout(500, 900);                 // 900 + 260 > 1024 window width
      renderEditor();
      type("@#ac");
      await waitFor(() => expect(screen.getByText("Acme Corp")).toBeInTheDocument());
      await waitFor(() => expect((dropdown() as HTMLElement).style.left).toBe("756px"));   // 1024 - 8 - 260
    });
  });
});

describe("@# record picker — drawn above everything", () => {
  it("is a fixed-position portal on <body> with the top z-index, so no panel can clip it", async () => {
    renderEditor();
    type("@#ac");
    await waitFor(() => expect(screen.getByText("Acme Corp")).toBeInTheDocument());
    const dd = dropdown() as HTMLElement;
    expect(dd.parentElement).toBe(document.body);
    expect(dd.style.position).toBe("fixed");
    expect(Number(dd.style.zIndex)).toBeGreaterThanOrEqual(2147483000);
  });
});
