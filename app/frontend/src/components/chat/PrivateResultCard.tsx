/**
 * A table the agent kept out of Claude, shown to the user only.
 *
 * Cells are always rendered as text (React escapes them; nothing here uses innerHTML). The data
 * lives in component state only: it is never written to storage, logged, or added to the
 * conversation text.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { agentApi } from "../../lib/api";
import {
  cellText, columnCommaList, columnLines, columnValues, daysLeft, filterRows, looksLikeEmail, safeFileName, toTsv,
} from "../../lib/privateResultFormat";
import type { PrivateResult } from "../../types/agents";

const box: CSSProperties = {
  border: "1px solid var(--border-subtle, #e5e7eb)", borderRadius: 10, background: "var(--surface-card, #fff)",
  color: "var(--text-primary, #111)", fontSize: "0.8125rem", width: "100%", maxWidth: "100%", minWidth: 0,
  overflow: "hidden", userSelect: "text",
};
const btn: CSSProperties = {
  padding: "4px 10px", borderRadius: 6, border: "1px solid var(--border-subtle-2, #d1d5db)", background: "transparent",
  color: "var(--text-primary, #111)", cursor: "pointer", fontSize: "0.75rem", fontWeight: 600, fontFamily: "inherit",
};
const muted: CSSProperties = { color: "var(--text-secondary, #666)", fontSize: "0.75rem" };

function LockIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="4" y="11" width="16" height="10" rx="2" /><path d="M8 11V7a4 4 0 0 1 8 0v4" />
    </svg>
  );
}

export interface PrivateResultCardProps {
  result: PrivateResult;
  /** Forget it on the server (and refresh whatever lists it). Rejects on failure. */
  onForget?: (id: string) => Promise<void>;
}

export default function PrivateResultCard({ result, onForget }: PrivateResultCardProps) {
  const [rows, setRows] = useState(result.rows);
  const [query, setQuery] = useState("");
  const [removed, setRemoved] = useState(false);
  const [note, setNote] = useState("");
  const [loadingRows, setLoadingRows] = useState(false);
  const [fullyLoaded, setFullyLoaded] = useState(false);
  const [showColumns, setShowColumns] = useState(false);
  const [busy, setBusy] = useState<"csv" | "forget" | null>(null);
  const autoLoaded = useRef(false);

  const loadRows = useCallback(async () => {
    setLoadingRows(true); setNote("");
    try {
      const { data } = await agentApi.getPrivateResult(result.id);
      setRows(data.rows ?? []);
      setFullyLoaded(true);
    } catch {
      setNote("Couldn't load the rows. They may have expired.");
    } finally { setLoadingRows(false); }
  }, [result.id]);

  // The server leaves rows out when there are more than it sends inline: fetch them over REST.
  useEffect(() => {
    if (result.truncated && result.rows.length === 0 && !autoLoaded.current) {
      autoLoaded.current = true;
      void loadRows();
    }
  }, [result.truncated, result.rows.length, loadRows]);

  const shown = useMemo(() => filterRows({ columns: result.columns, rows }, query), [result.columns, rows, query]);
  const left = daysLeft(result.expires_at);
  const more = rows.length < result.row_count;

  async function copy(text: string, what: string) {
    try {
      await navigator.clipboard.writeText(text);
      setNote(`Copied ${what}.`);
    } catch {
      setNote("Couldn't copy. Select the text in the table and copy it instead.");
    }
  }

  async function download() {
    setBusy("csv"); setNote("");
    try {
      const { data } = await agentApi.exportPrivateResult(result.id);
      const url = URL.createObjectURL(data);
      const a = document.createElement("a");
      a.href = url; a.download = safeFileName(result.title);
      document.body.appendChild(a); a.click(); a.remove();
      URL.revokeObjectURL(url);
    } catch {
      setNote("Couldn't download the CSV. It may have expired.");
    } finally { setBusy(null); }
  }

  async function forget() {
    setBusy("forget"); setNote("");
    try {
      if (onForget) await onForget(result.id); else await agentApi.deletePrivateResult(result.id);
      setRemoved(true); setRows([]);
    } catch {
      setNote("Couldn't remove it. Try again.");
    } finally { setBusy(null); }
  }

  if (removed) {
    return (
      <div data-testid="private-result-removed" style={{ ...box, padding: "10px 14px", ...muted }}>
        Removed. {result.title} is no longer stored.
      </div>
    );
  }

  const n = shown.length;
  return (
    <section data-testid="private-result" aria-label={`${result.title} (private)`} style={box}>
      <div style={{ padding: "10px 14px", display: "flex", flexDirection: "column", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "baseline", gap: 8, flexWrap: "wrap" }}>
          <strong style={{ fontSize: "0.875rem" }}>{result.title}</strong>
          <span style={muted}>{result.row_count.toLocaleString("en-US")} row{result.row_count === 1 ? "" : "s"}</span>
        </div>
        <div style={{ ...muted, display: "flex", alignItems: "center", gap: 6 }}>
          <LockIcon />
          <span>Shown to you only — Claude can't see this</span>
          {left !== null && <span>· Kept for {left} day{left === 1 ? "" : "s"}</span>}
        </div>

        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <button type="button" style={btn} onClick={() => void copy(toTsv({ columns: result.columns, rows: shown }), `${n} row${n === 1 ? "" : "s"}`)}
            title="Copies the rows shown, tab-separated, ready to paste into a sheet">Copy all</button>
          <button type="button" style={btn} aria-expanded={showColumns} onClick={() => setShowColumns((v) => !v)}>Copy column</button>
          <button type="button" style={btn} disabled={busy !== null} onClick={() => void download()}>
            {busy === "csv" ? "Preparing…" : "Download CSV"}
          </button>
          <button type="button" style={btn} disabled={busy !== null} onClick={() => void forget()}
            title="Delete this table from the server now">{busy === "forget" ? "Removing…" : "Forget"}</button>
          <input
            type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Filter rows…"
            aria-label={`Filter ${result.title}`}
            style={{ marginLeft: "auto", minWidth: 120, padding: "4px 8px", borderRadius: 6, fontSize: "0.75rem",
              border: "1px solid var(--border-subtle-2, #d1d5db)", background: "var(--surface-subtle, #f9fafb)", color: "var(--text-primary, #111)" }}
          />
        </div>

        {showColumns && (
          <div role="group" aria-label="Copy a column" style={{ display: "flex", flexDirection: "column", gap: 4, padding: 8, borderRadius: 8,
            background: "var(--surface-subtle, #f9fafb)", border: "1px solid var(--border-subtle, #e5e7eb)" }}>
            {result.columns.map((c) => {
              const count = columnValues(shown, c.key).length;
              return (
                <div key={c.key} style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                  <span style={{ minWidth: 90, fontWeight: 600 }}>{c.label}</span>
                  <button type="button" style={btn} onClick={() => void copy(columnLines(shown, c.key), `${count} ${c.label}`)}
                    aria-label={`Copy ${c.label} column, one per line`}>One per line</button>
                  <button type="button" style={btn} onClick={() => void copy(columnCommaList(shown, c.key), `${c.label}, comma-separated`)}
                    aria-label={`Copy ${c.label} column, comma-separated`}>Comma-separated</button>
                </div>
              );
            })}
          </div>
        )}

        <div role="status" aria-live="polite" style={{ ...muted, minHeight: "1em" }}>{note}</div>
        {(more || loadingRows) && (
          <div style={{ ...muted, display: "flex", gap: 8, alignItems: "center" }}>
            <span>{loadingRows ? "Loading rows…" : `Showing first ${rows.length.toLocaleString("en-US")} of ${result.row_count.toLocaleString("en-US")}`}</span>
            {!loadingRows && !fullyLoaded && (
              <button type="button" style={btn} onClick={() => void loadRows()}>Load all</button>
            )}
            {!loadingRows && fullyLoaded && <span>Download the CSV for the rest.</span>}
          </div>
        )}
      </div>

      {result.columns.length > 0 && (
        <div style={{ maxHeight: 320, overflow: "auto", borderTop: "1px solid var(--border-subtle, #e5e7eb)" }}>
          <table style={{ borderCollapse: "collapse", width: "100%", fontSize: "0.8125rem" }}>
            <thead>
              <tr>
                {result.columns.map((c) => (
                  <th key={c.key} scope="col" style={{ position: "sticky", top: 0, textAlign: "left", padding: "6px 12px", whiteSpace: "nowrap",
                    background: "var(--surface-subtle-2, #f3f4f6)", borderBottom: "1px solid var(--border-subtle, #e5e7eb)", fontWeight: 600 }}>
                    {c.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {shown.map((r, i) => (
                <tr key={i} style={{ borderBottom: "1px solid var(--border-subtle-3, #f3f4f6)" }}>
                  {result.columns.map((c) => {
                    const text = cellText(r[c.key]);
                    return (
                      <td key={c.key} style={{ padding: "5px 12px", maxWidth: 280, overflowWrap: "anywhere", verticalAlign: "top" }}>
                        {looksLikeEmail(text)
                          ? <a href={`mailto:${text}`} rel="noopener noreferrer" style={{ color: "var(--twilio-blue, #0263e0)" }}>{text}</a>
                          : text}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          {shown.length === 0 && (
            <p style={{ ...muted, padding: "10px 14px", margin: 0 }}>
              {rows.length === 0 ? "No rows." : "No rows match your filter."}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
