import type { CalendarEvent } from "../types";

/**
 * The calendar's Accounts view draws a block for every Airtable meeting row so meetings that
 * never reached the calendar still show. Most of them DO have a real calendar event (the
 * sync creates one `AirtableMeeting` per calendar event), so drawing both showed each meeting
 * twice, the second one with a made-up 1-hour length (`duration` is 0 for synced meetings).
 */

const AIRTABLE_PREFIX = "airtable-meeting-";

const minute = (iso: string) => {
  const t = new Date(iso).getTime();
  return Number.isNaN(t) ? "" : String(Math.floor(t / 60_000));
};
const titleKey = (s: string) => s.trim().toLowerCase().replace(/\s+/g, " ");

/** Index of real calendar events by the two ways a meeting row can point at one. */
export function indexRealEvents(real: CalendarEvent[]) {
  const byAirtableId = new Map<string, CalendarEvent>();
  const byTitleStart = new Map<string, CalendarEvent>();
  for (const e of real) {
    if (e.all_day || e.status === "cancelled") continue;
    if (e.agentpm_airtable_id && !byAirtableId.has(e.agentpm_airtable_id)) {
      byAirtableId.set(e.agentpm_airtable_id, e);
    }
    const k = `${titleKey(e.title)}|${minute(e.start_datetime)}`;
    if (!byTitleStart.has(k)) byTitleStart.set(k, e);
  }
  return { byAirtableId, byTitleStart };
}

/** The real calendar event a synthesized meeting block duplicates, if any. */
export function realEventFor(
  synth: CalendarEvent,
  index: ReturnType<typeof indexRealEvents>
): CalendarEvent | undefined {
  const airtableId = synth.google_event_id.startsWith(AIRTABLE_PREFIX)
    ? synth.google_event_id.slice(AIRTABLE_PREFIX.length)
    : "";
  return (
    (airtableId ? index.byAirtableId.get(airtableId) : undefined) ??
    index.byTitleStart.get(`${titleKey(synth.title)}|${minute(synth.start_datetime)}`)
  );
}

/**
 * Meeting blocks to add to the Accounts view. One that duplicates a real event already on the
 * grid is dropped; one that duplicates a real event the view is NOT showing (e.g. not linked
 * to an account) is kept but takes that event's real length instead of the 1-hour guess.
 *
 * @param all   every real event the page holds (decides whether a duplicate exists)
 * @param shown the real events this view actually draws
 */
export function dedupeAccountMeetings(
  synth: CalendarEvent[],
  all: CalendarEvent[],
  shown: CalendarEvent[]
): CalendarEvent[] {
  const allIdx = indexRealEvents(all);
  const shownIds = new Set(shown.map((e) => e.id));
  const out: CalendarEvent[] = [];
  for (const s of synth) {
    const real = realEventFor(s, allIdx);
    if (!real) { out.push(s); continue; }
    if (shownIds.has(real.id)) continue;
    out.push({ ...s, end_datetime: real.end_datetime });
  }
  return out;
}
