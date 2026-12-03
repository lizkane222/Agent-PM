import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { connectActivityFeed, FEED_AUTH_CLOSE_CODE } from "../activityFeed";

class FakeWS {
  static all: FakeWS[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((m: { data: string }) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  closed = false;
  constructor(public url: string) { FakeWS.all.push(this); }
  close() { this.closed = true; }
}

const flush = () => Promise.resolve().then(() => Promise.resolve());

describe("connectActivityFeed", () => {
  beforeEach(() => { FakeWS.all = []; vi.useFakeTimers(); vi.stubGlobal("WebSocket", FakeWS); });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

  it("connects with the token and delivers activity frames", async () => {
    const onEvent = vi.fn();
    connectActivityFeed(() => "tok 1", { onEvent });
    await flush();
    expect(FakeWS.all[0].url).toContain("/ws/activity-feed/?token=tok%201");
    FakeWS.all[0].onmessage!({ data: JSON.stringify({ type: "activity", event: { id: 1 } }) });
    FakeWS.all[0].onmessage!({ data: "not json" });
    expect(onEvent).toHaveBeenCalledTimes(1);
  });

  it("reconnects with backoff and re-reads the token each time", async () => {
    const getToken = vi.fn().mockReturnValueOnce("a").mockReturnValueOnce("b");
    connectActivityFeed(getToken, { onEvent: vi.fn() });
    await flush();
    FakeWS.all[0].onclose!({ code: 1006 });
    await vi.advanceTimersByTimeAsync(1000);
    expect(FakeWS.all).toHaveLength(2);
    expect(FakeWS.all[1].url).toContain("token=b");
  });

  it("stops on close code 4401", async () => {
    const onStatus = vi.fn();
    connectActivityFeed(() => "a", { onEvent: vi.fn(), onStatus });
    await flush();
    FakeWS.all[0].onclose!({ code: FEED_AUTH_CLOSE_CODE });
    await vi.advanceTimersByTimeAsync(60000);
    expect(FakeWS.all).toHaveLength(1);
    expect(onStatus).toHaveBeenLastCalledWith("unauthorized");
  });

  it("does not connect without a token, and close() stops retries", async () => {
    connectActivityFeed(() => null, { onEvent: vi.fn() });
    await flush();
    expect(FakeWS.all).toHaveLength(0);
    const c = connectActivityFeed(() => "a", { onEvent: vi.fn() });
    await flush();
    c.close();
    expect(FakeWS.all[0].closed).toBe(true);
    await vi.advanceTimersByTimeAsync(60000);
    expect(FakeWS.all).toHaveLength(1);
  });
});
