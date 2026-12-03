/**
 * Regression net for the two account id spaces (see lib/accountIds.ts).
 *
 * `AirtableAccount.id` and `accounts.Account.id` are different numbers for different accounts, and
 * several pickers merge both into one list. Writing an action item's `account` from such an id
 * filed an item made for "Admin" (Django 18) under GoodInside (AirtableAccount 18).
 *
 * Source-scan, in the style of backend integrations/tests/test_no_direct_google_writes.py: it reads
 * every non-test file under src/ and fails on a bare `account: <something>.id`, or an `account:`
 * property written inline in a createActionItem / updateActionItemFields call. The way to satisfy
 * it is `...actionItemAccountPayload(selected)` / `...airtableAccountPayload(id, name)` /
 * `...accountNameOnlyPayload(name)` from lib/accountIds.ts, which send an id only when it is known
 * to be an AirtableAccount pk and always send the name.
 */
import { describe, it, expect } from "vitest";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";

const SRC = join(__dirname, "..", "..");

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) {
      if (name === "__tests__" || name === "node_modules") continue;
      walk(full, out);
    } else if (/\.(ts|tsx)$/.test(name) && !/\.(test|spec)\.(ts|tsx)$/.test(name)) {
      out.push(full);
    }
  }
  return out;
}

/**
 * Files that may mention `account: <x>.id`, and why. Keep this list short; every entry must say
 * why its id is NOT an action-item account write.
 */
const ID_ALLOW: Record<string, string> = {
  // These write `accounts.Account` records (tickets, projects/goals) whose `account` IS a Django
  // Account id, taken from the account page's own Django account. Not action items.
  "components/account/AccountTicketsSection.tsx": "AccountTicket.account is a Django Account FK",
  "hooks/useAccountGoals.ts": "AccountProject.account is a Django Account FK",
  "pages/AccountDetailPage.tsx": "accountsApi.createProject: AccountProject.account is a Django Account FK",
};

/** Calls that write an action item; the helper-produced account is a spread, never a literal key. */
const WRITE_CALLS = ["createActionItem(", "updateActionItemFields(", "updateFields(", "createItem("];

function balancedArgs(src: string, openIdx: number): string {
  let depth = 0;
  for (let i = openIdx; i < src.length; i++) {
    const c = src[i];
    if (c === "(") depth++;
    else if (c === ")") {
      depth--;
      if (depth === 0) return src.slice(openIdx + 1, i);
    }
  }
  return src.slice(openIdx + 1);
}

/** Drop comments so prose such as "account: 18 is Django" cannot trip or hide a match. */
function stripComments(src: string): string {
  return src.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " ")).replace(/(^|[^:])\/\/.*$/gm, "$1");
}

const files = walk(SRC)
  .map((f) => ({ rel: relative(SRC, f).split(sep).join("/"), text: stripComments(readFileSync(f, "utf8")) }))
  .filter((f) => !f.rel.startsWith("types/") && !f.rel.startsWith("test/"));

describe("account id spaces: nothing writes a bare list id as an action item's account", () => {
  it("scans a meaningful number of files", () => {
    expect(files.length).toBeGreaterThan(100);
  });

  it("no non-test file writes `account: <expr>.id`", () => {
    const hits: string[] = [];
    for (const f of files) {
      if (ID_ALLOW[f.rel]) continue;
      f.text.split("\n").forEach((line, i) => {
        if (/\baccount\s*:\s*[\w$?!.\[\]]+\.id\b/.test(line)) hits.push(`${f.rel}:${i + 1}: ${line.trim()}`);
      });
    }
    expect(hits, "use ...actionItemAccountPayload(selected) from lib/accountIds.ts").toEqual([]);
  });

  it("no action-item write call spells out an `account:` property", () => {
    const hits: string[] = [];
    for (const f of files) {
      if (f.rel === "lib/accountIds.ts") continue;
      for (const call of WRITE_CALLS) {
        let from = 0;
        for (;;) {
          const at = f.text.indexOf(call, from);
          if (at < 0) break;
          from = at + call.length;
          // A definition (`function updateFields(`/`async createActionItem(` in api.ts) is not a call.
          const before = f.text.slice(Math.max(0, at - 24), at);
          if (/(function|async|const)\s+$/.test(before) || /^\s*createActionItem:/.test(f.text.slice(at - 20, at + 20))) continue;
          const args = balancedArgs(f.text, at + call.length - 1);
          if (/(^|[\s{,])account\s*:/.test(args)) hits.push(`${f.rel}: ${call.slice(0, -1)}( … account: … )`);
        }
      }
    }
    expect(hits, "spread a lib/accountIds.ts payload instead of writing `account:` inline").toEqual([]);
  });

  // ── Django-account endpoints: contacts, artifacts ──────────────────────────────────────────────
  // These take an `accounts.Account` pk. A picker entry (`selectedAccount`, `linkedAccount`, an
  // `allAccounts…` item, a calendar link) may carry an AirtableAccount pk, so its number must go
  // through `djangoAccountId(option, directory)` (lib/accountIds.ts) first.
  const DJANGO_ACCOUNT_CALLS = ["listContacts(", "createContact(", "addArtifactLink(", "listArtifacts("];
  const MIXED_ID_ARG = /\b(selectedAccount|linkedAccount|linkedAcct|allAccounts\w*|pickedAccount|match)\b[^,)]*\.(id|accountId)\b/;
  const DJANGO_ALLOW: Record<string, string> = {};

  it("no contact/artifact call is given a picker entry's raw id", () => {
    const hits: string[] = [];
    for (const f of files) {
      if (DJANGO_ALLOW[f.rel]) continue;
      for (const call of DJANGO_ACCOUNT_CALLS) {
        let from = 0;
        for (;;) {
          const at = f.text.indexOf(call, from);
          if (at < 0) break;
          from = at + call.length;
          const before = f.text.slice(Math.max(0, at - 24), at);
          if (/(function|async|const)\s+$/.test(before) || /^\s*\w+:\s*\(/.test(f.text.slice(at - 16, at + 40))) continue;
          const first = balancedArgs(f.text, at + call.length - 1).split(",")[0];
          if (MIXED_ID_ARG.test(first)) hits.push(`${f.rel}: ${call.slice(0, -1)}(${first.trim()}, …)`);
        }
      }
    }
    expect(hits, "resolve with djangoAccountId(option, directory); skip + show ACCOUNT_NOT_RESOLVED_MESSAGE when null").toEqual([]);
  });

  /** Files whose categorize call sends a bare id, and why that id is an AirtableAccount pk. */
  const CATEGORIZE_ALLOW: Record<string, string> = {
    "components/calendar/MeetingDetail.tsx": "ids come from CategorizationPrompt, which lists the server's own AirtableAccounts",
    "hooks/useEventAccountLinks.ts": "no consumers; also sends account_name, which the server lets win",
  };

  it("an event link never sends a bare list id (it goes through categorizeAccountPayload)", () => {
    const hits: string[] = [];
    for (const f of files) {
      if (CATEGORIZE_ALLOW[f.rel]) continue;
      let from = 0;
      for (;;) {
        const at = f.text.indexOf("categorizeEvent(", from);
        if (at < 0) break;
        from = at + "categorizeEvent(".length;
        const before = f.text.slice(Math.max(0, at - 24), at);
        if (/(function|async|const)\s+$/.test(before) || /categorizeEvent:\s*$/.test(before)) continue;
        const args = balancedArgs(f.text, at + "categorizeEvent(".length - 1);
        // `account_id: null` (an unlink) and a spread of the helper are the allowed shapes.
        const m = args.match(/account_id\s*:\s*([^,}]+)/);
        if (m && m[1].trim() !== "null") hits.push(`${f.rel}: categorizeEvent( … account_id: ${m[1].trim()} … )`);
      }
    }
    expect(hits, "spread categorizeAccountPayload({id, name, source}) from lib/accountIds.ts").toEqual([]);
  });

  it("the Django-account scan catches the shape it exists for (self-check)", () => {
    const bad = "accountsApi.listContacts(draft.selectedAccount.id)";
    expect(MIXED_ID_ARG.test(balancedArgs(bad, bad.indexOf("(")).split(",")[0])).toBe(true);
    const good = "accountsApi.listContacts(djangoId)";
    expect(MIXED_ID_ARG.test(balancedArgs(good, good.indexOf("(")).split(",")[0])).toBe(false);
    const linked = "accountsApi.addArtifactLink(linkedAccount.accountId, n, u)";
    expect(MIXED_ID_ARG.test(balancedArgs(linked, linked.indexOf("(")).split(",")[0])).toBe(true);
  });

  it("the scan catches the shape it exists for (self-check)", () => {
    const bad = "airtableApi.createActionItem({ task: t, account: draft.selectedAccount?.id ?? null, account_name: n })";
    expect(/\baccount\s*:\s*[\w$?!.\[\]]+\.id\b/.test(bad)).toBe(true);
    const args = balancedArgs(bad, bad.indexOf("(", bad.indexOf("createActionItem")));
    expect(/(^|[\s{,])account\s*:/.test(args)).toBe(true);
    const good = "airtableApi.createActionItem({ task: t, ...actionItemAccountPayload(sel) })";
    expect(/(^|[\s{,])account\s*:/.test(balancedArgs(good, good.indexOf("(", good.indexOf("createActionItem"))))).toBe(false);
  });
});
