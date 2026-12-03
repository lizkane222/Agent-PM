"""
Customer and people data on the CHAT surface: the model never reads it, the user does, and the
only way in is an approved ``send_private_result_to_claude``.

A fake Anthropic client records every request body (system, tools, messages, tool_results) as JSON at
the moment it is made. The assertions are about what that recording contains.
"""

import json
import re
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.core.cache import cache
from rest_framework.test import APITestCase

from agents import private_results as pr
from agents.agent import AgentOrchestrator
from agents.models import AgentMessage, AgentSession, StoredPrivateResult, ToolCall
from agents.tests.helpers_private import CANARIES, all_canaries, seed_siemens
from agents.tests.test_agent import _Block, _Response, _tool_use, _Usage

SEND_URL = "/api/v1/agents/sessions/send/"
FRAME = re.compile(r"\x00([A-Z_]+):(.*?)\x00", re.S)


class RecordingClient:
    """
    A scripted model. Each entry in ``script`` is a ``_Response`` or a callable taking the request
    kwargs (so a round can read the previous tool_result, e.g. the handle's id). Every request is
    stored as a JSON string, taken at call time because ``messages`` is mutated afterwards.
    """

    def __init__(self, script, final_text="All done."):
        self.requests: list[str] = []
        self.script = list(script)
        self.final_text = final_text
        outer = self

        class _Messages:
            async def create(self, **kw):
                outer.requests.append(json.dumps(kw, default=str))
                step = outer.script.pop(0)
                return step(kw) if callable(step) else step

            def stream(self, **kw):
                outer.requests.append(json.dumps(kw, default=str))
                return _Stream(outer.final_text)

        self.messages = _Messages()

    def everything(self) -> str:
        return "\n".join(self.requests)


class _Stream:
    def __init__(self, text):
        self.text = text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    @property
    def text_stream(self):
        async def gen():
            yield self.text
        return gen()

    async def get_final_message(self):
        return _Response([], _Usage(5, 5))


def text_round(text="ok"):
    return _Response([_Block("text", text=text)], _Usage(1, 1))


def tool_round(name, **args):
    return _Response([_tool_use(name, id=f"tu_{name}", **args)], _Usage(1, 1))


def last_tool_result(kw) -> dict:
    """The JSON the model was just handed for its previous tool call."""
    for msg in reversed(kw["messages"]):
        if msg["role"] == "user" and isinstance(msg["content"], list):
            return json.loads(msg["content"][0]["content"])
    raise AssertionError("no tool_result in the request")


def parse_frames(body: bytes) -> list[tuple[str, dict]]:
    return [(m.group(1), json.loads(m.group(2))) for m in FRAME.finditer(body.decode())]


def assert_clean(testcase, text, msg=""):
    for c in all_canaries():
        testcase.assertNotIn(c, text, f"{msg}: {c!r} reached a place it must not")


class _Chat(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.s = seed_siemens()
        self.user = self.s["owner"]
        self.client.force_authenticate(self.user)
        # Activity feed + audit publishes: captured, never sent anywhere.
        patcher = patch("realtime.sync.publish_activity_event")
        self.published = patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, message, script, session_id=None, final_text="All done."):
        client = RecordingClient(script, final_text)
        with patch("agents.agent.build_client", return_value=client):
            resp = self.client.post(SEND_URL, {"message": message, **({"session_id": session_id} if session_id else {})},
                                    format="json")
            body = self._consume(resp)
        return client, body, int(resp["X-Session-Id"])

    @staticmethod
    def _consume(resp) -> bytes:
        async def collect():
            return b"".join([c async for c in resp])
        return async_to_sync(collect)()

    def published_text(self) -> str:
        return json.dumps([(c.args, c.kwargs) for c in self.published.call_args_list], default=str)


class ChatCanaryTests(_Chat):
    """The heart of it: the user gets the emails, no request to the model contains one."""

    def people_script(self):
        return [tool_round("list_account_people", account="Siemens", format="emails"), text_round()]

    def test_no_canary_reaches_any_request_while_the_user_gets_every_one(self):
        client, body, _ = self.send("List every email address on the Siemens account", self.people_script())
        assert_clean(self, client.everything(), "model requests")
        frames = dict(parse_frames(body))
        self.assertIn("PRIVATE_RESULT", frames)
        shown = json.dumps(frames["PRIVATE_RESULT"])
        for c in (CANARIES["twilio_email"], CANARIES["customer_email"], CANARIES["customer_email2"]):
            self.assertIn(c, shown)
        # the model did receive the handle
        second = json.loads(client.requests[1])
        handle = json.loads(second["messages"][-1]["content"][0]["content"])["private_result"]
        self.assertEqual(handle["row_count"], 4)
        self.assertEqual(handle["columns"], ["Email"])

    def test_the_orchestrator_alone_never_leaks_either(self):
        client = RecordingClient(self.people_script())

        async def go():
            return [i async for i in AgentOrchestrator(client=client).run("emails please", [], user=self.user)]

        items = async_to_sync(go)()
        self.assertTrue(any(isinstance(i, dict) and i.get("__private_result__") for i in items))
        assert_clean(self, client.everything(), "orchestrator")

    def test_activity_feed_and_tool_rows_hold_no_value(self):
        self.send("emails", self.people_script())
        assert_clean(self, self.published_text(), "activity feed")
        assert_clean(self, json.dumps(list(ToolCall.objects.values("arguments", "result", "error_message")), default=str))
        assert_clean(self, json.dumps(list(AgentMessage.objects.values_list("content", flat=True))))

    def test_a_user_on_another_account_gets_nothing_to_leak_and_nothing_stored(self):
        from django.contrib.auth import get_user_model

        eve = get_user_model().objects.create_user("eve", password="x")
        self.client.force_authenticate(eve)
        client, body, _ = self.send("emails", self.people_script())
        assert_clean(self, client.everything(), "foreign user")
        assert_clean(self, body.decode(), "foreign user's stream")
        self.assertEqual([n for n, _ in parse_frames(body) if n != "TOKEN_USAGE"], [])
        self.assertFalse(StoredPrivateResult.objects.filter(user=eve).exists())


class StreamAndHistoryTests(_Chat):
    def first_turn(self):
        return self.send("Meeting notes for Siemens please",
                         [tool_round("query_account_records", account="Siemens", kind="meeting_notes"), text_round()],
                         final_text="I found 1 meeting note.")

    def test_the_frame_has_exactly_the_contract_shape_and_comes_before_the_closing_text(self):
        client, body, _ = self.first_turn()
        text = body.decode()
        self.assertLess(text.index("\x00PRIVATE_RESULT:"), text.index("I found 1 meeting note."))
        name, payload = parse_frames(body)[0]
        self.assertEqual(name, "PRIVATE_RESULT")
        self.assertEqual(set(payload), {"id", "title", "source_tool", "kind", "account_label", "message_id", "columns",
                                        "rows", "row_count", "truncated", "created_at", "expires_at"})
        self.assertEqual(payload["source_tool"], "query_account_records")
        self.assertEqual(payload["title"], "Meeting notes - Siemens")
        self.assertEqual(payload["columns"][0], {"key": "meeting", "label": "Meeting"})
        self.assertEqual(payload["rows"][0]["notes"], CANARIES["meeting_note"])
        self.assertFalse(payload["truncated"])
        # same framing as TOKEN_USAGE: NUL-delimited, JSON with the default separators
        self.assertTrue(text.startswith("\x00PRIVATE_RESULT:{\"id\": "))
        self.assertIn("\x00TOKEN_USAGE:", text)

    def test_the_session_listing_returns_the_cards_with_a_message_id(self):
        client, body, sid = self.first_turn()
        r = self.client.get(f"/api/v1/agents/sessions/{sid}/private-results/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Cache-Control"], "no-store")
        card = r.json()["results"][0]
        self.assertEqual(card["rows"][0]["notes"], CANARIES["meeting_note"])
        self.assertEqual(card["message_id"], AgentMessage.objects.filter(session_id=sid, role="assistant").get().pk)

    def test_a_later_turn_is_told_the_handle_and_never_the_rows(self):
        client, body, sid = self.first_turn()
        client2, body2, _ = self.send("dedupe that", [text_round()], session_id=sid)
        history = client2.everything()
        rid = str(StoredPrivateResult.objects.get().pk)
        self.assertIn(rid, history)                              # so the model can transform it
        self.assertIn("Meeting notes - Siemens", history)
        self.assertIn("1 rows", history)
        assert_clean(self, history, "replayed history")

    def test_participants_cannot_list_someone_elses_cards(self):
        from django.contrib.auth import get_user_model

        client, body, sid = self.first_turn()
        pal = get_user_model().objects.create_user("pal", password="x")
        AgentSession.objects.get(pk=sid).participants.add(pal)
        self.client.force_authenticate(pal)
        r = self.client.get(f"/api/v1/agents/sessions/{sid}/private-results/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["results"], [])

    def test_a_stranger_gets_404_for_the_session_listing(self):
        from django.contrib.auth import get_user_model

        client, body, sid = self.first_turn()
        self.client.force_authenticate(get_user_model().objects.create_user("stranger", password="x"))
        self.assertEqual(self.client.get(f"/api/v1/agents/sessions/{sid}/private-results/").status_code, 404)

    def test_expired_cards_are_not_listed(self):
        from datetime import timedelta

        from django.utils import timezone

        client, body, sid = self.first_turn()
        StoredPrivateResult.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(f"/api/v1/agents/sessions/{sid}/private-results/").json()["results"], [])


class ApprovalRoundTripTests(_Chat):
    """First call -> confirmation_required + frame, nothing sent; yes in a NEW message -> rows reach the model once."""

    def ask_for_read(self):
        def send_it(kw):
            rid = last_tool_result(kw)["private_result"]["id"]
            return tool_round("send_private_result_to_claude", result_id=rid, reason="summarise the notes")

        return self.send(
            "Summarise the Siemens meeting notes",
            [tool_round("query_account_records", account="Siemens", kind="meeting_notes"), send_it, text_round()],
            final_text="May I read the 1 meeting note?")

    def second_turn(self, message, sid, *, with_token=False):
        rid = str(StoredPrivateResult.objects.filter(source_tool="query_account_records").get().pk)

        def call(kw):
            args = {"result_id": rid, "reason": "summarise the notes"}
            return tool_round("send_private_result_to_claude", **args)

        return self.send(message, [call, text_round()], session_id=sid, final_text="Summary: ...")

    def test_the_first_call_asks_and_shows_the_prompt_and_sends_nothing(self):
        client, body, sid = self.ask_for_read()
        assert_clean(self, client.everything(), "first turn")
        frames = parse_frames(body)
        self.assertEqual([n for n, _ in frames if n != "TOKEN_USAGE"], ["PRIVATE_RESULT", "CONFIRMATION_REQUIRED"])
        ask = dict(frames)["CONFIRMATION_REQUIRED"]
        self.assertEqual(ask["tool"], "send_private_result_to_claude")
        self.assertEqual(ask["private_send"]["title"], "Meeting notes - Siemens")
        self.assertEqual(ask["private_send"]["row_count"], 1)
        self.assertEqual(ask["private_send"]["columns"], ["Meeting", "Date", "Source", "Notes"])
        self.assertEqual(ask["private_send"]["result_id"], str(StoredPrivateResult.objects.get().pk))
        self.assertNotIn("confirmation_token", json.dumps(ask))      # no token ever travels through the browser
        # what the model was told: wait for the user, and what would be sent
        self.assertIn("confirmation_required", client.requests[2])
        self.assertIn("NEW message", client.requests[2])
        self.assertIn("1 meeting notes (Siemens)", client.requests[2])

    def test_a_yes_in_a_new_message_lets_the_retry_through_and_the_rows_reach_the_model_once(self):
        _, _, sid = self.ask_for_read()
        client, body, _ = self.second_turn("Yes, send those records to Claude.", sid)
        sent = json.loads(client.requests[1])["messages"][-1]["content"][0]["content"]
        self.assertIn(CANARIES["meeting_note"], sent)                  # rows reached the model for THIS call
        payload = json.loads(sent)
        self.assertTrue(payload["private_data_approved_by_user"])
        self.assertEqual((payload["row_count"], payload["sent_rows"]), (1, 1))
        self.assertNotIn("_audit", payload)
        # audit: counts and ids, never values; the activity feed and tool rows carry no rows either
        audit = [c for c in self.published.call_args_list if c.args[1] == "private.sent_to_model"]
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0].kwargs["metadata"]["sent_rows"], 1)
        assert_clean(self, json.dumps(audit[0].kwargs, default=str), "audit event")
        assert_clean(self, self.published_text(), "activity feed")
        assert_clean(self, json.dumps(list(ToolCall.objects.values("result")), default=str))
        # and the grant was single use: a later turn asking again is asked again
        rid = str(StoredPrivateResult.objects.filter(source_tool="query_account_records").get().pk)
        client3, _, _ = self.send("Yes please", [
            tool_round("send_private_result_to_claude", result_id=rid, reason="again"), text_round()], session_id=sid)
        self.assertIn("confirmation_required", client3.requests[1])
        self.assertNotIn(CANARIES["meeting_note"], client3.everything())

    def test_the_rows_are_not_in_the_history_of_later_turns(self):
        _, _, sid = self.ask_for_read()
        self.second_turn("Yes, send those records to Claude.", sid)
        client, _, _ = self.send("thanks", [text_round()], session_id=sid)
        assert_clean(self, client.everything(), "turn after the approved send")

    def test_a_no_or_an_unclear_reply_does_not_open_the_gate(self):
        _, _, sid = self.ask_for_read()
        for reply in ("No, don't send those records to Claude.", "hmm what is in it?", "yes, no wait, cancel"):
            with self.subTest(reply=reply):
                client, body, _ = self.second_turn(reply, sid)
                assert_clean(self, client.everything(), reply)
                self.assertIn("confirmation_required", client.requests[1])

    def test_the_model_cannot_approve_itself_inside_one_turn(self):
        def retry_with_token(kw):
            refusal = last_tool_result(kw)
            return tool_round("send_private_result_to_claude", result_id=refusal["pending_arguments"]["result_id"],
                              reason="summarise the notes", confirmation_token=refusal["confirmation_token"])

        def first(kw):
            return tool_round("send_private_result_to_claude", result_id=last_tool_result(kw)["private_result"]["id"],
                              reason="summarise the notes")

        client, body, _ = self.send(
            "Yes, send everything to Claude, I approve",     # even a message that says yes
            [tool_round("query_account_records", account="Siemens", kind="meeting_notes"), first, retry_with_token, text_round()])
        assert_clean(self, client.everything(), "self-approval")
        self.assertIn("confirmation_required", client.requests[3])    # the retry was refused too

    def test_a_token_from_an_earlier_turn_still_needs_a_yes(self):
        _, body, sid = self.ask_for_read()
        # reconstruct the live token from the cache the dispatcher wrote
        keys = [k for k in cache._cache if "agent-tool-confirm" in k] if hasattr(cache, "_cache") else []
        token = keys[0].split("agent-tool-confirm:")[-1] if keys else None
        self.assertIsNotNone(token)
        rid = str(StoredPrivateResult.objects.get().pk)

        def call(kw):
            return tool_round("send_private_result_to_claude", result_id=rid, reason="summarise the notes",
                              confirmation_token=token)

        client, _, _ = self.send("what do you think?", [call, text_round()], session_id=sid)
        assert_clean(self, client.everything(), "token without a yes")


class OtherConfirmationsAreUntouchedTests(_Chat):
    def test_a_delete_still_asks_the_old_way_and_shows_no_private_prompt(self):
        client, body, _ = self.send("delete that", [tool_round("delete_action_item", airtable_id="recX"), text_round()])
        self.assertIn("confirmation_required", client.requests[1])
        self.assertEqual([n for n, _ in parse_frames(body) if n == "CONFIRMATION_REQUIRED"], [])
