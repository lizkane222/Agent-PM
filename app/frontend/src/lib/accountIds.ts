/**
 * The app has TWO account id spaces, and mixing them files things under the wrong account.
 *
 *  - `airtable`: `AirtableAccount.id` — the only id an action item's `account` field may hold.
 *  - `app`:      `accounts.Account.id` (Django). Accounts that exist only in the app (each user's
 *                "Admin" workspace) carry one of these. The number 18 is a Django account in one
 *                space and GoodInside in the other.
 *
 * Several pickers (the calendar's `allAccountsRef`, AccountsSidebar, the Action Items page's
 * KanbanAccount list) merge both kinds into one list. Every entry in such a list must say which
 * space its id is in (`source`), and an action item's account must be built with
 * `actionItemAccountPayload`, which sends the id ONLY for airtable-sourced entries and always sends
 * the name (the server resolves by name and lets the name win on a mismatch).
 */

export type AccountSource = "airtable" | "app";

export interface AccountOption {
  id: number;
  name: string;
  source: AccountSource;
  /** The Airtable record id (`rec…`) of an airtable-sourced entry; what links it to a Django `Account`. */
  airtableRecordId?: string;
}

/** An entry from `airtableApi.listAccounts` — its id is an AirtableAccount pk. */
export function airtableAccountOption(a: { id: number; name: string; airtable_id?: string }): AccountOption {
  return a.airtable_id
    ? { id: a.id, name: a.name, source: "airtable", airtableRecordId: a.airtable_id }
    : { id: a.id, name: a.name, source: "airtable" };
}

/** An entry from `accountsApi.*` (a Django `Account`) — its id is NOT an AirtableAccount pk. */
export function appAccountOption(a: { id: number; company_name: string }): AccountOption {
  return { id: a.id, name: a.company_name, source: "app" };
}

export interface AccountSelection {
  id?: number | null;
  name?: string | null;
  /** Which id space `id` is in. Missing means unknown, which is treated like "app": no id is sent. */
  source?: AccountSource;
}

export interface ActionItemAccountPayload {
  account: number | null;
  account_name: string | null;
}

/**
 * The `account` / `account_name` pair for an action-item write. The id goes out only when it is
 * known to be an AirtableAccount pk; the name always goes out.
 */
export function actionItemAccountPayload(
  selected: AccountSelection | null | undefined,
): ActionItemAccountPayload {
  if (!selected) return { account: null, account_name: null };
  const name = selected.name?.trim() ? selected.name : null;
  const account = selected.source === "airtable" && selected.id != null ? selected.id : null;
  return { account, account_name: name };
}

/**
 * For call sites whose id is by contract an AirtableAccount pk (a prop or field named
 * `airtableAccountId`, or an `AirtableAccount` row's own `id`). The name rides along.
 */
export function airtableAccountPayload(
  airtableAccountId: number | null | undefined,
  name: string | null | undefined,
): ActionItemAccountPayload {
  return actionItemAccountPayload({ id: airtableAccountId ?? null, name, source: "airtable" });
}

/** Name-only (the id is of unknown or app-only origin, e.g. a CalendarEvent's Django `account`). */
export function accountNameOnlyPayload(name: string | null | undefined): ActionItemAccountPayload {
  return actionItemAccountPayload({ name });
}

/**
 * A React key / form value that is unique across both id spaces. `key={a.id}` collides when an
 * AirtableAccount and an app-only account share a number (GoodInside 18 vs the Admin workspace 18).
 */
export function accountOptionKey(a: { id: number; source?: AccountSource }): string {
  return `${a.source ?? "unknown"}:${a.id}`;
}

/**
 * What an event↔account link (`POST /airtable/categorize/`) sends. The server reads `account_id`
 * as an AirtableAccount pk, so the id goes out only for an airtable-sourced entry; the name always
 * goes out and the server lets it win on a mismatch.
 */
export function categorizeAccountPayload(
  selected: AccountSelection | null | undefined,
): { account_id: number | null; account_name: string } {
  const p = actionItemAccountPayload(selected);
  return { account_id: p.account, account_name: p.account_name ?? "" };
}

// ── Django account ids ────────────────────────────────────────────────────────
// Contacts, artifacts, projects and notes belong to `accounts.Account` (Django). A list entry from
// the mixed picker may carry an AirtableAccount pk instead, so its number must never be passed to
// those endpoints. `djangoAccountId` resolves the Django account or returns null.

export interface DjangoAccountRow {
  id: number;
  company_name: string;
  airtable_id?: string | null;
}

export interface AccountDirectory {
  /** Django id by Airtable record id (`rec…`). */
  byAirtableId: Map<string, number>;
  /** Django id by lowercased name; a name shared by two accounts is absent (ambiguous). */
  byName: Map<string, number>;
  /** Every Django id in the directory. */
  ids: Set<number>;
}

export function emptyAccountDirectory(): AccountDirectory {
  return { byAirtableId: new Map(), byName: new Map(), ids: new Set() };
}

export function buildAccountDirectory(rows: DjangoAccountRow[]): AccountDirectory {
  const dir = emptyAccountDirectory();
  const seen = new Map<string, number>();
  const ambiguous = new Set<string>();
  for (const r of rows) {
    dir.ids.add(r.id);
    const rec = (r.airtable_id ?? "").trim();
    if (rec) dir.byAirtableId.set(rec, r.id);
    const key = (r.company_name ?? "").trim().toLowerCase();
    if (!key) continue;
    if (seen.has(key) && seen.get(key) !== r.id) ambiguous.add(key);
    seen.set(key, r.id);
  }
  for (const [k, id] of seen) if (!ambiguous.has(k)) dir.byName.set(k, id);
  return dir;
}

/**
 * The Django `Account` id for a picker entry, or null when it cannot be known with certainty.
 *  - an app-sourced entry already carries a Django id;
 *  - an airtable-sourced entry is matched by Airtable record id, then by a name that is unique;
 *  - anything else (unknown source, no match, ambiguous name) is null. Never a guess.
 */
export function djangoAccountId(
  option: { id?: number | null; name?: string | null; source?: AccountSource; airtableRecordId?: string } | null | undefined,
  directory: AccountDirectory | null | undefined,
): number | null {
  if (!option) return null;
  if (option.source === "app") return option.id ?? null;
  if (option.source !== "airtable") return null;
  const rec = (option.airtableRecordId ?? "").trim();
  if (rec && directory?.byAirtableId.has(rec)) return directory.byAirtableId.get(rec) ?? null;
  const key = (option.name ?? "").trim().toLowerCase();
  if (key && directory?.byName.has(key)) return directory.byName.get(key) ?? null;
  return null;
}

/** Shown when a contact/artifact cannot be filed because the Django account is unknown. */
export const ACCOUNT_NOT_RESOLVED_MESSAGE =
  "Couldn't tell which account record this belongs to, so nothing was saved. Open the account's page and add it there.";
