import React from "react";
import { render, screen, waitFor, fireEvent, within } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { server } from "../../test/msw-server";
import { mockAccount, mockAccountNote, mockAirtableAccount, mockArtifact, mockCodeArtifact, mockProject, mockProjectMember } from "../../test/handlers/accounts";
import type { Account } from "../../types";
import { mockTeamMembers } from "../../test/handlers/team";

global.ResizeObserver = class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
};

vi.mock("../../lib/appLog", () => ({
  addLog: vi.fn(),
  fetchSharedLogsForResource: vi.fn(async () => []),
  getLogs: vi.fn(() => []),
  getLogsForResource: vi.fn(() => []),
  syncLogsFromBackend: vi.fn(),
  LOG_STORAGE_KEY: "app_log",
}));

const currentUserStub = vi.hoisted(() => ({ me: null as null | { id: number; access_level: string } }));
vi.mock("../../context/CurrentUserContext", () => ({
  useCurrentUser: () => currentUserStub.me,
  CurrentUserProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock("../../components/comments/CommentContext", () => ({
  useCommentContext: () => ({ openComments: vi.fn(), closeComments: vi.fn() }),
  useRightClickComment: () => ({ onContextMenu: vi.fn() }),
  CommentProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock("../../assets/icons/Corporate.svg?react", () => ({ default: () => null }));

// TipTap's Placeholder extension calls elementFromPoint which jsdom lacks.
// The stub mirrors the real editor's Enter contract (bare Enter → onSubmit,
// Shift+Enter → newline) so page tests exercise the same keyboard path the
// real component does. The real implementation is covered directly in
// components/shared/__tests__/RichTextMentionEditor.test.tsx.
vi.mock("../../components/shared/RichTextMentionEditor", () => ({
  default: React.forwardRef(({ value, onChange, placeholder, onSubmit, onKeyDownCapture }: { value: string; onChange: (v: string) => void; placeholder?: string; onSubmit?: () => void; onKeyDownCapture?: (e: React.KeyboardEvent) => void }, ref: React.Ref<{ clear: () => void }>) => {
    React.useImperativeHandle(ref, () => ({ clear: () => onChange("") }));
    return (
      <textarea
        data-testid="description-editor"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        onKeyDown={(e) => {
          onKeyDownCapture?.(e);
          if (e.key === "Enter" && !e.shiftKey && onSubmit) { e.preventDefault(); onSubmit(); }
        }}
      />
    );
  }),
  plainToHtml: (text: string) => text,
}));

// ── Mock data ─────────────────────────────────────────────────────────────────

/**
 * Always genuinely in the future, and always after `itemBeforeMeeting.due_date` but before
 * `itemAfterMeeting.due_date`. Previously hardcoded to a fixed calendar day, which silently
 * turned the "Before Next Meeting" button off — and these tests red — once that day passed.
 */
function daysFromNow(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() + days);
  // Local calendar day, like the app: toISOString() is the UTC day, a day ahead every evening west of UTC.
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

const FUTURE_MEETING_DATE = daysFromNow(10);

const mockMeetingFuture = {
  id: 1,
  airtable_id: "recMTG001",
  account: 1,
  account_name: "Acme Corp",
  name: "Q3 Review",
  date: FUTURE_MEETING_DATE,
  duration: 60,
  expected_topics: "",
  gong_notes: "",
  gong_url: "",
  zoom_notes: "",
  zoom_url: "",
  customer_slack: "",
  account_team_slack: "",
  last_synced: "2026-01-01T00:00:00Z",
};

const makeItem = (overrides: object) => ({
  id: 1,
  airtable_id: "recAAA001",
  account: 1,
  account_name: "Acme Corp",
  task: "Default task",
  task_details: "",
  status: "Open",
  priority: "High",
  // null due_date keeps items out of the AccountTimeline day cells
  due_date: null as string | null,
  estimated_time: 0,
  time_spent: 0,
  prep_time: 0,
  slack_thread_url: "",
  salesforce_task_id: "",
  assignee_airtable_id: "",
  assignee_name: "",
  reminder: null,
  reminder_id: null,
  reminder_due_at: null,
  reminder_status: null,
  linked_meeting: null,
  linked_meeting_name: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  marked_done_at: null,
  last_synced: "",
  ...overrides,
});

// Account with Alice Smith and Bob Jones as team members so their filter chips render.
const mockAccountWithMembers: Account = {
  ...mockAccount,
  team_members: mockTeamMembers.map(m => ({
    id: m.id,
    full_name: m.full_name,
    title: m.title,
    email: m.email,
    avatar_url: m.avatar_url,
    slack_handle: m.slack_handle,
  })),
};

// Items without due_date so they only appear in the kanban board, not the timeline.
const itemAlice = makeItem({ airtable_id: "recAAA001", id: 1, task: "Alice task", assignee_name: "Alice Smith" });
const itemBob   = makeItem({ airtable_id: "recBBB002", id: 2, task: "Bob task",   assignee_name: "Bob Jones" });
const itemNone  = makeItem({ airtable_id: "recCCC003", id: 3, task: "Unassigned task", assignee_name: "" });

// Items with due_dates for the Before Next Meeting test.
const itemBeforeMeeting = makeItem({ airtable_id: "recD001", id: 4, task: "Before task", assignee_name: "Alice Smith", due_date: daysFromNow(5) });
const itemAfterMeeting  = makeItem({ airtable_id: "recE002", id: 5, task: "After task",  assignee_name: "Bob Jones",   due_date: daysFromNow(20) });

/**
 * Register the page's mount-time handlers.
 *
 * The action-items list is served from a mutable array, and the status PATCH writes into
 * it — i.e. the fake behaves like the real server rather than like a snapshot. Any
 * mutation on this page broadcasts `actionItemsUpdated`, which triggers a silent refetch;
 * against a static handler that refetch answers with the PRE-mutation statuses and
 * reverts the optimistic update, so a drag test could never observe its own drop. That is
 * a defect in the fixture, not in the page: the reverting refetch is the fake insisting
 * nothing changed.
 */
/** Every `/fields/` PATCH the page sent, in order. Reset by each registerHandlers call. */
let fieldPatches: Array<{ id: string; body: Record<string, unknown> }> = [];

function registerHandlers(items = [itemAlice, itemBob, itemNone]) {
  const live = items.map((i) => ({ ...i }));
  fieldPatches = [];
  server.use(
    // Same reason as the status PATCH below: write into `live` so the post-mutation
    // refetch returns the change instead of reverting it.
    http.patch("/api/v1/airtable/action-items/:id/fields/", async ({ request, params }) => {
      const body = (await request.json()) as Record<string, unknown>;
      fieldPatches.push({ id: String(params.id), body });
      const row = live.find((i) => i.airtable_id === String(params.id));
      if (row) Object.assign(row, body);
      return HttpResponse.json(row ?? {});
    }),
    http.patch("/api/v1/airtable/action-items/:id/status/", async ({ request, params }) => {
      const body = (await request.json()) as { status?: string };
      const row = live.find((i) => i.airtable_id === String(params.id) || String(i.id) === String(params.id));
      if (row && body.status) row.status = body.status as typeof row.status;
      return HttpResponse.json(row ?? {});
    }),
    http.get("/api/v1/accounts/accounts/:id/", () => HttpResponse.json(mockAccountWithMembers)),
    http.get("/api/v1/accounts/accounts/:id/notes/", () => HttpResponse.json([])),
    http.get("/api/v1/accounts/accounts/:id/calendar-events/", () => HttpResponse.json([])),
    http.get("/api/v1/accounts/accounts/:id/reminders/", () => HttpResponse.json([])),
    http.get("/api/v1/accounts/accounts/:id/quick-links/", () => HttpResponse.json([])),
    http.get("/api/v1/accounts/contacts/", () => HttpResponse.json({ results: [], count: 0 })),
    http.get("/api/v1/accounts/projects/", () => HttpResponse.json({ results: [], count: 0 })),
    http.get("/api/v1/team/members/", () => HttpResponse.json({ results: mockTeamMembers, count: mockTeamMembers.length })),
    http.get("/api/v1/team/profiles/me/", () => new HttpResponse(null, { status: 404 })),
    http.get("/api/v1/airtable/action-items/", () => HttpResponse.json(live)),
    http.get("/api/v1/airtable/meetings/", () => HttpResponse.json({ results: [mockMeetingFuture] })),
    http.get("/api/v1/airtable/accounts/", () => HttpResponse.json({ results: [mockAirtableAccount] })),
    http.get("/api/v1/airtable/action-items/field-options/", () =>
      HttpResponse.json({ status: ["Open", "In Progress", "Done", "Blocked", "Backlogged"], priority: ["Critical", "High", "Medium", "Low"] })
    ),
  );
}

async function renderPage() {
  const { default: AccountDetailPage } = await import("../AccountDetailPage");
  render(
    <MemoryRouter initialEntries={["/accounts/1"]}>
      <Routes>
        <Route path="/accounts/:id" element={<AccountDetailPage />} />
      </Routes>
    </MemoryRouter>
  );
}

// Convenience: get the action items section (scoped so timeline duplicates don't interfere).
async function getSection() {
  return await screen.findByTestId("action-items-section");
}

// Convenience: get the view selector bar (scoped so NewActionItemCard's "Unassigned" pill doesn't interfere).
function getViewBar(section: HTMLElement) {
  return within(section).getByTestId("kanban-view-bar");
}

// ── Tests ─────────────────────────────────────────────────────────────────────

describe("AccountDetailPage — Project Goals", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  it("New Project opens the full Salesforce-field modal, not a single input", async () => {
    await renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /new project/i }));
    expect(screen.getByText("Project Name")).toBeInTheDocument();
    expect(screen.getByText("Salesforce Project ID")).toBeInTheDocument();
    expect(screen.getByText("Overview")).toBeInTheDocument();
    expect(screen.getByText("System Information")).toBeInTheDocument();
    // The old flow was a bare text input with no other fields.
    expect(screen.queryByPlaceholderText("Project name…")).not.toBeInTheDocument();
  });

  it("sends the full field set on create — url and sf_data are no longer dropped", async () => {
    let createdBody: Record<string, unknown> | null = null;
    server.use(
      http.post("/api/v1/accounts/projects/", async ({ request }) => {
        createdBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...mockProject, id: 42, ...createdBody }, { status: 201 });
      }),
    );
    await renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /new project/i }));
    const modal = await screen.findByTestId("project-details-modal");
    const [nameInput, urlInput] = within(modal).getAllByRole("textbox");
    fireEvent.change(nameInput, { target: { value: "Segment Data Deletion" } });
    fireEvent.change(urlInput, { target: { value: "https://salesforce.example.com/proj" } });
    fireEvent.click(within(modal).getByRole("button", { name: /^save$/i }));

    await waitFor(() => expect(createdBody).not.toBeNull());
    expect(createdBody!.url).toBe("https://salesforce.example.com/proj");
    expect(createdBody!.action_ids).toEqual([]);
    expect(createdBody!.sf_data).toEqual({});
    expect(createdBody!.kind).toBe("project");
  });

  it("restores url, resources and sf_data on reload instead of blanking them", async () => {
    server.use(
      http.get("/api/v1/accounts/projects/", () => HttpResponse.json({
        results: [{
          ...mockProject, id: 7, name: "Segment Data Deletion",
          url: "https://sf.example.com/proj7",
          resources: [{ id: "artifact-1", label: "Design Doc", url: "https://docs.example.com" }],
          sf_data: { health: "Green" }, sf_project_id: "a0B777",
        }],
        count: 1,
      })),
    );
    await renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /Segment Data Deletion/i }));
    expect(screen.getByDisplayValue("https://sf.example.com/proj7")).toBeInTheDocument();
    expect(screen.getByDisplayValue("a0B777")).toBeInTheDocument();
  });

  it("shows a project's team members as avatars on its card without opening the modal", async () => {
    server.use(
      http.get("/api/v1/accounts/projects/", () => HttpResponse.json({
        results: [{ ...mockProject, id: 7, name: "Segment Data Deletion" }], count: 1,
      })),
      http.get("/api/v1/accounts/project-members/", () => HttpResponse.json({
        results: [{ ...mockProjectMember, id: 1, project: 7, team_member_name: "Ashley Shadday" }],
        count: 1, next: null, previous: null,
      })),
    );
    await renderPage();
    await screen.findByRole("button", { name: /Segment Data Deletion/i });
    expect(await screen.findByTitle("Ashley Shadday")).toBeInTheDocument();
  });

  it("clicking an action item under a project opens the action item modal, not the side panel", async () => {
    server.use(
      http.get("/api/v1/accounts/projects/", () => HttpResponse.json({
        results: [{ ...mockProject, id: 7, name: "Segment Data Deletion", action_ids: [itemAlice.airtable_id] }],
        count: 1,
      })),
    );
    await renderPage();
    const projectRow = await screen.findByTestId("project-row-7");
    fireEvent.click(within(projectRow).getByText("Alice task"));

    expect(await screen.findByTestId("action-item-modal-panel")).toBeInTheDocument();
    // Not expanded inline either.
    expect(within(projectRow).queryByText("Collapse")).not.toBeInTheDocument();
  });

  it("action item modal on the account page is the standard shared modal and Save PATCHes /fields/", async () => {
    server.use(
      http.get("/api/v1/accounts/projects/", () => HttpResponse.json({
        results: [{ ...mockProject, id: 7, name: "Segment Data Deletion", action_ids: [itemAlice.airtable_id] }],
        count: 1,
      })),
    );
    await renderPage();
    const projectRow = await screen.findByTestId("project-row-7");
    fireEvent.click(within(projectRow).getByText("Alice task"));
    const panel = await screen.findByTestId("action-item-modal-panel");
    expect(within(panel).getByLabelText("Est. Time (min)")).toBeInTheDocument();
    for (const name of [/Upload/, /Add Link/, /\+ Artifact/]) {
      expect(within(panel).getByRole("button", { name })).toBeInTheDocument();
    }
    fireEvent.change(within(panel).getByLabelText("Task"), { target: { value: "Alice renamed" } });
    fireEvent.click(within(panel).getByRole("button", { name: /^Save changes$/ }));
    await waitFor(() => expect(fieldPatches.length).toBeGreaterThan(0));
    expect(fieldPatches[0].id).toBe(itemAlice.airtable_id);
    expect(fieldPatches[0].body).toMatchObject({ task: "Alice renamed" });
  });

  it("excludes an action item claimed by a project from the drag-source strip, and restores it when removed", async () => {
    server.use(
      http.get("/api/v1/accounts/projects/", () => HttpResponse.json({
        results: [{ ...mockProject, id: 7, name: "Segment Data Deletion", action_ids: [itemAlice.airtable_id] }],
        count: 1,
      })),
    );
    await renderPage();

    const projectRow = await screen.findByTestId("project-row-7");
    // Claimed by the project — must not appear in the drag-source strip above.
    const stripLabel = screen.getByText(/Drag to a goal section below/i);
    const stripContainer = stripLabel.parentElement as HTMLElement;
    expect(within(stripContainer).queryByText("Alice task")).not.toBeInTheDocument();
    // It does render, collapsed, under the project that claims it.
    expect(within(projectRow).getByText("Alice task")).toBeInTheDocument();

    // Remove it from the project via its ✕.
    const collapsedRow = within(projectRow).getByText("Alice task").closest("[draggable]") as HTMLElement;
    fireEvent.click(within(collapsedRow).getByText("✕"));

    await waitFor(() => {
      expect(within(stripContainer).getByText("Alice task")).toBeInTheDocument();
    });
  });

  it("flushes an action item dragged onto a brand-new goal while its create request is still in flight", async () => {
    server.use(
      http.get("/api/v1/accounts/projects/", () => HttpResponse.json({
        results: [{ ...mockProject, id: 7, name: "Segment Data Deletion" }], count: 1,
      })),
    );

    let createdBody: Record<string, unknown> | null = null;
    let resolveCreate: (() => void) | null = null;
    const patchBodies: Array<{ id: string; body: Record<string, unknown> }> = [];
    server.use(
      http.post("/api/v1/accounts/projects/", async ({ request }) => {
        createdBody = (await request.json()) as Record<string, unknown>;
        return new Promise((resolve) => {
          resolveCreate = () => resolve(HttpResponse.json({ ...createdBody, id: 99 }, { status: 201 }));
        });
      }),
      http.patch("/api/v1/accounts/projects/:id/", async ({ request, params }) => {
        const body = (await request.json()) as Record<string, unknown>;
        patchBodies.push({ id: String(params.id), body });
        return HttpResponse.json({ id: Number(params.id), ...body });
      }),
    );

    await renderPage();
    const projectRow = await screen.findByTestId("project-row-7");

    // Create a new goal under this project. The create POST is held open by
    // resolveCreate, so the goal exists only client-side (a uid, not a real id) below.
    fireEvent.click(within(projectRow).getByText("+ Add Goal"));
    await waitFor(() => expect(createdBody).not.toBeNull());

    const goalRows = within(projectRow).getAllByTestId((id) => id.startsWith("goal-row-"));
    expect(goalRows).toHaveLength(1);
    const newGoalRow = goalRows[0];

    // Drag "Alice task" (from the strip above) onto the not-yet-persisted goal.
    fireEvent.drop(newGoalRow, {
      dataTransfer: {
        getData: (key: string) => (key === "goalActionId" ? itemAlice.airtable_id : ""),
        types: ["goalactionid"],
      },
    });

    // Now let the create POST resolve.
    resolveCreate!();

    await waitFor(() => expect(patchBodies.length).toBeGreaterThan(0));
    const flush = patchBodies[patchBodies.length - 1];
    expect(flush.id).toBe("99");
    expect(flush.body.action_ids).toEqual([itemAlice.airtable_id]);
  });
});

describe("AccountDetailPage — kanban scroll cap, search and full-screen view", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  it("caps each populated column's card list so it scrolls instead of growing", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    const scrollers = section.querySelectorAll('[data-testid^="kanban-col-scroll-"]');
    expect(scrollers.length).toBeGreaterThan(0);
    scrollers.forEach((el) => {
      expect((el as HTMLElement).style.maxHeight).toBe("480px");
      expect((el as HTMLElement).className).toContain("overflow-y-auto");
    });
  });

  it("search narrows the kanban to matching items", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    fireEvent.change(within(section).getByTestId("kanban-search"), { target: { value: "bob" } });
    expect(within(section).getByText("Bob task")).toBeInTheDocument();
    expect(within(section).queryByText("Alice task")).not.toBeInTheDocument();
  });

  it("double-clicking the section's own chrome opens the full-screen view on All", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    fireEvent.doubleClick(within(section).getByText(/drag to goals or timeline/));
    const modal = await screen.findByTestId("kanban-fullscreen-modal");
    expect(within(modal).getByTestId("kanban-modal-grid")).toBeInTheDocument();
    expect(within(modal).getByText("Alice task")).toBeInTheDocument();
    expect(within(modal).getByText("Bob task")).toBeInTheDocument();
  });

  it("double-clicking a status column opens the modal on that tab, and tabs switch sections", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    const header = within(section).getAllByText("In Progress")[0];
    fireEvent.doubleClick(header);
    const modal = await screen.findByTestId("kanban-fullscreen-modal");
    expect(within(modal).getByTestId("kanban-modal-tab-In Progress").className).toContain("bg-indigo-600");
    fireEvent.click(within(modal).getByTestId("kanban-modal-tab-all"));
    expect(within(modal).getByTestId("kanban-modal-tab-all").className).toContain("bg-indigo-600");
  });

  it("the modal's search filters its grid and shares state with the section search", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    fireEvent.doubleClick(within(section).getByText(/drag to goals or timeline/));
    const modal = await screen.findByTestId("kanban-fullscreen-modal");
    fireEvent.change(within(modal).getByTestId("kanban-modal-search"), { target: { value: "zzz-no-match" } });
    expect(within(modal).getByText("No action items match your search.")).toBeInTheDocument();
    expect((within(section).getByTestId("kanban-search") as HTMLInputElement).value).toBe("zzz-no-match");
  });

  it("closes the full-screen view", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    fireEvent.doubleClick(within(section).getByText(/drag to goals or timeline/));
    fireEvent.click(await screen.findByLabelText("Close"));
    expect(screen.queryByTestId("kanban-fullscreen-modal")).not.toBeInTheDocument();
  });
});

describe("AccountDetailPage — kanban views", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  it("shows loading state before data arrives", async () => {
    server.use(
      http.get("/api/v1/accounts/accounts/:id/", async () => {
        await new Promise(r => setTimeout(r, 50));
        return HttpResponse.json(mockAccountWithMembers);
      })
    );
    await renderPage();
    expect(screen.getByText(/Loading/i)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(/Loading/i)).not.toBeInTheDocument());
  });

  it("renders view selector bar with All, Unassigned, Before Next Meeting, and member buttons", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByRole("button", { name: "All" }));
    const bar = getViewBar(section);
    expect(within(bar).getByRole("button", { name: "Unassigned" })).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "Before Next Meeting" })).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "Alice Smith" })).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "Bob Jones" })).toBeInTheDocument();
  });

  it("member filter bar only lists members on the current account, not every org member", async () => {
    const outsideMember = { ...mockTeamMembers[0], id: 99, full_name: "Carol Diaz", email: "carol@example.com" };
    server.use(
      http.get("/api/v1/team/members/", () =>
        HttpResponse.json({ results: [...mockTeamMembers, outsideMember], count: mockTeamMembers.length + 1 })
      )
    );
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByRole("button", { name: "All" }));
    const bar = getViewBar(section);
    expect(within(bar).getByRole("button", { name: "Alice Smith" })).toBeInTheDocument();
    expect(within(bar).getByRole("button", { name: "Bob Jones" })).toBeInTheDocument();
    expect(within(bar).queryByRole("button", { name: "Carol Diaz" })).not.toBeInTheDocument();
  });

  it("default All view shows all action items in the kanban", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    expect(within(section).getByText("Bob task")).toBeInTheDocument();
    expect(within(section).getByText("Unassigned task")).toBeInTheDocument();
  });

  it("member filter shows only that member's items in the kanban", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));

    fireEvent.click(within(section).getByRole("button", { name: "Alice Smith" }));

    expect(within(section).getByText("Alice task")).toBeInTheDocument();
    expect(within(section).queryByText("Bob task")).not.toBeInTheDocument();
    expect(within(section).queryByText("Unassigned task")).not.toBeInTheDocument();
  });

  it("Unassigned filter shows only items with no assignee", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Unassigned task"));

    fireEvent.click(within(getViewBar(section)).getByRole("button", { name: "Unassigned" }));

    expect(within(section).getByText("Unassigned task")).toBeInTheDocument();
    expect(within(section).queryByText("Alice task")).not.toBeInTheDocument();
    expect(within(section).queryByText("Bob task")).not.toBeInTheDocument();
  });

  it("multi-select: selecting two members shows items for both", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));

    fireEvent.click(within(section).getByRole("button", { name: "Alice Smith" }));
    fireEvent.click(within(section).getByRole("button", { name: "Bob Jones" }));

    expect(within(section).getByText("Alice task")).toBeInTheDocument();
    expect(within(section).getByText("Bob task")).toBeInTheDocument();
    expect(within(section).queryByText("Unassigned task")).not.toBeInTheDocument();
  });

  it("All button resets member filter and shows all items", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));

    fireEvent.click(within(section).getByRole("button", { name: "Alice Smith" }));
    expect(within(section).queryByText("Bob task")).not.toBeInTheDocument();

    fireEvent.click(within(section).getByRole("button", { name: "All" }));
    expect(within(section).getByText("Bob task")).toBeInTheDocument();
    expect(within(section).getByText("Unassigned task")).toBeInTheDocument();
  });

  it("Before Next Meeting shows split layout with due-before label and Other items column", async () => {
    registerHandlers([itemBeforeMeeting, itemAfterMeeting]);
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByRole("button", { name: "Before Next Meeting" }));

    fireEvent.click(within(section).getByRole("button", { name: "Before Next Meeting" }));

    expect(within(section).getByText(/Due on or before: Q3 Review/)).toBeInTheDocument();
    expect(within(section).getByText("Other items")).toBeInTheDocument();
  });

  it("Before Next Meeting button is hidden when no future meeting exists", async () => {
    server.use(
      http.get("/api/v1/airtable/meetings/", () =>
        HttpResponse.json({ results: [{ ...mockMeetingFuture, date: "2025-01-01" }] })
      )
    );
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByRole("button", { name: "All" }));
    expect(within(section).queryByRole("button", { name: "Before Next Meeting" })).not.toBeInTheDocument();
  });

  it("New creation form appears in the compound column", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("New"));
    expect(within(section).getByText("New")).toBeInTheDocument();
  });

  // ── Column ordering ──────────────────────────────────────────────────────────

  describe("status column ordering", () => {
    /**
     * The status column whose header reads `status`.
     *
     * Anchored on the header's exact class string, not just "font-semibold": every card also
     * renders its own status as a bold pill, so a looser match picks up cards too. And the
     * column is the header's *parent* — going one level higher lands on the grid, whose
     * `within()` then sees every column at once and which has no `onDrop` at all.
     */
    function column(section: HTMLElement, status: string): HTMLElement {
      const header = within(section)
        .getAllByText(status)
        .find((el) => el.className.startsWith("flex items-center gap-1.5 text-xs font-semibold"));
      if (!header) throw new Error(`no kanban header for "${status}"`);
      const col = header.parentElement;
      if (!col) throw new Error(`no column body for "${status}"`);
      return col;
    }

    /** Task names in the order they are rendered inside a column. */
    function tasksIn(section: HTMLElement, status: string, names: string[]): string[] {
      const col = column(section, status);
      return names.filter((n) => within(col).queryByText(n) !== null).sort((a, b) => {
        const ea = within(col).getByText(a);
        const eb = within(col).getByText(b);
        // Node.compareDocumentPosition: 4 == b follows a.
        return ea.compareDocumentPosition(eb) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1;
      });
    }

    it("orders Open oldest-first, newest at the bottom", async () => {
      registerHandlers([
        makeItem({ airtable_id: "recN3", id: 3, task: "Newest open", created_at: "2026-03-01T00:00:00Z" }),
        makeItem({ airtable_id: "recN1", id: 1, task: "Oldest open", created_at: "2026-01-01T00:00:00Z" }),
        makeItem({ airtable_id: "recN2", id: 2, task: "Middle open", created_at: "2026-02-01T00:00:00Z" }),
      ]);
      await renderPage();
      const section = await getSection();
      await waitFor(() => within(section).getByText("Oldest open"));

      // The API order is deliberately shuffled; the column must not echo it.
      expect(tasksIn(section, "Open", ["Newest open", "Oldest open", "Middle open"]))
        .toEqual(["Oldest open", "Middle open", "Newest open"]);
    });

    it("orders Done by marked_done_at, not creation order", async () => {
      registerHandlers([
        makeItem({
          airtable_id: "recD1", id: 1, task: "Made first, finished last", status: "Done",
          created_at: "2026-01-01T00:00:00Z", marked_done_at: "2026-06-01T00:00:00Z",
        }),
        makeItem({
          airtable_id: "recD2", id: 2, task: "Made last, finished first", status: "Done",
          created_at: "2026-05-01T00:00:00Z", marked_done_at: "2026-02-01T00:00:00Z",
        }),
      ]);
      await renderPage();
      const section = await getSection();
      await waitFor(() => within(section).getByText("Made first, finished last"));

      expect(tasksIn(section, "Done", ["Made first, finished last", "Made last, finished first"]))
        .toEqual(["Made last, finished first", "Made first, finished last"]);
    });

    it("puts a card dragged into In Progress at the bottom of that column", async () => {
      registerHandlers([
        // Listed first and created long before the item already in the column, so both the
        // raw API order and creation order would put it on top. Arrival order must win.
        makeItem({ airtable_id: "recP2", id: 2, task: "Just moved", status: "Open", created_at: "2020-01-01T00:00:00Z" }),
        makeItem({ airtable_id: "recP1", id: 1, task: "Already running", status: "In Progress", created_at: "2026-01-01T00:00:00Z" }),
      ]);
      await renderPage();
      const section = await getSection();
      await waitFor(() => within(section).getByText("Just moved"));

      const inProgress = column(section, "In Progress");
      fireEvent.drop(inProgress, {
        dataTransfer: {
          getData: (k: string) => (k === "kanbanItemId" ? "recP2" : ""),
          types: ["kanbanitemid"],
        },
      });

      await waitFor(() => expect(within(inProgress).queryByText("Just moved")).toBeInTheDocument());
      expect(tasksIn(section, "In Progress", ["Already running", "Just moved"]))
        .toEqual(["Already running", "Just moved"]);
    });

    it("keeps two successive drags in the order they were made", async () => {
      registerHandlers([
        makeItem({ airtable_id: "recQ1", id: 1, task: "Dragged second", status: "Open", created_at: "2026-01-01T00:00:00Z" }),
        makeItem({ airtable_id: "recQ2", id: 2, task: "Dragged first", status: "Open", created_at: "2026-02-01T00:00:00Z" }),
      ]);
      await renderPage();
      const section = await getSection();
      await waitFor(() => within(section).getByText("Dragged first"));

      const blocked = column(section, "Blocked");
      const dropOn = (id: string) =>
        fireEvent.drop(blocked, {
          dataTransfer: { getData: (k: string) => (k === "kanbanItemId" ? id : ""), types: ["kanbanitemid"] },
        });

      dropOn("recQ2");
      await waitFor(() => expect(within(blocked).queryByText("Dragged first")).toBeInTheDocument());
      dropOn("recQ1");
      await waitFor(() => expect(within(blocked).queryByText("Dragged second")).toBeInTheDocument());

      // Creation order would give the reverse; the column is a log of what you moved.
      expect(tasksIn(section, "Blocked", ["Dragged first", "Dragged second"]))
        .toEqual(["Dragged first", "Dragged second"]);
    });
  });

  // ── Accounts not linked to an Airtable record ────────────────────────────────
  //
  // Per-user Admin accounts have a blank airtable_id and are never linked to the shared
  // Airtable "ADMIN" record, but their action items and meetings do live under it. The page
  // used to skip the Airtable fetch entirely for such accounts and render nothing.
  describe("account with no airtable_id", () => {
    const unlinkedAccount: Account = { ...mockAccountWithMembers, airtable_id: "", company_name: "Admin" };

    it("scopes action items and meetings by account_name instead", async () => {
      const scopes: Record<string, string | null> = {};
      server.use(
        http.get("/api/v1/accounts/accounts/:id/", () => HttpResponse.json(unlinkedAccount)),
        http.get("/api/v1/airtable/action-items/", ({ request }) => {
          const url = new URL(request.url);
          scopes.itemsName = url.searchParams.get("account_name");
          scopes.itemsId = url.searchParams.get("account");
          return HttpResponse.json([itemAlice, itemBob]);
        }),
        http.get("/api/v1/airtable/meetings/", ({ request }) => {
          scopes.meetingsName = new URL(request.url).searchParams.get("account_name");
          return HttpResponse.json({ results: [mockMeetingFuture] });
        }),
      );

      await renderPage();
      const section = await getSection();

      // The items actually render — this is the reported symptom.
      await waitFor(() => expect(within(section).getByText("Alice task")).toBeInTheDocument());
      expect(within(section).getByText("Bob task")).toBeInTheDocument();

      // Scoped by name, with no bogus `?account=` on the request.
      expect(scopes.itemsName).toBe("Admin");
      expect(scopes.itemsId).toBeNull();
      expect(scopes.meetingsName).toBe("Admin");
    });

    it("does not request the Airtable account record when there is nothing to look up", async () => {
      let airtableAccountsCalled = false;
      server.use(
        http.get("/api/v1/accounts/accounts/:id/", () => HttpResponse.json(unlinkedAccount)),
        http.get("/api/v1/airtable/accounts/", () => {
          airtableAccountsCalled = true;
          return HttpResponse.json({ results: [] });
        }),
      );

      await renderPage();
      const section = await getSection();
      await waitFor(() => within(section).getByRole("button", { name: "All" }));

      expect(airtableAccountsCalled).toBe(false);
    });

    it("still scopes by airtable_id when the account is linked", async () => {
      // The page issues more than one action-items request (ArtifactsPanel makes its own,
      // scoped by the numeric AirtableAccount PK), so collect them all rather than
      // recording only the last.
      const calls: { id: string | null; name: string | null }[] = [];
      server.use(
        http.get("/api/v1/airtable/action-items/", ({ request }) => {
          const url = new URL(request.url);
          calls.push({ id: url.searchParams.get("account"), name: url.searchParams.get("account_name") });
          return HttpResponse.json([itemAlice]);
        }),
      );

      await renderPage();
      const section = await getSection();
      await waitFor(() => expect(within(section).getByText("Alice task")).toBeInTheDocument());

      expect(calls.some((c) => c.id === "recACME001")).toBe(true);
      // A linked account never falls back to the name scope.
      expect(calls.every((c) => c.name === null)).toBe(true);
    });
  });
});

// ── Action item modal: drag files to attach ────────────────────────────────────

describe("AccountDetailPage — action item modal file drop", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
    server.use(
      http.get("/api/v1/airtable/action-items/:id/attachments/", () => HttpResponse.json([])),
    );
  });

  it("uploads a file dragged onto the modal, same as the + File button", async () => {
    server.use(
      http.post("/api/v1/airtable/action-items/:id/attachments/", () =>
        HttpResponse.json({ id: 42, artifact_type: "file", name: "dragged.pdf", url: "", file_url: "u" }, { status: 201 })
      )
    );
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    fireEvent.click(within(section).getByText("Alice task"));

    const panel = await screen.findByTestId("action-item-modal-panel");
    const file = new File(["hello"], "dragged.pdf", { type: "application/pdf" });
    fireEvent.drop(panel, { dataTransfer: { types: ["Files"], files: [file] } });

    await waitFor(() => expect(within(panel).getByText("dragged.pdf")).toBeInTheDocument());
  });

  it("shows a drop overlay while a file is dragged over the modal", async () => {
    await renderPage();
    const section = await getSection();
    await waitFor(() => within(section).getByText("Alice task"));
    fireEvent.click(within(section).getByText("Alice task"));

    const panel = await screen.findByTestId("action-item-modal-panel");
    fireEvent.dragEnter(panel, { dataTransfer: { types: ["Files"], files: [] } });
    expect(within(panel).getByText("Drop files to attach")).toBeInTheDocument();

    fireEvent.drop(panel, { dataTransfer: { types: ["Files"], files: [] } });
    expect(within(panel).queryByText("Drop files to attach")).not.toBeInTheDocument();
  });
});

// ── GET Meeting Notes ─────────────────────────────────────────────────────────
// The "GET Meeting Notes" button left the Account Timeline header (notes sync automatically;
// see AccountDetailTimelineScope.test.tsx). The button itself is still used on the profile page.

// ── Enter-to-add on note composers ────────────────────────────────────────────

describe("AccountDetailPage — Enter adds a note", () => {
  const NOTES_PATH = "/api/v1/accounts/accounts/:id/notes/";

  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  /** The account-notes draft composer (the only one mounted on page load). */
  async function getComposer() {
    const boxes = await screen.findAllByPlaceholderText(/Add a note/);
    return boxes[0];
  }

  it("renders a note composer", async () => {
    await renderPage();
    expect(await getComposer()).toBeInTheDocument();
  });

  it("POSTs the note when Enter is pressed — no Add click needed", async () => {
    let body: unknown = "not called";
    server.use(
      http.post(NOTES_PATH, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({
          id: 99, account: 1, author: 1, author_username: "alice", author_display: "Alice",
          content: "Typed with the keyboard", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
        });
      })
    );

    await renderPage();
    const composer = await getComposer();
    fireEvent.change(composer, { target: { value: "Typed with the keyboard" } });
    fireEvent.keyDown(composer, { key: "Enter" });

    await waitFor(() => expect(body).not.toBe("not called"));
    expect(body).toEqual({ content: "Typed with the keyboard" });
  });

  it("does NOT post on Shift+Enter — that inserts a newline", async () => {
    let calls = 0;
    server.use(http.post(NOTES_PATH, () => { calls += 1; return HttpResponse.json(mockAccountNote); }));

    await renderPage();
    const composer = await getComposer();
    fireEvent.change(composer, { target: { value: "Line one" } });
    fireEvent.keyDown(composer, { key: "Enter", shiftKey: true });

    await new Promise((r) => setTimeout(r, 30));
    expect(calls).toBe(0);
  });

  it("does not post an empty note on Enter", async () => {
    let calls = 0;
    server.use(http.post(NOTES_PATH, () => { calls += 1; return HttpResponse.json(mockAccountNote); }));

    await renderPage();
    const composer = await getComposer();
    fireEvent.keyDown(composer, { key: "Enter" });

    await new Promise((r) => setTimeout(r, 30));
    expect(calls).toBe(0);
  });

  it("posts exactly once per Enter press", async () => {
    let calls = 0;
    server.use(
      http.post(NOTES_PATH, () => {
        calls += 1;
        return HttpResponse.json({ ...mockAccountNote, id: 100 + calls, content: "Once" });
      })
    );

    await renderPage();
    const composer = await getComposer();
    fireEvent.change(composer, { target: { value: "Once" } });
    fireEvent.keyDown(composer, { key: "Enter" });

    await waitFor(() => expect(calls).toBe(1));
    await new Promise((r) => setTimeout(r, 30));
    expect(calls).toBe(1);
  });
});

// ── Meeting summary "@" mention detection ──────────────────────────────────────
//
// Regression coverage for: pasting meeting summary notes on the Account Detail page
// prefixed every word with "@" instead of only known account-team members' names.
// mockAccountWithMembers.team_members is fixed to [Alice Smith, Bob Jones] (see above),
// so these tests vary only the org-wide /team/members/ roster to prove detectMentions
// is scoped to the account's own team, not every member in the org.

describe("AccountDetailPage — meeting summary mention detection", () => {
  // AccountTimeline only renders weekday columns (see buildDayWindow in
  // AccountDetailPage.tsx), so a meeting date landing on a Sat/Sun has nowhere to
  // render and the "Q3 Review" button silently never appears. FUTURE_MEETING_DATE
  // (today + 10 days) is a fixed offset that happens to land on a weekend on some
  // days of the year — walk forward to the next weekday instead of reusing it.
  function nextWeekdayMeetingDate(daysAhead: number): string {
    const d = new Date();
    d.setDate(d.getDate() + daysAhead);
    while (d.getDay() === 0 || d.getDay() === 6) d.setDate(d.getDate() + 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }
  const weekdayMeeting = { ...mockMeetingFuture, date: nextWeekdayMeetingDate(5) };

  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
    server.use(
      http.get("/api/v1/airtable/meetings/", () => HttpResponse.json({ results: [weekdayMeeting] })),
      http.post("/api/v1/integrations/slack/notify-mention/", () =>
        HttpResponse.json({ detail: "ok" })
      )
    );
  });

  async function openMeetingSummaryPanel() {
    await renderPage();
    const meetingBtn = await screen.findByRole("button", { name: "Q3 Review" });
    fireEvent.click(meetingBtn);
    return await screen.findByPlaceholderText(/Paste your Gong notes/i);
  }

  function exactParagraph(text: string) {
    return (_content: string, el: Element | null) =>
      el?.tagName === "P" && el.textContent === text;
  }

  it("does not @-prefix every word when a team member has a blank full_name", async () => {
    const blankNameMember = { ...mockTeamMembers[0], id: 50, full_name: "   ", email: "blank@example.com" };
    server.use(
      http.get("/api/v1/team/members/", () =>
        HttpResponse.json({ results: [...mockTeamMembers, blankNameMember], count: mockTeamMembers.length + 1 })
      )
    );

    const textarea = await openMeetingSummaryPanel();
    fireEvent.change(textarea, { target: { value: "Widgets are shipping today" } });
    fireEvent.click(screen.getByRole("button", { name: "Parse & Save" }));

    // If the blank name degenerated the match into a zero-width regex, this exact
    // sentence would never appear — every word would have picked up an "@" prefix.
    await screen.findByText(exactParagraph("Widgets are shipping today"));
  });

  it("does not @-prefix a name that is in the org roster but not on this account's team", async () => {
    const outsideMember = { ...mockTeamMembers[0], id: 99, full_name: "Carol Diaz", email: "carol@example.com" };
    server.use(
      http.get("/api/v1/team/members/", () =>
        HttpResponse.json({ results: [...mockTeamMembers, outsideMember], count: mockTeamMembers.length + 1 })
      )
    );

    const textarea = await openMeetingSummaryPanel();
    fireEvent.change(textarea, { target: { value: "Carol Diaz will follow up" } });
    fireEvent.click(screen.getByRole("button", { name: "Parse & Save" }));

    await screen.findByText(exactParagraph("Carol Diaz will follow up"));
    expect(screen.queryByText(exactParagraph("@Carol Diaz will follow up"))).not.toBeInTheDocument();
  });

  it("@-prefixes a name that IS on this account's team", async () => {
    const textarea = await openMeetingSummaryPanel();
    fireEvent.change(textarea, { target: { value: "Alice Smith will follow up" } });
    fireEvent.click(screen.getByRole("button", { name: "Parse & Save" }));

    await screen.findByText(exactParagraph("@Alice Smith will follow up"));
  });
});

// ── Artifacts: description, creator, linked records ───────────────────────────
// The page keeps its own local ArtifactsPanel / AddArtifactModal / ArtifactViewer
// (additive-edits-only per CLAUDE.md), so the shared component's suite does not
// cover these surfaces — they are asserted separately here.

describe("AccountDetailPage — artifact description, creator and linked records", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  it("shows who added an artifact, and a used-in count when it is referenced elsewhere", async () => {
    server.use(
      http.get("/api/v1/accounts/accounts/:id/artifacts/", () =>
        HttpResponse.json([{
          ...mockArtifact,
          uploaded_by_username: "bob",
          used_in: [
            { resource_type: "calendar_event", resource_id: 7, label: "Kickoff call", url: "/calendar" },
            { resource_type: "action_item", resource_id: 9, label: "Send SOW", url: "/action-items" },
          ],
        }])
      ),
    );
    await renderPage();
    await waitFor(() => expect(screen.getByText("bob")).toBeInTheDocument());
    expect(screen.getByText("used in 2")).toBeInTheDocument();
  });

  it("the viewer shows the description and both link directions", async () => {
    server.use(
      http.get("/api/v1/accounts/accounts/:id/artifacts/", () =>
        HttpResponse.json([{
          ...mockArtifact,
          description: "<p>Signed contract</p>",
          uploaded_by_username: "bob",
          references: [{ resource_type: "meeting", resource_id: 2, label: "Weekly sync", url: "/calendar" }],
          used_in: [{ resource_type: "project", resource_id: 3, label: "Segment rollout", url: "/accounts/1" }],
        }])
      ),
    );
    await renderPage();
    await waitFor(() => screen.getByText("Product Spec"));
    fireEvent.click(screen.getByText("Product Spec"));

    const panel = await screen.findByTestId("artifact-details");
    expect(panel).toHaveTextContent("Signed contract");
    expect(panel).toHaveTextContent("Mentions in description");
    expect(panel).toHaveTextContent("Weekly sync");
    expect(panel).toHaveTextContent("Used in");
    expect(panel).toHaveTextContent("Segment rollout");
  });

  it("the add-artifact modal sends the typed description with the new link", async () => {
    const posted: Record<string, unknown>[] = [];
    server.use(
      http.get("/api/v1/accounts/accounts/:id/artifacts/", () => HttpResponse.json([])),
      http.post("/api/v1/accounts/accounts/:id/artifacts/", async ({ request }) => {
        const body = await request.json() as Record<string, unknown>;
        posted.push(body);
        return HttpResponse.json({ ...mockArtifact, id: 99, ...body }, { status: 201 });
      }),
    );
    await renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "+ Link" }));

    fireEvent.change(screen.getByPlaceholderText("https://…"), { target: { value: "https://example.com/doc" } });
    const editors = screen.getAllByTestId("description-editor");
    fireEvent.change(editors[editors.length - 1], { target: { value: "The source of truth" } });
    fireEvent.click(screen.getByRole("button", { name: "Add link" }));

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].description).toBe("The source of truth");
  });
});

// ── Drag a team member onto an action item to assign it ──────────────────────

/** A DataTransfer stand-in that carries data from dragstart to drop (jsdom has none). */
function makeMemberDataTransfer() {
  const store: Record<string, string> = {};
  return {
    setData: (k: string, v: string) => { store[k.toLowerCase()] = v; },
    getData: (k: string) => store[k.toLowerCase()] ?? "",
    get types() { return Object.keys(store); },
    effectAllowed: "all",
    dropEffect: "none",
  };
}

describe("AccountDetailPage — drag a team member onto an action item", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  async function dragMemberOnto(memberId: number, airtableId: string) {
    await renderPage();
    const section = await getSection();
    const chip = await within(section).findByTestId(`assign-member-chip-${memberId}`);
    const card = await within(section).findByTestId(`account-action-card-${airtableId}`);
    const dt = makeMemberDataTransfer();
    fireEvent.dragStart(chip, { dataTransfer: dt });
    fireEvent.dragOver(card, { dataTransfer: dt });
    fireEvent.drop(card, { dataTransfer: dt });
    return { section, card };
  }

  it("member chips in the Action Items bar are draggable", async () => {
    await renderPage();
    const section = await getSection();
    const chip = await within(section).findByTestId("assign-member-chip-2");
    expect(chip).toHaveAttribute("draggable", "true");
    expect(chip).toHaveTextContent("Bob Jones");
  });

  it("dropping a member on a card PATCHes the assignee to that member", async () => {
    await dragMemberOnto(2, "recCCC003");
    await waitFor(() => expect(fieldPatches).toHaveLength(1));
    expect(fieldPatches[0].id).toBe("recCCC003");
    expect(fieldPatches[0].body).toEqual({ assignee_name: "Bob Jones", assignee_airtable_id: "2" });
  });

  it("shows the new assignee and a confirmation on the card", async () => {
    const { card } = await dragMemberOnto(2, "recCCC003");
    expect(await within(card).findByText("✓ Assigned")).toBeInTheDocument();
    expect(within(card).getByText("Bob Jones")).toBeInTheDocument();
  });

  it("logs the reassignment to the activity log", async () => {
    const { addLog } = await import("../../lib/appLog");
    vi.mocked(addLog).mockClear();
    await dragMemberOnto(2, "recCCC003");
    await waitFor(() => expect(addLog).toHaveBeenCalledWith(expect.objectContaining({
      message: expect.stringContaining("Reassigned to Bob Jones"),
      resource: { type: "action_item", id: "recCCC003" },
    })));
  });

  it("does not move the card between status columns", async () => {
    let statusPatches = 0;
    server.use(http.patch("/api/v1/airtable/action-items/:id/status/", () => { statusPatches++; return HttpResponse.json({}); }));
    await dragMemberOnto(2, "recCCC003");
    await waitFor(() => expect(fieldPatches).toHaveLength(1));
    expect(statusPatches).toBe(0);
  });

  it("dropping the member it's already assigned to sends nothing", async () => {
    registerHandlers([itemAlice, makeItem({ ...itemBob, assignee_airtable_id: "2" }), itemNone]);
    await dragMemberOnto(2, "recBBB002");
    await new Promise((r) => setTimeout(r, 50));
    expect(fieldPatches).toHaveLength(0);
  });

  it("surfaces a failed assignment instead of failing silently", async () => {
    server.use(
      http.patch("/api/v1/airtable/action-items/:id/fields/", () =>
        HttpResponse.json({ error: "You can only modify action items assigned to you." }, { status: 403 })),
    );
    const { card } = await dragMemberOnto(2, "recAAA001");
    await new Promise((r) => setTimeout(r, 50));
    expect(within(card).queryByText("✓ Assigned")).not.toBeInTheDocument();
    expect(within(card).getByText("Alice Smith")).toBeInTheDocument();
  });
});

describe("AccountDetailPage — editing an artifact from the viewer", () => {
  afterEach(() => { currentUserStub.me = null; });
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  const asUser = (id: number) => { currentUserStub.me = { id, access_level: "basic" }; server.use(
    http.get("/api/v1/accounts/accounts/:id/artifacts/", () => HttpResponse.json([{ ...mockArtifact, uploaded_by: 1, uploaded_by_username: "alice" }])),
  ); };

  it("lets the uploader edit the name and updates the list", async () => {
    asUser(1);
    let body: Record<string, unknown> | null = null;
    server.use(http.patch("/api/v1/accounts/artifacts/:id/", async ({ request }) => {
      body = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ ...mockArtifact, ...body, uploaded_by: 1, updated_by: 1, updated_by_username: "alice" });
    }));
    await renderPage();
    await waitFor(() => screen.getByText("Product Spec"));
    fireEvent.click(screen.getByText("Product Spec"));
    fireEvent.click(await screen.findByTestId("artifact-edit-btn"));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Spec v2" } });
    fireEvent.click(screen.getByTestId("artifact-save-btn"));
    await waitFor(() => expect(body).not.toBeNull());
    expect(body!.name).toBe("Spec v2");
    expect(await screen.findByTestId("artifact-updated-by")).toHaveTextContent("alice");
  });

  it("shows no edit control to someone who did not add it", async () => {
    asUser(2);
    await renderPage();
    await waitFor(() => screen.getByText("Product Spec"));
    fireEvent.click(screen.getByText("Product Spec"));
    await screen.findByTestId("artifact-details");
    expect(screen.queryByTestId("artifact-edit-btn")).toBeNull();
  });
});

// The page used to keep its own copy of the artifact viewer. It now renders the shared one, so
// Escape, previews, notes and comments must all be there too.
describe("AccountDetailPage — artifact preview overlay (shared viewer)", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  async function openViewer() {
    await renderPage();
    await waitFor(() => screen.getByText("Product Spec"));
    fireEvent.click(screen.getByText("Product Spec"));
    return screen.findByTestId("artifact-sidebar");
  }

  it("Escape closes the overlay", async () => {
    await openViewer();
    expect(screen.getByRole("dialog", { name: /Preview of Product Spec/ })).toBeInTheDocument();
    fireEvent.keyDown(document.body, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: /Preview of Product Spec/ })).toBeNull());
  });

  it("has Notes and Comments in the sidebar, and a link card for a link artifact", async () => {
    const sidebar = await openViewer();
    expect(within(sidebar).getByRole("tab", { name: /Notes/ })).toBeInTheDocument();
    expect(within(sidebar).getByRole("tab", { name: /Comments/ })).toBeInTheDocument();
    expect(screen.getByTestId("link-card")).toBeInTheDocument();
  });

  it("lists the records the artifact is used in, reminders included", async () => {
    server.use(
      http.get("/api/v1/accounts/accounts/:id/artifacts/", () =>
        HttpResponse.json([{ ...mockArtifact, used_in: [{ resource_type: "reminder", resource_id: 4, label: "Chase the SOW", url: "/reminders" }] }])
      ),
    );
    await openViewer();
    expect(screen.getByTestId("artifact-details")).toHaveTextContent("Chase the SOW");
  });

  it("offers the uploader a screenshot when a file has no preview", async () => {
    server.use(
      http.get("/api/v1/accounts/accounts/:id/artifacts/", () =>
        HttpResponse.json([{ ...mockCodeArtifact, name: "mystery.xyz", mime_type: "application/octet-stream", file_url: "http://localhost/media/m.xyz", uploaded_by: 1 }])
      ),
      http.get("/api/v1/accounts/artifacts/:id/preview/", () => HttpResponse.json({ kind: "unsupported", reason: "type" })),
    );
    currentUserStub.me = { id: 1, access_level: "basic" };
    await renderPage();
    await waitFor(() => screen.getByText("mystery.xyz"));
    fireEvent.click(screen.getByText("mystery.xyz"));
    const fallback = await screen.findByTestId("preview-fallback");
    expect(await within(fallback).findByTestId("screenshot-picker")).toBeInTheDocument();
  });
});

describe("AccountDetailPage — Multi-select emails prefers the twilio.com address", () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    registerHandlers();
  });

  it("uses the twilio address even when it is not the member's primary", async () => {
    const alice = { ...mockTeamMembers[0], email: "alice@segment.com", additional_emails: ["alice@twilio.com"] };
    server.use(
      http.get("/api/v1/team/members/", () =>
        HttpResponse.json({ results: [alice, ...mockTeamMembers.slice(1)], count: mockTeamMembers.length }),
      ),
    );
    await renderPage();
    fireEvent.click(await screen.findByText("Multi-select emails"));
    fireEvent.click(await screen.findByTitle("Alice Smith"));
    expect(await screen.findByTestId("email-select-list")).toHaveTextContent("alice@twilio.com");
    expect(screen.getByTestId("email-select-list")).not.toHaveTextContent("segment.com");
  });
});
