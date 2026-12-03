"""
create_action_item goes through the app's own endpoint (POST /airtable/action-items/) via the REST
bridge - never the ORM - so the agent gets the endpoint's exact rules: account membership, the shared
"Admin" workspace, the assignment rule, the Airtable write-through and the scheduler mirror.
Airtable is patched; everything else is real.
"""

from unittest import mock

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from accounts.models import Account
from agents import rest_bridge
from agents.mcp_server import mcp_server
from airtable_sync.models import AirtableAccount, AirtableActionItem
from team.models import TeamMember, UserProfile

User = get_user_model()


def run(user, **args):
    return async_to_sync(mcp_server.dispatch)("create_action_item", args, user=user)


class CreateActionItemThroughTheEndpointTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.push = mock.patch("airtable_sync.write_back.push_action_item_create", return_value="recNEW").start()
        mock.patch("airtable_sync.sync.mirror_action_item_to_scheduler").start()
        self.addCleanup(mock.patch.stopall)

        # A plain user (Basic, not staff, no staff_view_override).
        self.me = User.objects.create_user("liz", email="liz@twilio.com", password="x")
        UserProfile.objects.create(user=self.me, timezone="UTC", display_name="Liz Kane")
        self.me_m = TeamMember.objects.create(user=self.me, full_name="Liz Kane", email="liz@twilio.com")
        self.other = User.objects.create_user("eve", email="eve@twilio.com", password="x")
        UserProfile.objects.create(user=self.other, timezone="UTC")
        self.other_m = TeamMember.objects.create(user=self.other, full_name="Eve Other", email="eve@twilio.com")

        self.acme = Account.objects.create(company_name="Acme Corp", airtable_id="recACME")
        self.acme.team_members.add(self.me_m)
        AirtableAccount.objects.create(airtable_id="recACME", name="Acme Corp")
        self.globex = Account.objects.create(company_name="Globex", airtable_id="recGLOB")
        self.globex.team_members.add(self.other_m)
        AirtableAccount.objects.create(airtable_id="recGLOB", name="Globex")
        self.admin_at = AirtableAccount.objects.create(airtable_id="recADMIN", name="ADMIN")

    def test_the_call_reaches_the_rest_endpoint(self):
        with mock.patch("agents.rest_bridge.call", wraps=rest_bridge.call) as spy:
            r = run(self.me, task="Send SOW", account_name="Acme Corp")
        self.assertEqual(r["status"], "created", r)
        posts = [c for c in spy.call_args_list if c.args[1:3] == ("POST", "airtable/action-items/")]
        self.assertEqual(len(posts), 1)
        # Name only: no account id is ever sent from the agent.
        body = posts[0].kwargs["data"]
        self.assertEqual(body["account_name"], "Acme Corp")
        self.assertNotIn("account", body)
        self.push.assert_called_once()  # the endpoint's Airtable write-through ran

    def test_a_normal_account_the_caller_is_on_is_linked(self):
        r = run(self.me, task="Send SOW", account_name="acme")
        self.assertEqual((r["status"], r["account_name"]), ("created", "Acme Corp"), r)
        self.assertEqual(AirtableActionItem.objects.get(task="Send SOW").account.name, "Acme Corp")

    def test_admin_lands_on_the_shared_admin_account_without_a_403(self):
        r = run(self.me, task="Slack / Email", account_name="Admin")
        self.assertEqual((r["status"], r["account_name"]), ("created", "ADMIN"), r)
        self.assertEqual(AirtableActionItem.objects.get(task="Slack / Email").account_id, self.admin_at.pk)
        self.assertFalse(self.me.is_staff)

    def test_an_account_the_caller_is_not_on_is_not_even_a_candidate(self):
        # Resolution only sees accounts the caller can see, so "Globex" does not resolve: the item is
        # saved under No Account, said so, and Globex is never offered.
        r = run(self.me, task="Spy", account_name="Globex")
        self.assertEqual((r["status"], r["account_name"]), ("created", None), r)
        self.assertIn("No Account", r["account_fallback"])
        self.assertNotIn("Globex", r["account_candidates"])
        self.assertIsNone(AirtableActionItem.objects.get(task="Spy").account)

    def test_the_endpoint_still_refuses_an_account_the_caller_is_not_on(self):
        # Defence in depth: even if a name slipped past resolution, the view's own membership rule says no.
        with mock.patch("agents.mcp_server._resolve_visible_account_name", return_value=("Globex", [])):
            r = run(self.me, task="Spy", account_name="Globex")
        self.assertEqual(r["error_code"], "forbidden", r)
        self.assertEqual(AirtableActionItem.objects.count(), 0)
        self.push.assert_not_called()
        self.assertNotIn("Traceback", str(r))

    def test_an_unresolvable_name_is_reported_with_candidates_not_silently_unlinked(self):
        r = run(self.me, task="t", account_name="Zzyzx Industries")
        self.assertEqual(r["status"], "created", r)
        self.assertIsNone(r["account_name"])
        self.assertIn("Zzyzx Industries", r["account_fallback"])
        self.assertEqual(r["account_candidates"], [])

    def test_the_assignee_rule_is_the_endpoints(self):
        # A Basic user may not hand an item to someone who is not on the item's account.
        r = run(self.me, task="t", account_name="Acme Corp", assignee_name="Eve Other")
        self.assertEqual(r["error_code"], "invalid_arguments", r)
        self.assertIn("assign", r["message"].lower())
        self.assertEqual(AirtableActionItem.objects.count(), 0)

    def test_assigning_to_a_teammate_on_the_account_works(self):
        self.acme.team_members.add(self.other_m)
        r = run(self.me, task="t", account_name="Acme Corp", assignee_name="Eve Other")
        self.assertEqual(r["status"], "created", r)
        item = AirtableActionItem.objects.get(task="t")
        self.assertEqual((item.assignee_name, item.assignee_airtable_id), ("Eve Other", str(self.other_m.pk)))

    def test_it_defaults_to_the_caller_as_assignee(self):
        run(self.me, task="Mine")
        self.assertEqual(AirtableActionItem.objects.get(task="Mine").assignee_name, "Liz Kane")

    def test_a_failed_airtable_write_leaves_nothing_and_leaks_nothing(self):
        self.push.return_value = None
        r = run(self.me, task="t", account_name="Acme Corp")
        self.assertEqual(r["error_code"], "upstream_unavailable", r)
        self.assertEqual(AirtableActionItem.objects.count(), 0)

    def test_arguments_the_schema_forbids_are_refused(self):
        for bad in ({"account": 18}, {"status": "Archived"}, {"priority": "Urgent!!"}, {"owner": 1}, {"airtable_id": "rec1"}):
            with self.subTest(bad=bad):
                r = run(self.me, task="t", **bad)
                self.assertEqual(r["error_code"], "invalid_arguments", r)
        self.assertEqual(AirtableActionItem.objects.count(), 0)

    def test_the_tool_has_no_orm_write_left(self):
        # Belt and braces next to the source scan: creating through the ORM would skip the endpoint.
        with mock.patch("agents.rest_bridge.call", side_effect=rest_bridge.call) as spy:
            run(self.me, task="t")
        self.assertTrue(any(c.args[1] == "POST" for c in spy.call_args_list))
