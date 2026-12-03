import { render, screen } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { http, HttpResponse } from "msw";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { server } from "../test/msw-server";
import { RequireAuth } from "../App";
import { clearTokens, getAccessToken } from "../lib/auth";

// The real app shell pulls in every provider; the bootstrap logic is what is under test.
vi.mock("../components/Layout", () => ({ default: () => null }));

function renderGuard() {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <Routes>
        <Route path="/login" element={<div>login page</div>} />
        <Route path="/" element={<RequireAuth><div>secret</div></RequireAuth>} />
      </Routes>
    </MemoryRouter>
  );
}

const b64 = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, "");
const TOKEN = `${b64({ alg: "none" })}.${b64({ exp: Math.floor(Date.now() / 1000) + 3600 })}.sig`;

describe("RequireAuth bootstrap", () => {
  beforeEach(() => clearTokens());
  it("with no session (refresh refused) goes to login", async () => {
    renderGuard();
    expect(await screen.findByText("login page")).toBeInTheDocument();
    expect(getAccessToken()).toBeNull();
  });

  it("with a valid refresh cookie obtains an in-memory token before rendering", async () => {
    let calls = 0;
    server.use(http.post("/api/v1/auth/token/refresh/", () => { calls += 1; return HttpResponse.json({ access: TOKEN }); }));
    renderGuard();
    await vi.waitFor(() => expect(getAccessToken()).toBe(TOKEN));
    expect(calls).toBe(1);
    expect(JSON.stringify({ ...localStorage })).not.toContain(TOKEN);
  });
});
