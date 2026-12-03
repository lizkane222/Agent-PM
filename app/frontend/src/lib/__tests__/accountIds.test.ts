import { describe, it, expect } from "vitest";
import {
  accountNameOnlyPayload, actionItemAccountPayload, airtableAccountOption, airtableAccountPayload, appAccountOption,
  buildAccountDirectory, categorizeAccountPayload, djangoAccountId,
} from "../accountIds";

describe("accountIds", () => {
  it("sends the id for an airtable entry, with the name", () => {
    expect(actionItemAccountPayload(airtableAccountOption({ id: 7, name: "GoodInside" })))
      .toEqual({ account: 7, account_name: "GoodInside" });
  });
  it("never sends an app-only id: Django 18 must not become AirtableAccount 18", () => {
    expect(actionItemAccountPayload(appAccountOption({ id: 18, company_name: "Admin" })))
      .toEqual({ account: null, account_name: "Admin" });
  });
  it("treats an entry with no source as unknown (no id)", () => {
    expect(actionItemAccountPayload({ id: 18, name: "Admin" })).toEqual({ account: null, account_name: "Admin" });
  });
  it("clears on no selection", () => {
    expect(actionItemAccountPayload(null)).toEqual({ account: null, account_name: null });
    expect(actionItemAccountPayload({ id: 3, name: "  ", source: "airtable" })).toEqual({ account: 3, account_name: null });
  });
  it("helpers for named airtable ids and name-only", () => {
    expect(airtableAccountPayload(5, "Acme")).toEqual({ account: 5, account_name: "Acme" });
    expect(airtableAccountPayload(undefined, "Acme")).toEqual({ account: null, account_name: "Acme" });
    expect(accountNameOnlyPayload("Acme")).toEqual({ account: null, account_name: "Acme" });
  });
});

import { accountOptionKey } from "../accountIds";
describe("accountOptionKey", () => {
  it("is unique across id spaces for the same number", () => {
    expect(accountOptionKey({ id: 18, source: "airtable" })).not.toBe(accountOptionKey({ id: 18, source: "app" }));
    expect(accountOptionKey({ id: 18 })).toBe("unknown:18");
  });
});

describe("categorizeAccountPayload", () => {
  it("sends the id only for an airtable entry; the name always", () => {
    expect(categorizeAccountPayload({ id: 7, name: "Acme", source: "airtable" })).toEqual({ account_id: 7, account_name: "Acme" });
    expect(categorizeAccountPayload({ id: 18, name: "Admin", source: "app" })).toEqual({ account_id: null, account_name: "Admin" });
    expect(categorizeAccountPayload({ id: 7, name: "Acme" })).toEqual({ account_id: null, account_name: "Acme" });
    expect(categorizeAccountPayload(null)).toEqual({ account_id: null, account_name: "" });
  });
});

describe("djangoAccountId", () => {
  const dir = buildAccountDirectory([
    { id: 77, company_name: "Acme Corp", airtable_id: "recACME" },
    { id: 5, company_name: "Twin", airtable_id: "recT1" },
    { id: 6, company_name: "twin", airtable_id: "recT2" },
    { id: 18, company_name: "Admin", airtable_id: "" },
  ]);
  it("an app entry already carries the Django id", () => {
    expect(djangoAccountId({ id: 18, name: "Admin", source: "app" }, dir)).toBe(18);
  });
  it("an airtable entry resolves by record id, never by its own number", () => {
    expect(djangoAccountId(airtableAccountOption({ id: 5, name: "Whatever", airtable_id: "recACME" }), dir)).toBe(77);
  });
  it("falls back to a unique name, case-insensitively", () => {
    expect(djangoAccountId({ id: 5, name: "ACME corp", source: "airtable" }, dir)).toBe(77);
  });
  it("is null for an ambiguous name, an unknown account, an unknown source, or no directory", () => {
    expect(djangoAccountId({ id: 1, name: "Twin", source: "airtable" }, dir)).toBeNull();
    expect(djangoAccountId({ id: 1, name: "Nope", source: "airtable", airtableRecordId: "recNO" }, dir)).toBeNull();
    expect(djangoAccountId({ id: 77, name: "Acme Corp" }, dir)).toBeNull();
    expect(djangoAccountId({ id: 1, name: "Acme Corp", source: "airtable" }, undefined)).toBeNull();
    expect(djangoAccountId(null, dir)).toBeNull();
  });
});
