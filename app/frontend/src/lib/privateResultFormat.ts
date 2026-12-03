import type { PrivateResult, PrivateResultCell } from "../types/agents";

/** A cell as the plain text a person would paste. Never HTML. */
export function cellText(v: PrivateResultCell | undefined): string {
  return v === null || v === undefined ? "" : String(v);
}

const oneLine = (s: string) => s.replace(/[\t\r\n]+/g, " ");

/** Tab-separated, header first: pastes straight into a sheet. */
export function toTsv(result: Pick<PrivateResult, "columns" | "rows">): string {
  const head = result.columns.map((c) => oneLine(c.label)).join("\t");
  const body = result.rows.map((r) => result.columns.map((c) => oneLine(cellText(r[c.key]))).join("\t"));
  return [head, ...body].join("\n");
}

/** The non-empty values of one column, in row order. */
export function columnValues(rows: PrivateResult["rows"], key: string): string[] {
  return rows.map((r) => cellText(r[key]).trim()).filter(Boolean);
}

export function columnLines(rows: PrivateResult["rows"], key: string): string {
  return columnValues(rows, key).join("\n");
}

/** Comma-separated and de-duplicated, for an email "To" field. */
export function columnCommaList(rows: PrivateResult["rows"], key: string): string {
  return [...new Set(columnValues(rows, key))].join(", ");
}

export function looksLikeEmail(v: string): boolean {
  return /^[^\s@<>()[\]\\,;:"?#&%]+@[^\s@<>()[\]\\,;:"?#&%]+\.[^\s@<>()[\]\\,;:"?#&%]+$/.test(v);
}

export function filterRows(result: Pick<PrivateResult, "columns" | "rows">, query: string): PrivateResult["rows"] {
  const q = query.trim().toLowerCase();
  if (!q) return result.rows;
  return result.rows.filter((r) => result.columns.some((c) => cellText(r[c.key]).toLowerCase().includes(q)));
}

/** Whole days until `expiresAt` (at least 0), or null when unknown. */
export function daysLeft(expiresAt: string, now = Date.now()): number | null {
  const t = Date.parse(expiresAt);
  return Number.isNaN(t) ? null : Math.max(0, Math.ceil((t - now) / 86_400_000));
}

export function safeFileName(title: string): string {
  return (title.replace(/[^\w.-]+/g, "_").replace(/^_+|_+$/g, "") || "results").slice(0, 60) + ".csv";
}
