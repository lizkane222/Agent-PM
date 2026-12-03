/**
 * JWT authentication helpers.
 *
 * The ACCESS token lives only in this module's memory: never in localStorage/sessionStorage, a URL or a
 * log line, so an XSS payload cannot lift a long-lived credential from storage. The REFRESH token is an
 * HttpOnly cookie the server sets (page JavaScript cannot read it); `refreshAccessToken()` exchanges it
 * for a new access token. After a page load the memory is empty, so the app calls refresh first.
 *
 * Import `authHeaders()` to attach the Bearer token to a manual fetch call; the axios client (api.ts)
 * adds the header automatically via an interceptor.
 */

import axios from "axios";
import type { TokenPair } from "../types";
import { track, reset as analyticsReset } from "./analytics";
import { decodeJwtPayload, isTokenExpired } from "twilio-agent-pm-shared";
export { decodeJwtPayload, isTokenExpired };

const BASE_URL = import.meta.env["VITE_API_BASE_URL"] ?? "/api/v1";

/** Sent on every cookie-based call; the server refuses a cookie refresh/logout without it (CSRF guard). */
const CSRF_HEADERS = { "X-Requested-With": "AgentPM" } as const;

/** Keys older versions wrote tokens under. Discarded on load: existing sessions simply sign in again. */
const LEGACY_TOKEN_KEYS = ["agentpm_access", "agentpm_refresh"];

let accessToken: string | null = null;

/** Remove tokens an older build left in browser storage. Safe to call repeatedly. */
export function purgeLegacyTokens(): void {
  try {
    for (const key of LEGACY_TOKEN_KEYS) {
      localStorage.removeItem(key);
      sessionStorage.removeItem(key);
    }
  } catch {
    // Storage may be unavailable (private mode / sandbox): nothing to purge.
  }
}

purgeLegacyTokens();

// ── Memory helpers ────────────────────────────────────────────────────────────

export function getAccessToken(): string | null {
  return accessToken ?? testSessionToken();
}

/**
 * Test builds only (Vite replaces MODE at build time, so this is dead code in production). Tests that
 * call vi.resetModules() get a fresh copy of this module with an empty in-memory token; the old
 * localStorage tokens survived that, an in-memory one cannot. test/setup.ts seeds a signed-in session
 * here so such tests still start signed in.
 */
function testSessionToken(): string | null {
  if (import.meta.env.MODE !== "test") return null;
  return (globalThis as { __TEST_ACCESS_TOKEN__?: string }).__TEST_ACCESS_TOKEN__ ?? null;
}

/** Keep the access token in memory. A `refresh` member, if present, is ignored: the cookie owns it. */
export function storeTokens(tokens: Pick<TokenPair, "access"> & Partial<TokenPair>): void {
  accessToken = tokens.access;
}

export function clearTokens(): void {
  accessToken = null;
  if (import.meta.env.MODE === "test") delete (globalThis as { __TEST_ACCESS_TOKEN__?: string }).__TEST_ACCESS_TOKEN__;
  purgeLegacyTokens();
}

// ── Auth API calls ────────────────────────────────────────────────────────────

export async function login(
  username: string,
  password: string
): Promise<TokenPair> {
  const { data } = await axios.post<TokenPair>(
    `${BASE_URL}/auth/token/`,
    { username, password },
    { withCredentials: true }
  );
  storeTokens(data);
  track("Signed In", { method: "password" });
  return data;
}

// Single in-flight refresh promise — prevents parallel callers from rotating
// the refresh cookie twice (ROTATE_REFRESH_TOKENS=True blacklists on first use).
let _refreshInFlight: Promise<string> | null = null;

export async function refreshAccessToken(): Promise<string> {
  if (_refreshInFlight) return _refreshInFlight;

  // Use raw axios (not apiClient) to avoid triggering the request interceptor,
  // which would itself attempt another token refresh. The refresh token is the
  // HttpOnly cookie, so the body is empty.
  _refreshInFlight = axios
    .post<{ access: string }>(`${BASE_URL}/auth/token/refresh/`, {}, { withCredentials: true, headers: CSRF_HEADERS })
    .then(({ data }) => {
      accessToken = data.access;
      return data.access;
    })
    .finally(() => { _refreshInFlight = null; });

  return _refreshInFlight;
}

export async function logout(): Promise<void> {
  track("Signed Out");
  analyticsReset();
  clearTokens();
  // Blacklists the refresh token and clears the cookie. Failure must not trap the user in a session.
  await axios
    .post(`${BASE_URL}/auth/logout/`, {}, { withCredentials: true, headers: CSRF_HEADERS })
    .catch(() => undefined);
  // Redirect handled by the caller.
}

// ── Header helper ─────────────────────────────────────────────────────────────

export function authHeaders(): Record<string, string> {
  const token = getAccessToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export function getCurrentUser() {
  const token = getAccessToken();
  if (!token || isTokenExpired(token)) return null;
  const payload = decodeJwtPayload(token);
  return {
    id: payload["user_id"] as number,
    username: payload["username"] as string,
    email: (payload["email"] as string) ?? "",
  };
}
