"""
Standing invariant: every agent tool declares what its RESULT may contain, and customer/people data
never reaches Claude.

Like test_outbound_approval.py this iterates the LIVE registry, so a tool added tomorrow fails here
until its author has decided what it returns. ``EXPECTED`` is the reviewed classification: changing a
tool's class is a deliberate edit to this file, which is the point.
"""

from asgiref.sync import async_to_sync
from django.test import SimpleTestCase

from agents import private_results as pr
from agents import tool_policy as policy
from agents.mcp_server import mcp_server
from realtime.voice_policy import VOICE_CONFIRM_TOOLS

PUBLIC = "public"
EXPECTED = {
    # private: the whole result is customer or people data
    "get_emails": "private", "get_slack_messages": "private", "list_account_notes": "private",
    "list_customer_contacts": "private", "list_meeting_notes": "private", "list_comments": "private",
    # mixed: named contact fields are stripped from what the model sees
    "list_team_members": "mixed", "find_person": "mixed", "email_person": "mixed",
    "get_colleague_availability": "mixed", "invite_to_meeting": "mixed",
    "list_artifacts": "mixed", "create_artifact": "mixed", "update_artifact": "mixed",
    "create_customer_contact": "mixed", "update_customer_contact": "mixed",
    # dynamic: the tool returns PrivateResult objects itself
    "list_account_people": "dynamic", "query_account_records": "dynamic", "transform_private_result": "dynamic",
    "resolve_skill_keywords": "dynamic", "send_private_result_to_claude": "dynamic",
}


class EveryToolDeclaresADataClassTests(SimpleTestCase):
    def test_every_registered_tool_declares_a_known_data_class(self):
        for name in mcp_server.list_tools():
            with self.subTest(tool=name):
                self.assertIn(mcp_server._meta[name].get("data_class"), pr.DATA_CLASSES,
                              f"{name} must declare data_class on its @tool decorator "
                              "(see agents/private_results.py).")

    def test_reviewed_classes_match_the_registry(self):
        for name, expected in EXPECTED.items():
            with self.subTest(tool=name):
                self.assertEqual(mcp_server._meta[name]["data_class"], expected)

    def test_every_other_tool_is_public_on_purpose(self):
        # A tool not listed above is "public": its result holds nothing customer- or people-specific.
        # If a new tool returns contact details, note bodies or attendee lists, classify it above.
        for name in mcp_server.list_tools():
            if name not in EXPECTED:
                with self.subTest(tool=name):
                    self.assertEqual(mcp_server._meta[name]["data_class"], PUBLIC, name)

    def test_mixed_tools_name_the_fields_they_strip(self):
        for name in mcp_server.list_tools():
            if mcp_server._meta[name]["data_class"] == "mixed":
                self.assertTrue(mcp_server._meta[name]["private_fields"], name)

    def test_a_public_tool_cannot_declare_private_fields(self):
        for name in mcp_server.list_tools():
            if mcp_server._meta[name]["data_class"] == "public":
                self.assertFalse(mcp_server._meta[name]["private_fields"], name)

    def test_the_backstop_names_every_contact_field_the_tools_expose(self):
        # The fields the "mixed" tools strip must be ones the deny-list would also catch (or be a
        # deliberate extra such as `busy` / `description`), so a tool that forgets its declaration
        # still loses its email addresses.
        for key in ("email", "phone", "attendees", "gong_notes", "zoom_notes"):
            self.assertIn(key, pr.BACKSTOP_KEYS)


class BackstopTests(SimpleTestCase):
    """A tool that returns a contact field it did not declare still does not hand it to the model."""

    def test_public_tool_that_leaks_an_email_is_scrubbed_and_logged(self):
        async def leaky(**kw):
            return {"status": "ok", "person": {"name": "Ana", "email": "ana.canary@example.com"},
                    "attendees": ["b.canary@example.com"]}

        class U:
            is_authenticated = True
            is_active = True
            pk = 1

        from unittest.mock import patch

        with patch.dict(mcp_server._registry, {"get_token_usage": leaky}):
            with self.assertLogs("agents.private_results", level="WARNING") as logs:
                result = async_to_sync(mcp_server.dispatch)("get_token_usage", {}, user=U())
        self.assertNotIn("canary", str(result))
        self.assertEqual(result["person"], {"name": "Ana"})
        # The warning names the tool, never a value.
        self.assertNotIn("canary", "\n".join(logs.output))


class SendToClaudeIsGatedEverywhereTests(SimpleTestCase):
    NAME = "send_private_result_to_claude"

    def test_it_is_in_confirm_required_and_the_voice_gate(self):
        self.assertIn(self.NAME, policy.CONFIRM_REQUIRED)
        self.assertIn(self.NAME, VOICE_CONFIRM_TOOLS)

    def test_it_is_never_skill_safe(self):
        self.assertNotIn(self.NAME, mcp_server.skill_safe_tools())
        self.assertIn(self.NAME, policy.NEVER_SKILL_SAFE)

    def test_read_aloud_is_not_skill_safe_either(self):
        self.assertNotIn("read_private_result_aloud", mcp_server.skill_safe_tools())

    def test_its_chat_approval_cannot_be_given_in_the_same_turn(self):
        self.assertIn(self.NAME, policy.SAME_TURN_APPROVAL_FORBIDDEN)
