/**
 * Live activity feed over the app's own authenticated WebSocket (`/ws/activity-feed/`).
 *
 * The server puts each socket in the group for the signed-in user only, so this carries
 * nothing about anyone else. (It replaced twilio-sync, whose service-wide token could read
 * every user's feed.)
 *
 * Reconnects with backoff. Every attempt asks `getToken` again, so a rotated access token is
 * picked up. A 4401 close (unauthenticated) stops retrying; so does having no token.
 */
import { useEffect, useState } from "react";
import { getAccessToken } from "./auth";
import type { AgentActivityEvent } from "../types";

export const FEED_AUTH_CLOSE_CODE = 4401;
const BASE_DELAY_MS = 1000;
const MAX_DELAY_MS = 30000;

export type TokenSource = () => string | null | Promise<string | null>;

export interface FeedConnection {
  close: () => void;
}

export function connectActivityFeed(
  getToken: TokenSource,
  handlers: {
    onEvent: (e: AgentActivityEvent) => void;
    onStatus?: (s: "connecting" | "open" | "closed" | "unauthorized") => void;
  },
): FeedConnection {
  let ws: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;
  let attempt = 0;

  const open = async () => {
    if (stopped) return;
    handlers.onStatus?.("connecting");
    const token = await getToken();
    if (stopped) return;
    if (!token) {
      handlers.onStatus?.("unauthorized");
      return;
    }
    const base = window.location.origin.replace(/^http/, "ws");
    ws = new WebSocket(`${base}/ws/activity-feed/?token=${encodeURIComponent(token)}`);
    ws.onopen = () => {
      attempt = 0;
      handlers.onStatus?.("open");
    };
    ws.onmessage = (m) => {
      try {
        const msg = JSON.parse(String(m.data));
        if (msg?.type === "activity" && msg.event) handlers.onEvent(msg.event as AgentActivityEvent);
      } catch {
        /* ignore malformed frames */
      }
    };
    ws.onclose = (ev) => {
      ws = null;
      if (stopped) return;
      if (ev.code === FEED_AUTH_CLOSE_CODE) {
        handlers.onStatus?.("unauthorized");
        return;
      }
      handlers.onStatus?.("closed");
      const delay = Math.min(MAX_DELAY_MS, BASE_DELAY_MS * 2 ** attempt++);
      timer = setTimeout(open, delay);
    };
  };

  void open();

  return {
    close() {
      stopped = true;
      if (timer) clearTimeout(timer);
      if (ws) {
        ws.onclose = null;
        ws.close();
      }
    },
  };
}

/** Latest `maxItems` events, oldest first. */
export function useActivityFeed(
  maxItems = 50,
  getToken: TokenSource = getAccessToken,
): { items: AgentActivityEvent[]; isLoading: boolean; error: Error | null } {
  const [items, setItems] = useState<AgentActivityEvent[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);

  useEffect(() => {
    const conn = connectActivityFeed(getToken, {
      onEvent: (e) => setItems((prev) => [...prev, e].slice(-maxItems)),
      onStatus: (s) => {
        if (s === "open") {
          setIsLoading(false);
          setError(null);
        } else if (s === "unauthorized") {
          setIsLoading(false);
          setError(new Error("Not signed in"));
        }
      },
    });
    return () => conn.close();
  }, [maxItems, getToken]);

  return { items, isLoading, error };
}
