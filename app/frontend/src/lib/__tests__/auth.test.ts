import { describe, it, expect, vi, beforeEach } from "vitest";
import { http, HttpResponse } from "msw";
import { server } from "../../test/msw-server";
import { apiClient } from "../api";
import { clearTokens, getAccessToken, login, logout, purgeLegacyTokens, refreshAccessToken, storeTokens } from "../auth";

const b64 = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, "");
const jwt = (expIn: number) => `${b64({ alg: "none" })}.${b64({ exp: Math.floor(Date.now() / 1000) + expIn })}.sig`;
const SECRET = "sekret-access-token";
const everythingStored = () =>
  JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage });

describe("auth: tokens live in memory only", () => {
  it("storeTokens keeps the access token in memory and writes nothing to browser storage", () => {
    storeTokens({ access: SECRET, refresh: "sekret-refresh" });
    expect(getAccessToken()).toBe(SECRET);
    expect([...Object.keys(localStorage), ...Object.keys(sessionStorage)].filter((k) => /access|refresh|token|jwt/i.test(k))).toEqual([]);
    expect(everythingStored()).not.toContain("sekret");
  });

  it("login stores the token in memory only", async () => {
    server.use(http.post("/api/v1/auth/token/", () => HttpResponse.json({ access: SECRET, refresh: "sekret-refresh" })));
    await login("u", "p");
    expect(getAccessToken()).toBe(SECRET);
    expect(everythingStored()).not.toContain("sekret");
  });

  it("purges tokens an older build left in storage", () => {
    localStorage.setItem("agentpm_access", "old-a");
    localStorage.setItem("agentpm_refresh", "old-r");
    sessionStorage.setItem("agentpm_access", "old-a");
    purgeLegacyTokens();
    expect(localStorage.getItem("agentpm_access")).toBeNull();
    expect(localStorage.getItem("agentpm_refresh")).toBeNull();
    expect(sessionStorage.getItem("agentpm_access")).toBeNull();
  });

  it("purges legacy tokens when the module loads", async () => {
    localStorage.setItem("agentpm_access", "old-a");
    vi.resetModules();
    await import("../auth");
    expect(localStorage.getItem("agentpm_access")).toBeNull();
  });
});

describe("auth: refresh by cookie", () => {
  beforeEach(() => clearTokens());
  it("posts an empty body with credentials and the CSRF header, and keeps only the access token", async () => {
    let seen: { body: unknown; xrw: string | null } | null = null;
    server.use(
      http.post("/api/v1/auth/token/refresh/", async ({ request }) => {
        seen = { body: await request.json(), xrw: request.headers.get("x-requested-with") };
        return HttpResponse.json({ access: SECRET, refresh: "rotated-refresh" });
      })
    );
    expect(await refreshAccessToken()).toBe(SECRET);
    expect(seen).toEqual({ body: {}, xrw: "AgentPM" });
    expect(getAccessToken()).toBe(SECRET);
    expect(everythingStored()).not.toContain("rotated-refresh");
  });

  it("is single-flight: parallel callers share one request", async () => {
    let calls = 0;
    server.use(http.post("/api/v1/auth/token/refresh/", () => { calls += 1; return HttpResponse.json({ access: SECRET }); }));
    await Promise.all([refreshAccessToken(), refreshAccessToken(), refreshAccessToken()]);
    expect(calls).toBe(1);
  });

  it("rejects when there is no session", async () => {
    await expect(refreshAccessToken()).rejects.toBeTruthy();
    expect(getAccessToken()).toBeNull();
  });
});

describe("auth: logout", () => {
  it("clears memory and calls the endpoint so the cookie is cleared and the token blacklisted", async () => {
    storeTokens({ access: SECRET });
    let hit: string | null = null;
    server.use(http.post("/api/v1/auth/logout/", ({ request }) => { hit = request.headers.get("x-requested-with"); return new HttpResponse(null, { status: 204 }); }));
    await logout();
    expect(getAccessToken()).toBeNull();
    expect(hit).toBe("AgentPM");
  });

  it("still signs out locally when the server is unreachable", async () => {
    storeTokens({ access: SECRET });
    server.use(http.post("/api/v1/auth/logout/", () => HttpResponse.error()));
    await logout();
    expect(getAccessToken()).toBeNull();
  });
});

describe("apiClient + in-memory token", () => {
  it("refreshes from the cookie before the first request after a reload, then sends Bearer", async () => {
    let auth: string | null = null;
    server.use(
      http.post("/api/v1/auth/token/refresh/", () => HttpResponse.json({ access: SECRET })),
      http.get("/api/v1/probe/", ({ request }) => { auth = request.headers.get("authorization"); return HttpResponse.json({ ok: true }); })
    );
    clearTokens();
    await apiClient.get("/probe/");
    expect(auth).toBe(`Bearer ${SECRET}`);
    expect(everythingStored()).not.toContain(SECRET);
  });

  it("retries a 401 exactly once through a cookie refresh", async () => {
    storeTokens({ access: jwt(3600) }); // looks valid, but the server has revoked it
    let refreshes = 0;
    let probes = 0;
    server.use(
      http.post("/api/v1/auth/token/refresh/", () => { refreshes += 1; return HttpResponse.json({ access: "fresh" }); }),
      http.get("/api/v1/probe/", ({ request }) => {
        probes += 1;
        return request.headers.get("authorization") === "Bearer fresh"
          ? HttpResponse.json({ ok: true })
          : new HttpResponse(null, { status: 401 });
      })
    );
    const r = await apiClient.get("/probe/");
    expect(r.data).toEqual({ ok: true });
    expect(probes).toBe(2);
    expect(refreshes).toBeGreaterThanOrEqual(1);
  });
});
