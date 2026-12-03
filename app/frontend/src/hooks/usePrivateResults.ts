import { useCallback, useRef } from "react";
import { agentApi } from "../lib/api";
import { useResource } from "./useResource";
import type { PrivateResult } from "../types/agents";

/**
 * The tables the agent kept out of Claude for one session. `sessionId` null (no session yet)
 * resolves to an empty list without a request. Forgetting waits for the server, refetches, and
 * re-throws so the caller can say it failed.
 *
 * `data` only ever holds results fetched for the *current* session: after switching sessions the
 * previous session's tables are hidden until the new list lands, so one conversation's data is
 * never drawn in another's.
 */
export function usePrivateResults(sessionId: number | null) {
  const loadedFor = useRef<number | null>(null);
  const resource = useResource<PrivateResult>(
    () => (sessionId === null
      ? Promise.resolve([])
      : agentApi.listPrivateResults(sessionId).then((r) => {
        loadedFor.current = sessionId;
        return r.data.results;
      })),
    [sessionId],
  );
  const { refetch } = resource;

  const forget = useCallback(async (id: string) => {
    await agentApi.deletePrivateResult(id);
    refetch();
  }, [refetch]);

  const data = sessionId !== null && loadedFor.current === sessionId ? resource.data : [];
  return { ...resource, data, forget };
}
