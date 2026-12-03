"""
The server-side data tools (agents/data_tools.py), driven through ``mcp_server.dispatch`` like every
other surface. The point under test: the user gets the data, and the model gets a handle.
"""

import json

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from agents import private_results as pr
from agents.mcp_server import mcp_server
from agents.models import StoredPrivateResult
from agents.tests.helpers_private import CANARIES, all_canaries, seed_siemens, stored

User = get_user_model()


def run(tool, user, **args):
    return async_to_sync(mcp_server.dispatch)(tool, args, user=user)


def assert_no_canary(testcase, value, msg=""):
    text = json.dumps(value, default=str)
    for c in all_canaries():
        testcase.assertNotIn(c, text, f"{msg} leaked {c}")


class _Base(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.s = seed_siemens()
        self.me = self.s["owner"]
        self.other = User.objects.create_user("eve", email="eve@twilio.com", password="x")


class ListAccountPeopleTests(_Base):
    def test_the_user_gets_every_person_and_the_model_gets_a_count(self):
        r = run("list_account_people", self.me, account="Siemens")
        assert_no_canary(self, r)
        self.assertEqual(r["status"], "ok")
        h = r["private_result"]
        # Liz + Tess (Twilio team) and two distinct customers: the duplicate address is collapsed.
        self.assertEqual(h["row_count"], 4)
        self.assertEqual(h["columns"], ["Name", "Email", "Title", "Group"])
        self.assertNotIn("rows", h)
        rec = stored(r)[0]
        emails = {row["email"] for row in rec.rows}
        self.assertTrue({CANARIES["twilio_email"], CANARIES["customer_email"], CANARIES["customer_email2"]} <= emails)
        self.assertEqual({row["group"] for row in rec.rows}, {"Twilio team", "Customer"})
        self.assertEqual(rec.user, self.me)
        self.assertEqual(rec.account_label, "Siemens")

    def test_it_matches_a_misspelt_account_name(self):
        self.assertEqual(run("list_account_people", self.me, account="Seimens")["status"], "ok")

    def test_emails_format_is_one_deduped_column_with_both_sides(self):
        r = run("list_account_people", self.me, account="Siemens", format="emails")
        assert_no_canary(self, r)
        rec = stored(r)[0]
        self.assertEqual([c["key"] for c in rec.columns], ["email"])
        got = [row["email"] for row in rec.rows]
        self.assertEqual(len(got), len(set(a.lower() for a in got)))
        self.assertIn(CANARIES["twilio_email"], got)
        self.assertIn(CANARIES["customer_email"], got)
        self.assertEqual(got.count(CANARIES["customer_email"]), 1)

    def test_other_emails_are_included_on_request(self):
        r = run("list_account_people", self.me, account="Siemens", format="emails", fields=["email", "additional_emails"])
        self.assertIn(CANARIES["twilio_alt"], [row["email"] for row in stored(r)[0].rows])

    def test_include_narrows_to_one_side(self):
        r = run("list_account_people", self.me, account="Siemens", include=["customer_contacts"])
        self.assertEqual({row["group"] for row in stored(r)[0].rows}, {"Customer"})
        r = run("list_account_people", self.me, account="Siemens", include=["twilio_team"])
        self.assertEqual({row["group"] for row in stored(r)[0].rows}, {"Twilio team"})

    def test_dedupe_can_be_turned_off(self):
        r = run("list_account_people", self.me, account="Siemens", dedupe=False, include=["customer_contacts"])
        self.assertEqual(r["private_result"]["row_count"], 3)

    def test_fields_choose_the_columns(self):
        r = run("list_account_people", self.me, account="Siemens", fields=["name", "team", "timezone"])
        self.assertEqual(r["private_result"]["columns"], ["Name", "Team", "Time zone"])

    def test_a_user_not_on_the_account_gets_not_found_and_no_data(self):
        r = run("list_account_people", self.other, account="Siemens")
        self.assertEqual(r["error_code"], "not_found")
        assert_no_canary(self, r)
        self.assertFalse(StoredPrivateResult.objects.filter(user=self.other).exists())

    def test_a_close_name_of_someone_elses_account_does_not_surface_candidates_from_it(self):
        r = run("list_account_people", self.other, account="Siemens")
        self.assertEqual(r.get("candidates", []), [])

    def test_unknown_arguments_and_values_are_rejected_by_the_schema(self):
        self.assertEqual(run("list_account_people", self.me, account="Siemens", bogus=1)["error_code"], "invalid_arguments")
        self.assertEqual(run("list_account_people", self.me, account="Siemens", format="xml")["error_code"], "invalid_arguments")
        self.assertEqual(run("list_account_people", self.me, account="Siemens", fields=["ssn"])["error_code"], "invalid_arguments")
        self.assertEqual(run("list_account_people", self.me, account="Siemens", include=["everyone"])["error_code"], "invalid_arguments")
        self.assertEqual(run("list_account_people", self.me, account="x" * 300)["error_code"], "invalid_arguments")

    def test_an_anonymous_call_is_refused(self):
        from django.contrib.auth.models import AnonymousUser

        r = async_to_sync(mcp_server.dispatch)("list_account_people", {"account": "Siemens"}, user=AnonymousUser())
        self.assertEqual(r["error_code"], "not_authenticated")


class QueryAccountRecordsTests(_Base):
    def q(self, kind, **kw):
        return run("query_account_records", self.me, account="Siemens", kind=kind, **kw)

    def test_every_private_kind_is_stored_and_hidden(self):
        for kind, needle in (("contacts", "customer_email"), ("contact_notes", "contact_note"),
                             ("meeting_notes", "meeting_note"), ("account_notes", "account_note"),
                             ("artifacts", "artifact_desc")):
            with self.subTest(kind=kind):
                r = self.q(kind)
                assert_no_canary(self, r, kind)
                self.assertGreaterEqual(r["private_result"]["row_count"], 1, r)
                self.assertIn(CANARIES[needle], json.dumps(stored(r)[0].rows))
                self.assertEqual(stored(r)[0].kind, kind)

    def test_public_kinds_come_back_normally(self):
        r = self.q("meetings")
        self.assertEqual(r["kind"], "meetings")
        self.assertEqual(r["meetings"][0]["name"], "Quarterly review")
        self.assertNotIn("private_result", r)

    def test_action_items_are_the_users_own_work_and_stay_readable(self):
        from airtable_sync.models import AirtableAccount, AirtableActionItem

        at = AirtableAccount.objects.get(name="Siemens")
        AirtableActionItem.objects.create(airtable_id="recAI1", account=at, task="Send the SOW", status="Open")
        r = self.q("action_items")
        self.assertEqual([a["task"] for a in r["action_items"]], ["Send the SOW"])
        self.assertNotIn("private_result", r)

    def test_search_and_fields_and_limit(self):
        self.assertEqual(self.q("contacts", search="greta")["private_result"]["row_count"], 1)
        r = self.q("contacts", fields=["name", "email"])
        self.assertEqual(r["private_result"]["columns"], ["Name", "Email"])
        self.assertEqual(self.q("contacts", limit=1)["private_result"]["row_count"], 1)
        self.assertEqual(run("query_account_records", self.me, account="Siemens", kind="contacts",
                             fields=["salary"])["error_code"], "invalid_arguments")

    def test_dates_filter_meetings(self):
        self.assertEqual(self.q("meeting_notes", date_from="2999-01-01")["private_result"]["row_count"], 0)
        self.assertEqual(self.q("meeting_notes", date_from="2000-01-01")["private_result"]["row_count"], 1)
        self.assertEqual(self.q("meeting_notes", date_from="not-a-date")["error_code"], "invalid_arguments")

    def test_another_user_gets_the_account_not_found_path_for_every_kind(self):
        for kind in ("contacts", "contact_notes", "meeting_notes", "account_notes", "artifacts", "meetings", "action_items"):
            with self.subTest(kind=kind):
                r = run("query_account_records", self.other, account="Siemens", kind=kind)
                self.assertEqual(r["error_code"], "not_found")
                assert_no_canary(self, r)

    def test_the_schema_rejects_an_unknown_kind_and_key(self):
        self.assertEqual(self.q("salaries")["error_code"], "invalid_arguments")
        self.assertEqual(run("query_account_records", self.me, account="Siemens", kind="contacts", sql="x")["error_code"],
                         "invalid_arguments")
        self.assertEqual(self.q("contacts", limit=999999)["error_code"], "invalid_arguments")


class TransformDescribeExportTests(_Base):
    def setUp(self):
        super().setUp()
        self.base = run("list_account_people", self.me, account="Siemens", format="emails")["private_result"]["id"]

    def test_filter_then_join_gives_a_paste_ready_string_the_model_never_sees(self):
        f = run("transform_private_result", self.me, result_id=self.base, op="filter", column="email",
                match="domain", value="siemens-test.example")
        assert_no_canary(self, f)
        j = run("transform_private_result", self.me, result_id=f["private_result"]["id"], op="join_text",
                column="email", delimiter="; ")
        assert_no_canary(self, j)
        text = stored(j)[0].rows[0]["text"]
        self.assertEqual(sorted(text.split("; ")), sorted([CANARIES["customer_email"], CANARIES["customer_email2"]]))
        self.assertEqual(j["private_result"]["row_count"], 1)
        self.assertEqual(stored(j)[0].source_tool, "transform_private_result")

    def test_count_by_and_select_and_sort_and_limit_and_dedupe_and_concat(self):
        people = run("list_account_people", self.me, account="Siemens")["private_result"]["id"]
        by = run("transform_private_result", self.me, result_id=people, op="count_by", column="group")
        self.assertEqual({r["value"]: r["count"] for r in stored(by)[0].rows}, {"Twilio team": 2, "Customer": 2})
        self.assertEqual(run("transform_private_result", self.me, result_id=people, op="select", columns=["name"])
                         ["private_result"]["columns"], ["Name"])
        self.assertEqual(run("transform_private_result", self.me, result_id=people, op="sort", column="name")["status"], "ok")
        self.assertEqual(run("transform_private_result", self.me, result_id=people, op="limit", n=1)["private_result"]["row_count"], 1)
        self.assertEqual(run("transform_private_result", self.me, result_id=people, op="dedupe", column="group")
                         ["private_result"]["row_count"], 2)
        both = run("transform_private_result", self.me, result_id=people, op="concat", other_result_id=self.base)
        self.assertEqual(both["private_result"]["row_count"], 4 + 4)

    def test_the_op_set_is_closed_and_args_are_bounded(self):
        for args in ({"op": "eval", "column": "email"}, {"op": "filter", "column": "email", "match": "regex", "value": "."},
                     {"op": "limit", "n": 0}, {"op": "limit", "n": 10**9}, {"op": "join_text", "column": "email", "delimiter": "x" * 11},
                     {"op": "filter", "column": "email", "match": "contains", "value": "x" * 500},
                     {"op": "select", "columns": ["a"] * 501}):
            with self.subTest(args=args):
                self.assertEqual(run("transform_private_result", self.me, result_id=self.base, **args)["error_code"],
                                 "invalid_arguments")

    def test_unknown_keys_are_rejected(self):
        r = run("transform_private_result", self.me, result_id=self.base, op="limit", n=1, python="__import__('os')")
        self.assertEqual(r["error_code"], "invalid_arguments")

    def test_a_missing_column_is_a_clear_error_without_values(self):
        r = run("transform_private_result", self.me, result_id=self.base, op="sort", column="salary")
        self.assertEqual(r["error_code"], "invalid_arguments")
        assert_no_canary(self, r)

    def test_another_users_result_is_not_found_for_every_data_tool(self):
        for tool, args in (("transform_private_result", {"op": "limit", "n": 1}), ("describe_private_result", {}),
                           ("export_private_result", {})):
            with self.subTest(tool=tool):
                r = run(tool, self.other, result_id=self.base, **args)
                self.assertEqual(r["error_code"], "not_found")
        r = run("transform_private_result", self.other, result_id="00000000-0000-0000-0000-000000000000", op="limit", n=1)
        self.assertEqual(r["error_code"], "not_found")
        # same words for "someone else's" and "never existed": no probing
        mine = run("transform_private_result", self.other, result_id=self.base, op="limit", n=1)
        self.assertEqual(mine["message"], r["message"])

    def test_concat_with_someone_elses_result_is_refused(self):
        theirs = pr.store(self.other, pr.PrivateResult(title="x", rows=[{"email": "x"}]))
        people = run("list_account_people", self.me, account="Siemens")["private_result"]["id"]
        r = run("transform_private_result", self.me, result_id=people, op="concat", other_result_id=str(theirs.pk))
        self.assertEqual(r["error_code"], "not_found")

    def test_an_expired_result_cannot_be_transformed(self):
        from datetime import timedelta

        from django.utils import timezone

        StoredPrivateResult.objects.filter(pk=self.base).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(run("transform_private_result", self.me, result_id=self.base, op="limit", n=1)["error_code"], "not_found")

    def test_describe_is_metadata_only(self):
        r = run("describe_private_result", self.me, result_id=self.base)
        assert_no_canary(self, r)
        self.assertEqual(r["result"]["row_count"], 4)
        self.assertEqual(r["result"]["columns"], ["Email"])
        self.assertNotIn("rows", r["result"])

    def test_export_hands_back_a_download_path_not_the_data(self):
        r = run("export_private_result", self.me, result_id=self.base)
        assert_no_canary(self, r)
        self.assertEqual(r["download"]["path"], f"/api/v1/agents/private-results/{self.base}/export/?fmt=csv")
        self.assertTrue(r["download"]["filename"].endswith(".csv"))

    def test_the_data_tools_are_skill_safe_but_the_read_ones_are_not(self):
        safe = set(mcp_server.skill_safe_tools())
        self.assertTrue({"list_account_people", "query_account_records", "transform_private_result",
                         "describe_private_result", "export_private_result"} <= safe)
        self.assertFalse({"send_private_result_to_claude", "read_private_result_aloud"} & safe)


class ResolveSkillKeywordsTests(_Base):
    def test_notes_lookups_are_stored_not_returned(self):
        r = run("resolve_skill_keywords", self.me, text="@#--all-meeting-notes-Siemens @#--all-account-notes-Siemens")
        self.assertEqual(r["status"], "ok")
        assert_no_canary(self, r)
        handles = pr.handles_in(r)
        self.assertEqual(len(handles), 2)
        self.assertIn(CANARIES["meeting_note"], json.dumps(stored(r)[0].rows))

    def test_action_items_are_still_expanded_for_the_model(self):
        r = run("resolve_skill_keywords", self.me, text="@#--all-action-items-Siemens")
        self.assertTrue(r["results"][0]["ok"])
        self.assertEqual(pr.handles_in(r), [])

    def test_another_users_lookup_is_the_not_found_path(self):
        r = run("resolve_skill_keywords", self.other, text="@#--all-meeting-notes-Siemens")
        self.assertFalse(r["results"][0]["ok"])
        assert_no_canary(self, r)
        self.assertFalse(StoredPrivateResult.objects.filter(user=self.other).exists())
