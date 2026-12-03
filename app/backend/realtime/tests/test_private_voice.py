"""
Customer and people data on the VOICE surface: the model never hears it, the server says a counts-only
line and files the rows in the call's session, and Claude may read them only after a spoken yes.
"""

import json
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

from agents import private_results as pr
from agents.models import AgentSession, StoredPrivateResult, ToolCall
from agents.tests.helpers_private import CANARIES, all_canaries, seed_siemens
from realtime.tests.test_voice_agent import VOICE_SETTINGS, FakeClient, _Round, _tool_use
from realtime.voice_agent import VoiceAgent, dispatch_confirmed
from realtime.voice_persistence import ToolCallRecord, record_tool_calls
from realtime.voice_policy import VOICE_CONFIRM_TOOLS, spoken_summary

User = get_user_model()
SPOKEN_FORMS = [c.replace("@", " at ").replace(".", " dot ") for c in CANARIES.values() if "@" in c]


class RecClient(FakeClient):
    """The scripted voice client, recording each request as JSON at the moment it is made."""

    def __init__(self, rounds):
        super().__init__(rounds)
        self.requests: list[str] = []
        original = self.messages.stream

        def stream(**kw):
            self.requests.append(json.dumps(kw, default=str))
            return original(**kw)

        self.messages.stream = stream

    def everything(self) -> str:
        return "\n".join(self.requests)


def drive(agent, utterance="go"):
    async def go():
        messages: list = []
        events = [e async for e in agent.run_turn(utterance, messages)]
        return events, messages

    return async_to_sync(go)()


@override_settings(**VOICE_SETTINGS)
class VoicePrivateTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.s = seed_siemens()
        self.user = self.s["owner"]
        self.session = AgentSession.objects.create(user=self.user, title="Voice: test")
        for target in ("realtime.sync.publish_activity_event",):
            p = patch(target)
            p.start()
            self.addCleanup(p.stop)

    def agent(self, rounds, **kw):
        client = RecClient(rounds)
        return client, VoiceAgent(user=self.user, client=client, session_id=self.session.pk, **kw)

    def assert_clean(self, text, msg=""):
        for c in all_canaries() + SPOKEN_FORMS:
            self.assertNotIn(c, text, f"{msg}: {c!r}")

    def test_the_server_speaks_a_counts_only_line_and_the_rows_land_in_the_session(self):
        client, agent = self.agent([
            _Round(["Let me look that up."], blocks=[_tool_use("list_account_people", account="Siemens", format="emails")]),
            _Round(["Done."]),
        ])
        events, messages = drive(agent, "read me the emails on Siemens")
        self.assert_clean(client.everything(), "voice model requests")
        self.assert_clean(json.dumps(messages, default=str), "voice message history")
        found = [e for e in events if e.kind == "private_result"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].text, "I found 4 email addresses and put them in your chat session.")
        rec = StoredPrivateResult.objects.get()
        self.assertEqual((rec.session_id, rec.user_id, found[0].payload["id"]), (self.session.pk, self.user.pk, str(rec.pk)))
        self.assertIn(CANARIES["customer_email"], json.dumps(rec.rows))
        # the line is separate from anything the model said
        self.assertNotIn(found[0].text, "".join(e.text for e in events if e.kind == "speak"))

    def test_the_spoken_line_comes_between_utterances_after_the_tool(self):
        _, agent = self.agent([_Round(["Looking."], blocks=[_tool_use("list_account_people", account="Siemens")]), _Round(["Done."])])
        kinds = [e.kind for e in drive(agent)[0]]
        self.assertLess(kinds.index("tool_finished"), kinds.index("private_result"))
        self.assertLess(kinds.index("private_result"), len(kinds) - 1 - kinds[::-1].index("speak"))

    def test_tool_call_rows_hold_no_value(self):
        _, agent = self.agent([_Round([], blocks=[_tool_use("list_account_people", account="Siemens")]), _Round(["Done."])])
        drive(agent)
        async_to_sync(record_tool_calls)(None, agent.records)
        self.assert_clean(json.dumps(list(ToolCall.objects.values("arguments", "result")), default=str), "ToolCall")

    def test_a_user_who_is_not_on_the_account_gets_no_data_and_no_line(self):
        eve = User.objects.create_user("eve", password="x")
        client = RecClient([_Round([], blocks=[_tool_use("list_account_people", account="Siemens")]), _Round(["Sorry."])])
        events, _ = drive(VoiceAgent(user=eve, client=client, session_id=self.session.pk))
        self.assertEqual([e for e in events if e.kind == "private_result"], [])
        self.assertFalse(StoredPrivateResult.objects.filter(user=eve).exists())
        self.assert_clean(client.everything())

    # ── read aloud ────────────────────────────────────────────────────────────

    def make_result(self):
        return pr.store(self.user, pr.PrivateResult(
            title="Email addresses - Siemens", columns=["email"], kind="email addresses",
            rows=[{"email": f"p{i}.canary@siemens-test.example"} for i in range(30)]), session_id=self.session.pk)

    @override_settings(PRIVATE_READ_ALOUD_MAX_ROWS=3)
    def test_read_aloud_is_spoken_by_the_server_capped_and_never_reaches_the_model(self):
        rec = self.make_result()
        client, agent = self.agent([
            _Round(["Reading."], blocks=[_tool_use("read_private_result_aloud", result_id=str(rec.pk), max_rows=50)]),
            _Round(["That is all."]),
        ])
        events, messages = drive(agent)
        spoken = [e for e in events if e.kind == "server_speak"]
        self.assertEqual(len(spoken), 1)
        self.assertIn("p0 dot canary at siemens-test dot example", spoken[0].text)
        self.assertIn("3.", spoken[0].text)
        self.assertNotIn("4. p3", spoken[0].text)                           # hard cap
        self.assertIn("And 27 more, which are on your screen.", spoken[0].text)
        for needle in ("p0.canary", "p0 dot canary", "siemens-test"):
            self.assertNotIn(needle, client.everything())
            self.assertNotIn(needle, json.dumps(messages, default=str))
        placeholder = json.loads(client.requests[1])["messages"][-1]["content"][0]["content"]
        self.assertIn("read_aloud_rows", placeholder)
        self.assertIn("You cannot see it", placeholder)

    def test_read_aloud_is_unavailable_in_chat(self):
        from agents.mcp_server import mcp_server

        rec = self.make_result()
        r = async_to_sync(mcp_server.dispatch)("read_private_result_aloud", {"result_id": str(rec.pk)}, user=self.user)
        self.assertEqual(r["error_code"], "not_available")

    def test_read_aloud_refuses_someone_elses_result(self):
        eve = User.objects.create_user("eve", password="x")
        rec = self.make_result()
        client = RecClient([_Round([], blocks=[_tool_use("read_private_result_aloud", result_id=str(rec.pk))]), _Round(["no"])])
        events, _ = drive(VoiceAgent(user=eve, client=client, session_id=None))
        self.assertEqual([e for e in events if e.kind == "server_speak"], [])

    # ── the spoken yes ────────────────────────────────────────────────────────

    def test_the_gate_says_how_many_and_what_kind_before_anything_is_sent(self):
        rec = pr.store(self.user, pr.PrivateResult(title="Meeting notes - Siemens", kind="meeting_notes", account_label="Siemens",
                                                   rows=[{"n": "x"}] * 41))
        said = spoken_summary("send_private_result_to_claude", {"result_id": str(rec.pk), "reason": "summarise"})
        self.assertIn("41 meeting notes for Siemens", said)
        self.assertIn("to Claude", said)
        self.assertEqual(VOICE_CONFIRM_TOOLS["send_private_result_to_claude"].category, "privacy")

    def test_the_gate_survives_an_unknown_result(self):
        self.assertIn("private results", spoken_summary("send_private_result_to_claude", {"result_id": "x"}))

    def test_asking_to_send_arms_the_confirmation_and_sends_nothing(self):
        rec = self.make_result()
        client, agent = self.agent([
            _Round(["Let me read."], blocks=[_tool_use("send_private_result_to_claude", result_id=str(rec.pk), reason="summarise")]),
            _Round(["Shall I?"]),
        ])
        drive(agent)
        self.assertIsNotNone(agent.state.pending)
        self.assertEqual(agent.state.pending.tool_name, "send_private_result_to_claude")
        self.assertIn("30", agent.state.pending.spoken)
        self.assertNotIn("p0.canary", client.everything())

    def test_after_the_spoken_yes_the_rows_reach_the_model_and_the_audit_row_has_no_values(self):
        rec = self.make_result()
        result, record = async_to_sync(dispatch_confirmed)(
            "send_private_result_to_claude", {"result_id": str(rec.pk), "reason": "summarise", "max_rows": 2},
            self.user, session_id=self.session.pk)
        self.assertEqual(len(result["rows"]), 2)
        self.assertIn("p0.canary", json.dumps(result))             # the model is given them: the caller said yes
        self.assertNotIn("p0.canary", json.dumps(record.result, default=str))
        async_to_sync(record_tool_calls)(None, [record])
        self.assertNotIn("canary", json.dumps(list(ToolCall.objects.values("result")), default=str))

    def test_without_the_yes_dispatch_asks_again(self):
        from agents.mcp_server import mcp_server

        rec = self.make_result()
        r = async_to_sync(mcp_server.dispatch)(
            "send_private_result_to_claude", {"result_id": str(rec.pk), "reason": "summarise"}, user=self.user)
        self.assertEqual(r["error_code"], "confirmation_required")
        self.assertNotIn("canary", json.dumps(r))
