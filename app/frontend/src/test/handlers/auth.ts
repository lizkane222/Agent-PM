import { http, HttpResponse } from "msw";

/**
 * Default: no signed-in cookie, so a refresh is refused (401), exactly like a logged-out browser. A test that
 * wants a session overrides it with server.use(http.post(...)) or seeds the in-memory token via storeTokens().
 */
export const authHandlers = [
  http.post("/api/v1/auth/token/refresh/", () => HttpResponse.json({ detail: "no session" }, { status: 401 })),
  http.post("/api/v1/auth/logout/", () => new HttpResponse(null, { status: 204 })),
];
