import { describe, it, expect } from "vitest";
import { http, HttpResponse } from "msw";
import { server } from "../../test/msw-server";
import { mockCalendarEvents } from "../../test/handlers/scheduler";
import { convertEventToActionItem, convertEventToActionItemLinked } from "../useConvert";

/** `CalendarEvent.account` is a Django Account id. Sent as an action item's `account` it is read as
 *  an AirtableAccount pk and files the item under whichever account has that number. */
describe("converting an event to an action item never sends the event's Django account id", () => {
  const event = { ...mockCalendarEvents[0], id: 5, account: 18, account_name: "Admin" };

  async function capturePost(run: () => Promise<unknown>) {
    let body: Record<string, unknown> | null = null;
    server.use(
      http.post("/api/v1/airtable/action-items/", async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ airtable_id: "recX", id: 9, task: "t" }, { status: 201 });
      }),
      http.delete("/api/v1/scheduler/events/:id/", () => new HttpResponse(null, { status: 204 })),
      http.patch("/api/v1/scheduler/events/:id/details/", () => HttpResponse.json({})),
    );
    await run();
    return body as unknown as Record<string, unknown>;
  }

  it("convertEventToActionItem sends the name and no account id", async () => {
    const body = await capturePost(() => convertEventToActionItem(event));
    expect(body.account).toBeNull();
    expect(body.account_name).toBe("Admin");
  });

  it("convertEventToActionItemLinked sends the name and no account id", async () => {
    const body = await capturePost(() => convertEventToActionItemLinked(event));
    expect(body.account).toBeNull();
    expect(body.account_name).toBe("Admin");
  });
});
