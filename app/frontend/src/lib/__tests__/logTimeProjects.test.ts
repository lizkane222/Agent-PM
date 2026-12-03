import { describe, expect, it } from "vitest";
import type { AccountProject } from "../../types";
import { buildProjectIndex, filedProjectForActionItem, filedProjectForEvent } from "../logTimeProjects";

function proj(over: Partial<AccountProject>): AccountProject {
  return {
    id: 1, account: 1, name: "P", description: "", url: "", position: 0,
    action_ids: [], meeting_ids: [], goal_ids: [], resources: [],
    sf_data: {} as AccountProject["sf_data"], sf_project_id: "", kind: "project", created_at: "",
    ...over,
  };
}
const ev = (over: { project?: number | null; agentpm_airtable_id?: string }) => ({ project: null, agentpm_airtable_id: "", ...over });

describe("buildProjectIndex / filedProjectForActionItem", () => {
  it("resolves an item filed directly under a project", () => {
    const idx = buildProjectIndex([proj({ id: 5, action_ids: ["recA"] })]);
    expect(filedProjectForActionItem("recA", idx)?.id).toBe(5);
    expect(filedProjectForActionItem("recZ", idx)).toBeNull();
  });
  it("resolves an item under a goal to the goal's parent project", () => {
    const idx = buildProjectIndex([
      proj({ id: 9, kind: "goal", action_ids: ["recG"] }),
      proj({ id: 5, goal_ids: ["9"] }),
    ]);
    expect(filedProjectForActionItem("recG", idx)?.id).toBe(5);
  });
  it("ignores an orphan goal", () => {
    const idx = buildProjectIndex([proj({ id: 9, kind: "goal", action_ids: ["recG"], meeting_ids: ["recM"] })]);
    expect(filedProjectForActionItem("recG", idx)).toBeNull();
    expect(filedProjectForEvent(ev({ agentpm_airtable_id: "recM" }), idx)).toBeNull();
  });
  it("is cycle-safe: a goal listing another goal is not a parent", () => {
    const idx = buildProjectIndex([
      proj({ id: 1, kind: "goal", goal_ids: ["2"], action_ids: ["recX"] }),
      proj({ id: 2, kind: "goal", goal_ids: ["1"] }),
    ]);
    expect(filedProjectForActionItem("recX", idx)).toBeNull();
  });
  it("picks the first by position when an id sits in two projects", () => {
    const idx = buildProjectIndex([
      proj({ id: 1, position: 3, action_ids: ["recA"] }),
      proj({ id: 2, position: 1, action_ids: ["recA"] }),
    ]);
    expect(filedProjectForActionItem("recA", idx)?.id).toBe(2);
  });
  it("breaks position ties by id", () => {
    const idx = buildProjectIndex([
      proj({ id: 8, position: 0, action_ids: ["recA"] }),
      proj({ id: 4, position: 0, action_ids: ["recA"] }),
    ]);
    expect(filedProjectForActionItem("recA", idx)?.id).toBe(4);
  });
  it("a goal earlier by position wins over a later direct holder, resolving to its parent", () => {
    const idx = buildProjectIndex([
      proj({ id: 9, kind: "goal", position: 0, action_ids: ["recA"] }),
      proj({ id: 5, position: 1, goal_ids: ["9"] }),
      proj({ id: 6, position: 2, action_ids: ["recA"] }),
    ]);
    expect(filedProjectForActionItem("recA", idx)?.id).toBe(5);
  });
  it("accepts numeric goal ids", () => {
    const idx = buildProjectIndex([
      proj({ id: 9, kind: "goal", action_ids: ["recG"] }),
      proj({ id: 5, goal_ids: [9 as unknown as string] }),
    ]);
    expect(filedProjectForActionItem("recG", idx)?.id).toBe(5);
  });
  it("handles missing arrays and an empty list", () => {
    const idx = buildProjectIndex([proj({ id: 1, action_ids: undefined as unknown as string[], goal_ids: undefined as unknown as string[] })]);
    expect(idx.byRecord.size).toBe(0);
    expect(buildProjectIndex([]).byRecord.size).toBe(0);
  });
});

describe("filedProjectForEvent", () => {
  it("resolves a meeting by its Airtable id", () => {
    const idx = buildProjectIndex([proj({ id: 5, meeting_ids: ["recM"] })]);
    expect(filedProjectForEvent(ev({ agentpm_airtable_id: "recM" }), idx)?.id).toBe(5);
  });
  it("resolves a meeting held by a goal to the parent project", () => {
    const idx = buildProjectIndex([
      proj({ id: 9, kind: "goal", meeting_ids: ["recM"] }),
      proj({ id: 5, goal_ids: ["9"] }),
    ]);
    expect(filedProjectForEvent(ev({ agentpm_airtable_id: "recM" }), idx)?.id).toBe(5);
  });
  it("uses the event's project FK, and a goal FK rolls up to its parent", () => {
    const idx = buildProjectIndex([proj({ id: 5, goal_ids: ["9"] }), proj({ id: 9, kind: "goal" }), proj({ id: 6 })]);
    expect(filedProjectForEvent(ev({ project: 6 }), idx)?.id).toBe(6);
    expect(filedProjectForEvent(ev({ project: 9 }), idx)?.id).toBe(5);
  });
  it("the FK wins over the meeting link", () => {
    const idx = buildProjectIndex([proj({ id: 5, meeting_ids: ["recM"] }), proj({ id: 6 })]);
    expect(filedProjectForEvent(ev({ project: 6, agentpm_airtable_id: "recM" }), idx)?.id).toBe(6);
  });
  it("ignores a FK to a project of another account and falls back to the meeting link", () => {
    const idx = buildProjectIndex([proj({ id: 5, meeting_ids: ["recM"] })]);
    expect(filedProjectForEvent(ev({ project: 99, agentpm_airtable_id: "recM" }), idx)?.id).toBe(5);
    expect(filedProjectForEvent(ev({ project: 99 }), idx)).toBeNull();
  });
  it("resolves a work_tracking block through its action item", () => {
    const idx = buildProjectIndex([proj({ id: 5, action_ids: ["recA"] })]);
    expect(filedProjectForEvent(ev({ agentpm_airtable_id: "recA" }), idx)?.id).toBe(5);
  });
  it("unknown ids resolve to nothing", () => {
    const idx = buildProjectIndex([proj({ id: 5, meeting_ids: ["recM"] })]);
    expect(filedProjectForEvent(ev({ agentpm_airtable_id: "recQ" }), idx)).toBeNull();
    expect(filedProjectForEvent(ev({}), idx)).toBeNull();
  });
});
