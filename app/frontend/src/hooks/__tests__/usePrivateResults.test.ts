import { renderHook, waitFor, act } from "@testing-library/react";
import { describe, it, expect } from "vitest";
import { http, HttpResponse } from "msw";
import { server } from "../../test/msw-server";
import { mockPrivateResult } from "../../test/handlers/agents";
import { usePrivateResults } from "../usePrivateResults";

const URL = "/api/v1/agents/sessions/7/private-results/";

describe("usePrivateResults", () => {
  it("loads a session's results (loading state first)", async () => {
    server.use(http.get(URL, () => HttpResponse.json({ results: [mockPrivateResult({ message_id: 3 })] })));
    const { result } = renderHook(() => usePrivateResults(7));
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data).toHaveLength(1);
    expect(result.current.data[0]!.message_id).toBe(3);
  });

  it("makes no request without a session", async () => {
    let hits = 0;
    server.use(http.get(/private-results/, () => { hits++; return HttpResponse.json({ results: [] }); }));
    const { result } = renderHook(() => usePrivateResults(null));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data).toEqual([]);
    expect(hits).toBe(0);
  });

  it("surfaces an error", async () => {
    server.use(http.get(URL, () => HttpResponse.error()));
    const { result } = renderHook(() => usePrivateResults(7));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).not.toBeNull();
    expect(result.current.data).toEqual([]);
  });

  it("refetches", async () => {
    let n = 0;
    server.use(http.get(URL, () => { n++; return HttpResponse.json({ results: n > 1 ? [mockPrivateResult()] : [] }); }));
    const { result } = renderHook(() => usePrivateResults(7));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data).toHaveLength(0);
    act(() => result.current.refetch());
    await waitFor(() => expect(result.current.data).toHaveLength(1));
  });

  it("forget calls DELETE then refetches", async () => {
    const deleted: string[] = [];
    let live = [mockPrivateResult({ id: "a" }), mockPrivateResult({ id: "b" })];
    server.use(
      http.get(URL, () => HttpResponse.json({ results: live })),
      http.delete("/api/v1/agents/private-results/:id/", ({ params }) => {
        deleted.push(String(params["id"]));
        live = live.filter((r) => r.id !== params["id"]);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const { result } = renderHook(() => usePrivateResults(7));
    await waitFor(() => expect(result.current.data).toHaveLength(2));
    await act(async () => { await result.current.forget("a"); });
    expect(deleted).toEqual(["a"]);
    await waitFor(() => expect(result.current.data.map((r) => r.id)).toEqual(["b"]));
  });

  it("forget re-throws a failure and does not refetch", async () => {
    server.use(
      http.get(URL, () => HttpResponse.json({ results: [mockPrivateResult()] })),
      http.delete("/api/v1/agents/private-results/:id/", () => new HttpResponse(null, { status: 404 })),
    );
    const { result } = renderHook(() => usePrivateResults(7));
    await waitFor(() => expect(result.current.data).toHaveLength(1));
    await expect(result.current.forget("pr-1")).rejects.toBeTruthy();
    expect(result.current.data).toHaveLength(1);
  });

  it("hides the previous session's tables while a new session loads", async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((r) => { release = r; });
    server.use(
      http.get("/api/v1/agents/sessions/1/private-results/", () => HttpResponse.json({ results: [mockPrivateResult({ id: "from-1" })] })),
      http.get("/api/v1/agents/sessions/2/private-results/", async () => { await gate; return HttpResponse.json({ results: [mockPrivateResult({ id: "from-2" })] }); }),
    );
    const { result, rerender } = renderHook(({ id }) => usePrivateResults(id), { initialProps: { id: 1 } });
    await waitFor(() => expect(result.current.data.map((r) => r.id)).toEqual(["from-1"]));
    rerender({ id: 2 });
    expect(result.current.data).toEqual([]);
    release();
    await waitFor(() => expect(result.current.data.map((r) => r.id)).toEqual(["from-2"]));
  });
});
