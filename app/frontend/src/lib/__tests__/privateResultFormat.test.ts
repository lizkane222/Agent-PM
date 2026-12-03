import { describe, it, expect } from "vitest";
import { columnCommaList, columnLines, daysLeft, filterRows, looksLikeEmail, safeFileName, toTsv } from "../privateResultFormat";
import { mockPrivateResult } from "../../test/handlers/agents";

describe("privateResultFormat", () => {
  const r = mockPrivateResult();
  it("toTsv: header then rows, tabs and newlines inside a cell flattened", () => {
    const t = toTsv({ columns: [{ key: "a", label: "A" }, { key: "b", label: "B" }], rows: [{ a: "x\ty", b: null }, { a: 1, b: "l1\nl2" }] });
    expect(t).toBe("A\tB\nx y\t\n1\tl1 l2");
  });
  it("column helpers skip blanks; comma list de-duplicates", () => {
    const rows = [{ e: " a@b.co " }, { e: "" }, { e: null }, { e: "a@b.co" }, { e: "c@d.co" }];
    expect(columnLines(rows, "e")).toBe("a@b.co\na@b.co\nc@d.co");
    expect(columnCommaList(rows, "e")).toBe("a@b.co, c@d.co");
  });
  it("filterRows matches any column, case-insensitively", () => {
    expect(filterRows(r, "RESEARCH")).toHaveLength(1);
    expect(filterRows(r, "  ")).toHaveLength(3);
    expect(filterRows(r, "nothing")).toHaveLength(0);
  });
  it("looksLikeEmail is strict about what becomes a mailto link", () => {
    expect(looksLikeEmail("a.b+c@x.co.uk")).toBe(true);
    for (const bad of ["a@b", "a b@c.co", "a@b.co?bcc=x@y.co", "javascript:alert(1)", "<a@b.co>", "a@b.co,c@d.co", "x@y.co#frag"]) expect(looksLikeEmail(bad), bad).toBe(false);
  });
  it("daysLeft rounds up, floors at 0, and tolerates junk", () => {
    const now = Date.parse("2026-11-23T00:00:00Z");
    expect(daysLeft("2026-11-24T01:00:00Z", now)).toBe(2);
    expect(daysLeft("2026-11-20T00:00:00Z", now)).toBe(0);
    expect(daysLeft("soon", now)).toBeNull();
  });
  it("safeFileName", () => {
    expect(safeFileName("Siemens / contacts!")).toBe("Siemens_contacts.csv");
    expect(safeFileName("???")).toBe("results.csv");
  });
});
