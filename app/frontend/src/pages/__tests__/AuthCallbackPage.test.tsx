import { render, screen } from "@testing-library/react";
import { describe, it, expect, beforeEach } from "vitest";
import { http, HttpResponse } from "msw";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { server } from "../../test/msw-server";
import AuthCallbackPage from "../AuthCallbackPage";
import { clearTokens, getAccessToken } from "../../lib/auth";

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/auth/callback"]}>
      <Routes>
        <Route path="/auth/callback" element={<AuthCallbackPage />} />
        <Route path="/" element={<div>home</div>} />
        <Route path="/login" element={<div>login page</div>} />
      </Routes>
    </MemoryRouter>
  );
}

describe("AuthCallbackPage", () => {
  beforeEach(() => clearTokens());
  it("exchanges the refresh cookie for an in-memory access token and goes home", async () => {
    let sent: { body: unknown; header: string | null } | null = null;
    server.use(
      http.post("/api/v1/auth/token/refresh/", async ({ request }) => {
        sent = { body: await request.json(), header: request.headers.get("x-requested-with") };
        return HttpResponse.json({ access: "AAA" });
      })
    );
    renderPage();
    expect(await screen.findByText("home")).toBeInTheDocument();
    expect(getAccessToken()).toBe("AAA");
    expect(sent).toEqual({ body: {}, header: "AgentPM" });
    expect(JSON.stringify({ ...localStorage })).not.toContain("AAA");
  });

  it("ignores any token placed in the URL fragment", async () => {
    window.history.replaceState(null, "", "/auth/callback#access=URLTOKEN&refresh=URLREFRESH");
    renderPage();
    expect(await screen.findByText("login page")).toBeInTheDocument(); // default handler: no cookie -> 401
    expect(getAccessToken()).toBeNull();
    window.history.replaceState(null, "", "/");
  });

  it("sends the user back to login when the cookie is missing or dead", async () => {
    renderPage();
    expect(await screen.findByText("login page")).toBeInTheDocument();
    expect(getAccessToken()).toBeNull();
  });
});
