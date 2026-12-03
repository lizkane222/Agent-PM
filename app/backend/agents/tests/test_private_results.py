"""
agents/private_results.py: storing, owner scoping, expiry, caps, CSV safety, the closed transform
set, field splitting, and the shapes the model and the user each get.
"""

import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from agents import private_results as pr
from agents.models import StoredPrivateResult
from agents.private_results import PrivateResult

User = get_user_model()

CANARY = "canary.person@siemens-test.example"


def _table(n=3, **kw):
    rows = [{"name": f"Person {i}", "email": f"p{i}@a.example", "group": "Customer" if i % 2 else "Twilio team"}
            for i in range(n)]
    return PrivateResult(title="People on Siemens", columns=["name", "email", "group"], rows=rows,
                         account_label="Siemens", kind="people", source_tool="list_account_people", **kw)


class _Users(TestCase):
    def setUp(self):
        self.a = User.objects.create_user("a", password="x")
        self.b = User.objects.create_user("b", password="x")


class StoreAndLoadTests(_Users):
    def test_store_keeps_rows_and_sets_an_expiry(self):
        rec = pr.store(self.a, _table())
        self.assertEqual(rec.row_count, 3)
        self.assertEqual([c["key"] for c in rec.columns], ["name", "email", "group"])
        self.assertEqual(rec.columns[0]["label"], "Name")
        self.assertGreater(rec.expires_at, timezone.now() + timedelta(days=6))

    @override_settings(PRIVATE_RESULT_TTL_DAYS=2)
    def test_the_ttl_is_a_setting(self):
        rec = pr.store(self.a, _table())
        self.assertLess(rec.expires_at, timezone.now() + timedelta(days=3))

    def test_only_the_owner_can_load_it(self):
        rec = pr.store(self.a, _table())
        self.assertEqual(pr.get_for_user(self.a, rec.pk).pk, rec.pk)
        self.assertIsNone(pr.get_for_user(self.b, rec.pk))

    def test_unknown_foreign_and_malformed_ids_all_look_alike(self):
        rec = pr.store(self.a, _table())
        for bad in (rec.pk, "not-a-uuid", "", None, "00000000-0000-0000-0000-000000000000"):
            self.assertIsNone(pr.get_for_user(self.b, bad), bad)

    def test_an_expired_result_is_gone_and_purged_on_read(self):
        rec = pr.store(self.a, _table())
        StoredPrivateResult.objects.filter(pk=rec.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIsNone(pr.get_for_user(self.a, rec.pk))
        self.assertFalse(StoredPrivateResult.objects.filter(pk=rec.pk).exists())

    def test_the_purge_task_removes_only_expired_results(self):
        old, new = pr.store(self.a, _table()), pr.store(self.a, _table())
        StoredPrivateResult.objects.filter(pk=old.pk).update(expires_at=timezone.now() - timedelta(days=1))
        from agents.tasks import purge_private_results

        self.assertEqual(purge_private_results(), 1)
        self.assertTrue(StoredPrivateResult.objects.filter(pk=new.pk).exists())

    @override_settings(PRIVATE_RESULT_MAX_ROWS=5)
    def test_rows_are_capped_and_flagged(self):
        rec = pr.store(self.a, _table(12))
        self.assertEqual((rec.row_count, rec.truncated), (5, True))

    @override_settings(PRIVATE_RESULT_MAX_BYTES=400)
    def test_size_is_capped_too(self):
        rec = pr.store(self.a, PrivateResult(title="t", rows=[{"x": "y" * 100} for _ in range(20)]))
        self.assertTrue(rec.truncated)
        self.assertLess(rec.row_count, 20)

    def test_cells_are_reduced_to_scalars(self):
        rec = pr.store(self.a, PrivateResult(title="t", rows=[{"a": ["x", "y"], "b": {"k": "v"}, "c": 3, "d": None, "e": True}]))
        self.assertEqual(rec.rows[0], {"a": "x; y", "b": "k: v", "c": 3, "d": None, "e": True})

    def test_a_cell_is_length_capped(self):
        rec = pr.store(self.a, PrivateResult(title="t", rows=[{"a": "z" * (pr.MAX_CELL_CHARS + 500)}]))
        self.assertEqual(len(rec.rows[0]["a"]), pr.MAX_CELL_CHARS)

    def test_columns_are_derived_from_rows_when_not_given(self):
        rec = pr.store(self.a, PrivateResult(title="t", rows=[{"first_name": "A", "last": "B"}]))
        self.assertEqual([c["label"] for c in rec.columns], ["First Name", "Last"])


class WhatEachPartyGetsTests(_Users):
    def setUp(self):
        super().setUp()
        self.rec = pr.store(self.a, PrivateResult(
            title="Email addresses - Siemens", columns=["email"], rows=[{"email": CANARY}], account_label="Siemens",
            kind="email addresses"))

    def test_the_model_handle_has_no_value_and_no_sample_row(self):
        h = pr.handle(self.rec)
        self.assertEqual(set(h), {"id", "title", "kind", "row_count", "columns", "truncated", "note"})
        self.assertNotIn(CANARY, json.dumps(h))
        self.assertEqual(h["columns"], ["Email"])        # labels only
        self.assertIn("cannot see it", h["note"])

    def test_the_user_frame_carries_the_rows(self):
        f = pr.frame(self.rec)
        self.assertEqual(f["rows"], [{"email": CANARY}])
        self.assertEqual(set(f), {"id", "title", "source_tool", "kind", "account_label", "message_id", "columns", "rows",
                                  "row_count", "truncated", "created_at", "expires_at"})
        self.assertEqual(f["columns"], [{"key": "email", "label": "Email"}])

    @override_settings(PRIVATE_RESULT_INLINE_ROWS=2)
    def test_a_big_result_sends_no_rows_inline_and_says_so(self):
        rec = pr.store(self.a, _table(5))
        f = pr.frame(rec)
        self.assertEqual((f["rows"], f["truncated"], f["row_count"]), ([], True, 5))
        self.assertEqual(len(pr.detail(rec)["rows"]), 5)          # the endpoint still returns them

    def test_handles_are_found_inside_a_result(self):
        result = {"status": "ok", "nested": [{"private_result": pr.handle(self.rec)}]}
        self.assertEqual([h["id"] for h in pr.handles_in(result)], [str(self.rec.pk)])

    def test_the_spoken_line_is_deterministic_and_value_free(self):
        self.assertEqual(pr.spoken_line(pr.handle(self.rec)), "I found 1 email address and put it in your chat session.")
        meetings = pr.store(self.a, PrivateResult(title="t", kind="meeting_notes", rows=[{"a": 1}] * 14))
        self.assertEqual(pr.spoken_line(meetings), "I found 14 meeting notes and put them in your chat session.")

    def test_the_confirmation_text_says_what_how_many_and_which_columns(self):
        rec = pr.store(self.a, PrivateResult(title="Meeting notes - Siemens", kind="meeting_notes",
                                             account_label="Siemens", columns=["meeting", "notes"],
                                             rows=[{"meeting": "m", "notes": "n"}] * 41))
        payload = pr.confirmation_payload(self.a, {"result_id": str(rec.pk), "reason": "summarise"})
        self.assertIn("41 meeting notes (Siemens)", payload["summary"])
        self.assertIn("Meeting, Notes", payload["summary"])
        self.assertEqual(payload["private_send"]["row_count"], 41)
        self.assertEqual(payload["private_send"]["columns"], ["Meeting", "Notes"])
        self.assertNotIn(CANARY, json.dumps(payload))

    def test_a_foreign_result_gets_the_same_unknown_text(self):
        payload = pr.confirmation_payload(self.b, {"result_id": str(self.rec.pk)})
        self.assertNotIn("private_send", payload)
        self.assertNotIn("Siemens", payload["summary"])

    @override_settings(PRIVATE_SEND_MAX_ROWS=10)
    def test_the_prompt_never_promises_more_than_the_send_cap(self):
        rec = pr.store(self.a, _table(50))
        payload = pr.confirmation_payload(self.a, {"result_id": str(rec.pk)})
        self.assertEqual(payload["private_send"]["row_count"], 10)
        self.assertEqual(payload["private_send"]["total_rows"], 50)


class LogRedactionTests(SimpleTestCase):
    def test_approved_rows_become_a_count_for_logs(self):
        sent = {"status": "ok", "private_data_approved_by_user": True, "rows": [{"E": CANARY}], "sent_rows": 1}
        safe = pr.redact_for_log(sent)
        self.assertNotIn(CANARY, json.dumps(safe))
        self.assertIn("1 rows omitted", safe["rows"])
        self.assertIn(CANARY, json.dumps(sent))      # the original is untouched: the model still gets it

    def test_other_results_pass_through(self):
        r = {"status": "ok", "x": 1}
        self.assertIs(pr.redact_for_log(r), r)


class CsvTests(_Users):
    def test_formula_cells_are_neutralised(self):
        rec = pr.store(self.a, PrivateResult(title="Evil", rows=[
            {"v": "=HYPERLINK(\"http://x\")"}, {"v": "+1"}, {"v": "-2"}, {"v": "@SUM(A1)"}, {"v": "safe"}, {"v": 5}]))
        body = pr.to_csv(rec)
        for cell in ("'=HYPERLINK", "'+1", "'-2", "'@SUM"):
            self.assertIn(cell, body)
        self.assertIn("\r\nsafe\r\n", body)
        self.assertIn("\r\n5\r\n", body)

    def test_a_formula_in_a_header_is_neutralised_too(self):
        rec = pr.store(self.a, PrivateResult(title="t", columns=[{"key": "k", "label": "=cmd"}], rows=[{"k": "x"}]))
        self.assertTrue(pr.to_csv(rec).startswith("'=cmd"))

    def test_commas_and_quotes_are_quoted(self):
        rec = pr.store(self.a, PrivateResult(title="t", rows=[{"v": 'a, "b"'}]))
        self.assertIn('"a, ""b"""', pr.to_csv(rec))

    def test_the_filename_comes_from_the_title_safely(self):
        rec = pr.store(self.a, PrivateResult(title='../../etc/passwd "x"; rm', rows=[]))
        name = pr.csv_filename(rec)
        self.assertTrue(name.endswith(".csv"))
        self.assertNotIn("/", name)
        self.assertNotIn('"', name)


class TransformTests(_Users):
    def setUp(self):
        super().setUp()
        self.rec = pr.store(self.a, PrivateResult(
            title="People", columns=["name", "email", "group"], account_label="Siemens", kind="people", rows=[
                {"name": "Zed", "email": "zed@siemens.com", "group": "Customer"},
                {"name": "Amy", "email": "amy@twilio.com", "group": "Twilio team"},
                {"name": "Amy again", "email": "AMY@twilio.com", "group": "Customer"},
                {"name": "Bo", "email": "", "group": "Customer"},
            ]))

    def go(self, op, **kw):
        return pr.transform(self.rec, op, **kw)

    def test_the_op_set_is_closed(self):
        self.assertEqual(set(pr.TRANSFORM_OPS), {"select", "filter", "dedupe", "sort", "limit", "count_by", "join_text", "concat"})
        with self.assertRaises(pr.TransformError):
            self.go("eval")
        with self.assertRaises(pr.TransformError):
            self.go("__import__('os')")

    def test_select_keeps_named_columns_by_key_or_label(self):
        out = self.go("select", columns=["email", "Name"])
        self.assertEqual([c["key"] for c in out.columns], ["email", "name"])
        self.assertEqual(set(out.rows[0]), {"email", "name"})

    def test_an_unknown_column_is_refused_without_echoing_values(self):
        with self.assertRaises(pr.TransformError) as cm:
            self.go("select", columns=["salary"])
        self.assertIn("no column called", str(cm.exception))
        self.assertNotIn("zed@siemens.com", str(cm.exception))

    def test_filter_by_domain_contains_equals_and_emptiness(self):
        self.assertEqual([r["name"] for r in self.go("filter", column="email", match="domain", value="@siemens.com").rows], ["Zed"])
        self.assertEqual(len(self.go("filter", column="email", match="domain", value="twilio.com").rows), 2)
        self.assertEqual(len(self.go("filter", column="group", match="equals", value="customer").rows), 3)
        self.assertEqual(len(self.go("filter", column="name", match="contains", value="amy").rows), 2)
        self.assertEqual([r["name"] for r in self.go("filter", column="email", match="empty").rows], ["Bo"])
        self.assertEqual(len(self.go("filter", column="email", match="not_empty").rows), 3)
        self.assertEqual(len(self.go("filter", column="group", match="not_equals", value="Customer").rows), 1)

    def test_a_domain_filter_does_not_match_a_lookalike(self):
        rec = pr.store(self.a, PrivateResult(title="t", columns=["email"], rows=[
            {"email": "a@evil-siemens.com"}, {"email": "a@siemens.com.evil.io"}, {"email": "a@siemens.com"}]))
        out = pr.transform(rec, "filter", column="email", match="domain", value="siemens.com")
        self.assertEqual([r["email"] for r in out.rows], ["a@siemens.com"])

    def test_filter_needs_a_valid_match_and_a_value(self):
        with self.assertRaises(pr.TransformError):
            self.go("filter", column="email", match="regex", value=".*")
        with self.assertRaises(pr.TransformError):
            self.go("filter", column="email", match="contains")

    def test_dedupe_is_case_insensitive_on_the_column(self):
        out = self.go("dedupe", column="email")
        self.assertEqual([r["name"] for r in out.rows], ["Zed", "Amy", "Bo"])

    def test_sort_puts_blanks_last_and_can_descend(self):
        self.assertEqual([r["name"] for r in self.go("sort", column="name").rows], ["Amy", "Amy again", "Bo", "Zed"])
        self.assertEqual([r["name"] for r in self.go("sort", column="name", descending=True).rows][0], "Zed")

    def test_limit_is_bounded_and_validated(self):
        self.assertEqual(len(self.go("limit", n=2).rows), 2)
        for bad in (0, -1, True, None, "3"):
            with self.assertRaises(pr.TransformError):
                self.go("limit", n=bad)

    def test_count_by_groups_and_orders(self):
        out = self.go("count_by", column="group")
        self.assertEqual([(r["value"], r["count"]) for r in out.rows], [("Customer", 3), ("Twilio team", 1)])

    def test_join_text_makes_one_string(self):
        out = self.go("join_text", column="email", delimiter="; ")
        self.assertEqual(len(out.rows), 1)
        self.assertEqual(out.rows[0]["text"], "zed@siemens.com; amy@twilio.com; AMY@twilio.com")
        self.assertEqual(self.go("join_text", column="name", delimiter=",").rows[0]["text"], "Zed,Amy,Amy again,Bo")

    def test_join_text_delimiter_is_bounded(self):
        with self.assertRaises(pr.TransformError):
            self.go("join_text", column="email", delimiter="x" * 11)

    def test_concat_unions_columns(self):
        other = pr.store(self.a, PrivateResult(title="More", columns=["name", "phone"], rows=[{"name": "Q", "phone": "1"}]))
        out = pr.transform(self.rec, "concat", other=other)
        self.assertEqual([c["key"] for c in out.columns], ["name", "email", "group", "phone"])
        self.assertEqual(len(out.rows), 5)

    def test_a_transform_never_mutates_the_source(self):
        self.go("filter", column="email", match="empty")
        self.assertEqual(len(StoredPrivateResult.objects.get(pk=self.rec.pk).rows), 4)

    def test_titles_and_labels_carry_no_row_values(self):
        out = self.go("filter", column="email", match="domain", value="siemens.com")
        self.assertNotIn("zed@", out.title)
        self.assertEqual(out.account_label, "Siemens")


class SplitAndScrubTests(SimpleTestCase):
    def test_split_removes_private_fields_and_keeps_counts(self):
        result = {"status": "ok", "events": [
            {"id": 1, "title": "Sync", "attendees": [{"email": CANARY}, {"email": "b@x.example"}]},
            {"id": 2, "title": "Solo", "attendees": []}]}
        safe, rows = pr.split_private(result, ["attendees"])
        self.assertEqual(safe["events"][0], {"id": 1, "title": "Sync", "attendees_count": 2})
        self.assertEqual(safe["events"][1], {"id": 2, "title": "Solo", "attendees_count": 0})
        self.assertNotIn(CANARY, json.dumps(safe))
        self.assertEqual(len(rows), 1)                       # an empty attendee list is not data
        self.assertIn(CANARY, json.dumps(rows))
        self.assertEqual(rows[0]["title"], "Sync")           # context kept in the user's row

    def test_split_handles_a_top_level_record(self):
        safe, rows = pr.split_private({"status": "found", "person": {"name": "A", "email": CANARY}}, ["email"])
        self.assertEqual(safe["person"], {"name": "A"})
        self.assertEqual(rows[0]["email"], CANARY)

    def test_scrub_removes_contact_keys_at_any_depth(self):
        cleaned, n = pr.scrub({"a": [{"b": {"email": "x", "keep": 1}}], "phone": "1"})
        self.assertEqual(cleaned, {"a": [{"b": {"keep": 1}}]})
        self.assertEqual(n, 2)

    def test_rows_from_result_shapes(self):
        self.assertEqual(pr.rows_from_result([{"a": 1}, "x"])[0], [{"a": 1}])
        rows, left = pr.rows_from_result({"status": "ok", "account_name": "A", "contacts": [{"n": 1}], "note": "n"})
        self.assertEqual((rows, left), ([{"n": 1}], {"status": "ok", "account_name": "A"}))
        rows, _ = pr.rows_from_result({"status": "found", "person": {"n": 1}})
        self.assertEqual(rows, [{"n": 1}])
