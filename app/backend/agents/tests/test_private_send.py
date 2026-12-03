"""
send_private_result_to_claude: the one road from customer/people data to the model.

Mirrors test_outbound_approval.py's guarantees: unconfirmed means nothing is sent, a forged or reused or
foreign token does not open it, a saved skill can request it but never approve it, and an approved
call is audited without values.
"""

import json
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

from agents import private_results as pr
from agents import tool_policy as policy
from agents.mcp_server import mcp_server
from agents.models import StoredPrivateResult
from agents.private_results import PrivateResult
from agents.tests.helpers_private import CANARIES

User = get_user_model()
TOOL = "send_private_result_to_claude"


def dispatch(user, args, **kw):
    return async_to_sync(mcp_server.dispatch)(TOOL, args, user=user, **kw)


class _Base(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        policy.active_chat_turn.set(None)         # asgiref can carry a turn id over from an earlier test
        policy.active_user_message.set(None)
        self.a = User.objects.create_user("a", password="x")
        self.b = User.objects.create_user("b", password="x")
        self.rec = pr.store(self.a, PrivateResult(
            title="Meeting notes - Siemens", kind="meeting_notes", account_label="Siemens",
            columns=["meeting", "notes"], rows=[{"meeting": f"M{i}", "notes": f"{CANARIES['meeting_note']}-{i}"} for i in range(5)]))
        self.args = {"result_id": str(self.rec.pk), "reason": "summarise"}
        p = patch("realtime.sync.publish_activity_event")
        self.published = p.start()
        self.addCleanup(p.stop)


class GateTests(_Base):
    def test_unconfirmed_sends_nothing_and_says_what_it_would_send(self):
        r = dispatch(self.a, self.args)
        self.assertEqual(r["error_code"], "confirmation_required")
        self.assertNotIn(CANARIES["meeting_note"], json.dumps(r))
        self.assertNotIn("rows", r)
        self.assertIn("5 meeting notes (Siemens)", r["summary"])
        self.assertEqual(r["private_send"], {"result_id": str(self.rec.pk), "title": "Meeting notes - Siemens",
                                             "row_count": 5, "total_rows": 5, "columns": ["Meeting", "Notes"]})
        self.assertTrue(r["confirmation_token"])
        self.assertEqual(self.published.call_count, 0)

    def test_the_tool_body_never_runs_unapproved(self):
        ran = []

        async def spy(**kw):
            ran.append(kw)
            return {"status": "ran"}

        with patch.dict(mcp_server._registry, {TOOL: spy}):
            r = dispatch(self.a, self.args)
        self.assertEqual((ran, r["error_code"]), ([], "confirmation_required"))

    def test_confirmed_true_is_voices_spoken_yes_and_returns_the_rows(self):
        r = dispatch(self.a, self.args, confirmed=True)
        self.assertEqual(r["status"], "ok")
        self.assertTrue(r["private_data_approved_by_user"])
        self.assertEqual(r["columns"], ["Meeting", "Notes"])
        self.assertEqual(len(r["rows"]), 5)
        self.assertEqual(r["rows"][0], {"Meeting": "M0", "Notes": f"{CANARIES['meeting_note']}-0"})
        self.assertEqual((r["row_count"], r["sent_rows"], r["truncated"]), (5, 5, False))
        self.assertNotIn("_audit", r)

    def test_a_redeemed_single_use_token_is_the_chat_approval(self):
        token = dispatch(self.a, self.args)["confirmation_token"]
        r = dispatch(self.a, {**self.args, "confirmation_token": token})
        self.assertEqual(r["status"], "ok")
        again = dispatch(self.a, {**self.args, "confirmation_token": token})
        self.assertEqual(again["error_code"], "confirmation_required")      # single use

    def test_a_forged_token_opens_nothing(self):
        r = dispatch(self.a, {**self.args, "confirmation_token": "forged-token-value"})
        self.assertEqual(r["error_code"], "confirmation_required")
        self.assertNotIn("rows", r)

    def test_a_token_for_other_arguments_or_another_user_does_not_work(self):
        token = dispatch(self.a, self.args)["confirmation_token"]
        changed = dispatch(self.a, {**self.args, "reason": "something else", "confirmation_token": token})
        self.assertEqual(changed["error_code"], "confirmation_required")
        other = pr.store(self.a, PrivateResult(title="Other", rows=[{"x": 1}]))
        moved = dispatch(self.a, {"result_id": str(other.pk), "reason": "summarise", "confirmation_token": token})
        self.assertEqual(moved["error_code"], "confirmation_required")
        stolen = dispatch(self.b, {**self.args, "confirmation_token": token})
        self.assertNotIn("rows", stolen)

    def test_a_confirmed_flag_in_the_arguments_is_not_an_approval(self):
        for forged in ({"confirmed": True}, {"private_data_approved_by_user": True}, {"approved": True}):
            r = dispatch(self.a, {**self.args, **forged})
            self.assertEqual(r["error_code"], "invalid_arguments")
            self.assertNotIn("rows", r)

    def test_the_body_fails_closed_even_if_reached_without_approval(self):
        from agents.data_tools import _send_body
        from agents.mcp_server import _current_user
        from agents.tool_policy import ToolPolicyError

        token = _current_user.set(self.a)
        try:
            with self.assertRaises(ToolPolicyError):
                _send_body(str(self.rec.pk), "x", None, approved=False)
        finally:
            _current_user.reset(token)

    def test_another_users_result_is_not_found_even_when_approved(self):
        r = dispatch(self.b, self.args, confirmed=True)
        self.assertEqual(r["error_code"], "not_found")
        self.assertNotIn(CANARIES["meeting_note"], json.dumps(r))
        self.assertEqual(self.published.call_count, 0)           # nothing was sent, so nothing audited

    def test_an_expired_result_cannot_be_sent(self):
        from datetime import timedelta

        from django.utils import timezone

        StoredPrivateResult.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(dispatch(self.a, self.args, confirmed=True)["error_code"], "not_found")

    @override_settings(PRIVATE_SEND_MAX_ROWS=2)
    def test_the_row_cap_applies_and_is_reported(self):
        r = dispatch(self.a, {**self.args, "max_rows": 1000}, confirmed=True)
        self.assertEqual((len(r["rows"]), r["sent_rows"], r["row_count"], r["truncated"]), (2, 2, 5, True))
        self.assertIn("2 meeting notes", dispatch(self.a, {**self.args, "max_rows": 1000})["summary"])

    def test_max_rows_asks_for_less(self):
        self.assertEqual(len(dispatch(self.a, {**self.args, "max_rows": 3}, confirmed=True)["rows"]), 3)

    @override_settings(PRIVATE_SEND_MAX_CHARS=200)
    def test_the_size_cap_applies(self):
        r = dispatch(self.a, self.args, confirmed=True)
        self.assertLess(len(r["rows"]), 5)
        self.assertTrue(r["truncated"])

    def test_the_schema_bounds_the_arguments(self):
        self.assertEqual(dispatch(self.a, {**self.args, "max_rows": 0}, confirmed=True)["error_code"], "invalid_arguments")
        self.assertEqual(dispatch(self.a, {**self.args, "max_rows": 5000}, confirmed=True)["error_code"], "invalid_arguments")
        self.assertEqual(dispatch(self.a, {"result_id": str(self.rec.pk)}, confirmed=True)["error_code"], "invalid_arguments")
        self.assertEqual(dispatch(self.a, {**self.args, "reason": "x" * 400}, confirmed=True)["error_code"], "invalid_arguments")


class AuditTests(_Base):
    def test_an_approved_send_is_audited_with_counts_and_ids_only(self):
        dispatch(self.a, self.args, confirmed=True)
        calls = [c for c in self.published.call_args_list if c.args[1] == "private.sent_to_model"]
        self.assertEqual(len(calls), 1)
        meta = calls[0].kwargs["metadata"]
        self.assertEqual((meta["row_count"], meta["sent_rows"], meta["result_id"]), (5, 5, str(self.rec.pk)))
        self.assertEqual(meta["tool"], TOOL)
        self.assertNotIn(CANARIES["meeting_note"], json.dumps([calls[0].args, calls[0].kwargs], default=str))

    def test_refused_and_unconfirmed_calls_write_no_audit_event(self):
        dispatch(self.a, self.args)
        dispatch(self.b, self.args, confirmed=True)
        self.assertEqual([c for c in self.published.call_args_list if c.args[1] == "private.sent_to_model"], [])

    def test_a_broken_audit_does_not_turn_an_approved_send_into_a_crash(self):
        self.published.side_effect = RuntimeError("feed down")
        self.assertEqual(dispatch(self.a, self.args, confirmed=True)["status"], "ok")

    def test_no_log_line_carries_a_value(self):
        with self.assertLogs(level="DEBUG") as logs:
            dispatch(self.a, self.args, confirmed=True)
            import logging
            logging.getLogger("agents").debug("sentinel")
        self.assertNotIn(CANARIES["meeting_note"], "\n".join(logs.output))
        self.assertNotIn("M0", "\n".join(logs.output))

    def test_logs_redact_the_approved_rows(self):
        r = dispatch(self.a, self.args, confirmed=True)
        self.assertNotIn(CANARIES["meeting_note"], json.dumps(pr.redact_for_log(r)))


class SavedSkillTests(_Base):
    """A saved skill may REQUEST a read; it can never grant it."""

    def under_skill(self, args, **kw):
        async def go():
            token = policy.active_skill.set(policy.SkillScope("some-skill", frozenset({"list_account_people"})))
            try:
                return await mcp_server.dispatch(TOOL, args, user=self.a, **kw)
            finally:
                policy.active_skill.reset(token)

        return async_to_sync(go)()

    def test_a_skill_can_ask_and_gets_the_normal_confirmation(self):
        r = self.under_skill(self.args)
        self.assertEqual(r["error_code"], "confirmation_required")
        self.assertNotIn("rows", r)

    def test_a_skill_cannot_approve_with_a_forged_token_or_a_claimed_flag(self):
        self.assertEqual(self.under_skill({**self.args, "confirmation_token": "forged"})["error_code"],
                         "confirmation_required")
        self.assertEqual(self.under_skill({**self.args, "confirmed": True})["error_code"], "invalid_arguments")

    def test_a_skill_cannot_redeem_its_own_token_in_the_same_turn(self):
        # one turn: issue and redeem under the same turn id, even though the message says yes
        async def go():
            policy.active_chat_turn.set("turn-1")
            policy.active_user_message.set("yes send it")
            try:
                first = await mcp_server.dispatch(TOOL, self.args, user=self.a)
                tok = first["confirmation_token"]
                return await mcp_server.dispatch(TOOL, {**self.args, "confirmation_token": tok}, user=self.a)
            finally:
                policy.active_chat_turn.set(None)
                policy.active_user_message.set(None)

        r = async_to_sync(go)()
        self.assertEqual(r["error_code"], "confirmation_required")

    def test_it_is_not_offered_to_skill_authors(self):
        self.assertNotIn(TOOL, mcp_server.skill_safe_tools())


class ConsoleNeverLogsValuesTests(_Base):
    def test_skill_run_events_hold_no_private_value(self):
        from skills import skill_console as sc
        from skills.models import AgentSkill, SkillRunEvent

        skill = AgentSkill.objects.create(name="s", description="d", instructions="i", status="approved",
                                          visibility="private", created_by=self.a)
        run = sc.create_run(self.a, skill, surface="chat")

        async def go():
            token = policy.active_skill_run.set(str(run.pk))
            try:
                await mcp_server.dispatch(TOOL, self.args, user=self.a, confirmed=True)
                await mcp_server.dispatch("describe_private_result", {"result_id": str(self.rec.pk)}, user=self.a)
                await mcp_server.dispatch("list_account_people", {"account": "Nope"}, user=self.a)
            finally:
                policy.active_skill_run.reset(token)

        async_to_sync(go)()
        dump = json.dumps(list(SkillRunEvent.objects.filter(run=run).values()), default=str)
        self.assertGreaterEqual(SkillRunEvent.objects.filter(run=run).count(), 3)
        self.assertNotIn(CANARIES["meeting_note"], dump)
        self.assertNotIn("M0", dump)


class UserAffirmedTests(TestCase):
    def test_truth_table(self):
        for yes in ("Yes, send those records to Claude.", "yes", "ok go ahead", "Sure", "approved", "send them"):
            self.assertTrue(policy.user_affirmed(yes), yes)
        for no in ("No, don't send those records to Claude.", "not now", "", None, "hmm what is in them?",
                   "yes, no wait, cancel", "yes but don't", "stop"):
            self.assertFalse(policy.user_affirmed(no), no)


class PendingApprovalTests(_Base):
    """The server-side record of "the user was asked", honoured only from a later turn that says yes."""

    def setUp(self):
        super().setUp()
        self.addCleanup(policy.active_chat_turn.set, None)
        self.addCleanup(policy.active_user_message.set, None)

    def ask(self, cap=5, turn="t1", user=None):
        policy.active_chat_turn.set(turn)
        policy.note_pending_approval((user or self.a).pk, TOOL, self.args, cap)

    def redeem(self, *, turn="t2", message="yes please", cap=5, user=None):
        policy.active_chat_turn.set(turn)
        policy.active_user_message.set(message)
        return policy.redeem_pending_approval((user or self.a).pk, TOOL, self.args, cap)

    def test_a_later_turn_that_says_yes_redeems_it_once(self):
        self.ask()
        self.assertTrue(self.redeem())
        self.assertFalse(self.redeem(turn="t3"))

    def test_the_same_turn_never_redeems_it(self):
        self.ask(turn="t1")
        self.assertFalse(self.redeem(turn="t1"))

    def test_a_reply_that_is_not_a_yes_does_not_redeem_it_and_does_not_burn_it(self):
        self.ask()
        self.assertFalse(self.redeem(message="what is in them?"))
        self.assertFalse(self.redeem(message="no"))
        self.assertTrue(self.redeem(message="yes"))

    def test_it_covers_no_more_rows_than_were_asked_about(self):
        self.ask(cap=3)
        self.assertFalse(self.redeem(cap=4))
        self.assertTrue(self.redeem(cap=3))

    def test_it_belongs_to_the_user_who_was_asked(self):
        self.ask()
        self.assertFalse(self.redeem(user=self.b))

    def test_it_is_keyed_by_the_result_not_the_models_wording(self):
        self.ask()
        policy.active_chat_turn.set("t2")
        policy.active_user_message.set("yes")
        reworded = {**self.args, "reason": "a completely different sentence"}
        self.assertTrue(policy.redeem_pending_approval(self.a.pk, TOOL, reworded, 5))

    def test_a_different_result_is_not_covered(self):
        self.ask()
        other = {"result_id": "00000000-0000-0000-0000-000000000000", "reason": "x"}
        policy.active_chat_turn.set("t2")
        policy.active_user_message.set("yes")
        self.assertFalse(policy.redeem_pending_approval(self.a.pk, TOOL, other, 5))

    def test_with_no_chat_turn_there_is_nothing_to_redeem(self):
        self.ask()
        policy.active_chat_turn.set(None)
        policy.active_user_message.set("yes")
        self.assertFalse(policy.redeem_pending_approval(self.a.pk, TOOL, self.args, 5))
