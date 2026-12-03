// Which account-page project a Log Time row (meeting / calendar event / action item) is
// already filed under. One pure resolver so the panel's "auto" projects, and anything that
// needs the same answer, read a single definition. The server mirror is
// accounts/project_links.py + salesforce_sync/log_week.py::_filed_project.
//
// Sources of "filed under a project", per record kind:
//   action item        -> AccountProject.action_ids   (Airtable ids)
//   meeting            -> AccountProject.meeting_ids  (Airtable meeting ids). A calendar event
//                         is that meeting when CalendarEvent.agentpm_airtable_id equals it.
//   calendar event     -> CalendarEvent.project (FK, set when the block was scheduled from a
//                         filed item), else the meeting link above.
//   work_tracking block-> agentpm_airtable_id is the action item's id, so action_ids covers it.
// A goal is an AccountProject (kind "goal") listed in its parent project's goal_ids; Log Time
// files against projects, so anything under a goal resolves to the goal's parent. A goal no
// project lists resolves to nothing.

import type { AccountProject, CalendarEvent } from "../types";

export interface ProjectIndex {
  /** Airtable record id (action item or meeting) -> its top-level project. */
  byRecord: Map<string, AccountProject>;
  /** AccountProject id -> top-level project (a goal resolves to its parent, an orphan goal is absent). */
  byProjectId: Map<number, AccountProject>;
}

function byPosition(a: AccountProject, b: AccountProject): number {
  return (a.position ?? 0) - (b.position ?? 0) || a.id - b.id;
}

/**
 * Index the account's projects and goals. Deterministic: when an id sits under several
 * projects/goals, the first by `position` (then id) wins. Pass only ONE account's
 * projects; other accounts' rows are the caller's to leave out.
 */
export function buildProjectIndex(accountProjects: AccountProject[]): ProjectIndex {
  const sorted = [...accountProjects].sort(byPosition);
  const topLevel = sorted.filter((p) => p.kind !== "goal");

  // A goal's parent is a real project (never another goal, so no cycle is possible).
  const parentOfGoal = new Map<number, AccountProject>();
  for (const project of topLevel) {
    for (const gid of project.goal_ids ?? []) {
      const goalId = Number(gid);
      if (Number.isFinite(goalId) && !parentOfGoal.has(goalId)) parentOfGoal.set(goalId, project);
    }
  }

  const byProjectId = new Map<number, AccountProject>();
  for (const p of sorted) {
    const top = p.kind === "goal" ? parentOfGoal.get(p.id) : p;
    if (top) byProjectId.set(p.id, top);
  }

  const byRecord = new Map<string, AccountProject>();
  for (const p of sorted) {
    const top = byProjectId.get(p.id);
    if (!top) continue;
    for (const id of [...(p.action_ids ?? []), ...(p.meeting_ids ?? [])]) {
      if (id && !byRecord.has(id)) byRecord.set(id, top);
    }
  }
  return { byRecord, byProjectId };
}

/** The project an action item is filed under (goal -> parent), or null. */
export function filedProjectForActionItem(airtableId: string, index: ProjectIndex): AccountProject | null {
  return index.byRecord.get(airtableId) ?? null;
}

/** The project a calendar event / meeting row is filed under, or null. */
export function filedProjectForEvent(
  event: Pick<CalendarEvent, "project" | "agentpm_airtable_id">,
  index: ProjectIndex,
): AccountProject | null {
  if (event.project != null) {
    const direct = index.byProjectId.get(event.project);
    if (direct) return direct;
  }
  if (event.agentpm_airtable_id) return index.byRecord.get(event.agentpm_airtable_id) ?? null;
  return null;
}
