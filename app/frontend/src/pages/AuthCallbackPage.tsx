import { useEffect, useState } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { refreshAccessToken } from "../lib/auth";
import { track } from "../lib/analytics";

/**
 * Landing page for "Sign in with Google". The backend has already set the HttpOnly refresh cookie and
 * redirected here with NO token in the URL. Exchange the cookie for an in-memory access token, then go home.
 */
export default function AuthCallbackPage() {
  const navigate = useNavigate();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    refreshAccessToken()
      .then(() => {
        if (cancelled) return;
        track("Signed In", { method: "google" });
        navigate("/", { replace: true });
      })
      .catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (failed) return <Navigate to="/login?error=verification_failed" replace />;
  return null;
}
