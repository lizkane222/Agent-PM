import { describe, it, expect } from "vitest";
import { dedupeAccountMeetings } from "../accountMeetingOverlay";
import type { CalendarEvent } from "../../types";

const ev = (o: Partial<CalendarEvent>): CalendarEvent => ({
  id: 1, owner: 1, owner_username: "", account: null, account_name: null,
  google_event_id: "g1", title: "Sync", description: "", location: "",
  start_datetime: "2026-11-12T20:00:00Z", end_datetime: "2026-11-12T20:30:00Z",
  all_day: false, status: "confirmed", attendees: [], meet_link: "",
  calendar_id: "primary", is_synced: true, agentpm_airtable_id: "",
  created_at: "", updated_at: "", ...o,
} as CalendarEvent);

const synth = (o: Partial<CalendarEvent> = {}) => ev({
  id: -5, google_event_id: "airtable-meeting-recA", calendar_id: "account-15",
  end_datetime: "2026-11-12T21:00:00Z", owner_username: "RDC", ...o,
});

describe("dedupeAccountMeetings", () => {
  it("drops a meeting block whose real event is already shown (matched by airtable id)", () => {
    const real = ev({ id: 10, title: "Renamed in Google", agentpm_airtable_id: "recA" });
    expect(dedupeAccountMeetings([synth()], [real], [real])).toEqual([]);
  });

  it("drops it when matched by title and start minute", () => {
    const real = ev({ id: 10 });
    expect(dedupeAccountMeetings([synth()], [real], [real])).toEqual([]);
  });

  it("keeps a block with no real counterpart", () => {
    const s = synth({ title: "Only in Airtable" });
    expect(dedupeAccountMeetings([s], [ev({ id: 10 })], [])).toEqual([s]);
  });

  it("keeps a block whose real event is not shown, using the real length", () => {
    const real = ev({ id: 10, agentpm_airtable_id: "recA" });
    const [out] = dedupeAccountMeetings([synth()], [real], []);
    expect(out.end_datetime).toBe("2026-11-12T20:30:00Z");
  });

  it("ignores cancelled and all-day real events", () => {
    const s = synth();
    const cancelled = ev({ id: 10, status: "cancelled", agentpm_airtable_id: "recA" });
    expect(dedupeAccountMeetings([s], [cancelled], [cancelled])).toEqual([s]);
  });
});
