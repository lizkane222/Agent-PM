"""
Skills and private data: a `@#--all-meeting-notes-...` lookup is resolved on the server into a private
result owned by the runner. The prompt (chat), the script (voice), the staged parts and the Console
carry a handle, never the content.
"""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.test import APITestCase

from agents.models import StoredPrivateResult
from agents.tests.helpers_private import CANARIES, all_canaries, patch_writebacks, seed_siemens
from agents.tests.test_private_chat import RecordingClient, parse_frames, text_round, tool_round
from skills.models import AgentSkill, SkillRunEvent

User = get_user_model()
URL = "/api/v1/skills/agent-skills/"
SEND = "/api/v1/agents/sessions/send/"

INSTRUCTIONS = (
    "Write the account review.\n"
    "Meeting notes: @#--all-meeting-notes-${account_name}\n"
    "Account notes: @#--all-account-notes-${account_name}\n"
    "Artifacts: @#--all-artifacts-${account_name}\n"
    "Open work: @#--all-action-items-${account_name}\n")


class _Base(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.s = seed_siemens()
        self.user, self.account = self.s["owner"], self.s["account"]
        self.skill = AgentSkill.objects.create(
            name="account-review", description="d", instructions=INSTRUCTIONS, status="approved",
            visibility="private", created_by=self.user, context_defaults={"needs_accounts": True})
        self.client.force_authenticate(self.user)
        p = patch("realtime.sync.publish_activity_event")
        p.start()
        self.addCleanup(p.stop)

    def assert_clean(self, text, msg=""):
        for c in all_canaries():
            self.assertNotIn(c, text, f"{msg}: {c!r}")

    def run_skill(self, **extra):
        return self.client.post(f"{URL}{self.skill.pk}/run/", {"account_ids": [self.account.pk], **extra}, format="json")


class PromptCarriesOnlyHandlesTests(_Base):
    def test_no_value_in_the_prompt_the_script_or_the_response(self):
        r = self.run_skill()
        self.assertEqual(r.status_code, 200, r.data)
        self.assert_clean(json.dumps(r.data), "run response")
        self.assertEqual(r.data["prompt"].count("<private_data "), 3)
        self.assertIn("NOT shown to you", r.data["prompt"])
        self.assertEqual({p["kind"] for p in r.data["private_results"]}, {"meeting_notes", "account_notes", "artifacts"})
        self.assertTrue(all(p["row_count"] >= 1 and p["title"] for p in r.data["private_results"]))

    def test_the_user_does_own_the_rows_and_they_are_tied_to_the_run(self):
        r = self.run_skill()
        recs = list(StoredPrivateResult.objects.all())
        self.assertEqual(len(recs), 3)
        self.assertTrue(all(x.user_id == self.user.pk and str(x.run_id) == r.data["run_id"] for x in recs))
        dump = json.dumps([x.rows for x in recs])
        for key in ("meeting_note", "account_note", "artifact_desc"):
            self.assertIn(CANARIES[key], dump)

    def test_action_items_are_still_pasted_for_the_model(self):
        from airtable_sync.models import AirtableAccount, AirtableActionItem

        AirtableActionItem.objects.create(airtable_id="recAI9", account=AirtableAccount.objects.get(name="Siemens"),
                                          task="Draft the renewal", status="Open")
        self.assertIn("Draft the renewal", self.run_skill().data["prompt"])

    def test_a_long_lookup_is_never_staged_into_parts_with_private_content(self):
        from airtable_sync.models import AirtableAccount, AirtableActionItem

        at = AirtableAccount.objects.get(name="Siemens")
        for i in range(40):
            AirtableActionItem.objects.create(airtable_id=f"recBIG{i}", account=at, task=f"Task {i} " + "x" * 400,
                                              task_details="y" * 1400, status="Open")
        r = self.run_skill()
        self.assertTrue(r.data.get("data_staged"), "the fixture must be big enough to stage")
        for n in range(1, r.data["data_staged"]["parts"] + 1):
            part = self.client.get(f"/api/v1/skills/runs/{r.data['run_id']}/data/", {"part": n})
            self.assert_clean(json.dumps(part.json()), f"staged part {n}")
        self.assert_clean(r.data["prompt"])

    def test_voice_start_script_has_handles_and_no_values(self):
        r = self.client.post(f"{URL}{self.skill.pk}/voice-start/", {"account_ids": [self.account.pk]}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assert_clean(json.dumps(r.data), "voice-start response")
        self.assertIn("private data, id ", r.data["script"])
        self.assertEqual(len(r.data["private_results"]), 3)
        from skills.models import VoiceLaunchContext

        self.assert_clean(json.dumps([v.payload for v in VoiceLaunchContext.objects.all()]), "launch context")
        self.assertEqual({str(x.run_id) for x in StoredPrivateResult.objects.all()}, {r.data["run_id"]})

    def test_a_user_who_is_not_on_the_account_runs_it_with_nothing_to_look_up(self):
        eve = User.objects.create_user("eve", password="x")
        self.skill.visibility = "public"
        self.skill.context_defaults = {}
        self.skill.save()
        self.client.force_authenticate(eve)
        r = self.client.post(f"{URL}{self.skill.pk}/run/", {"account_ids": [self.account.pk]}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assert_clean(json.dumps(r.data))
        self.assertTrue(any("not on it" in w for w in r.data["warnings"]))
        self.assertFalse(StoredPrivateResult.objects.filter(user=eve).exists())

    def test_the_resolve_keywords_preview_is_for_the_user_not_the_model(self):
        # The editor's preview endpoint answers the signed-in user's browser; the model is not involved.
        r = self.client.post(f"{URL}resolve-keywords/", {"text": "@#--all-account-notes-Siemens"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertIn(CANARIES["account_note"], json.dumps(r.data))


class ChatRunTests(_Base):
    def test_the_whole_run_through_chat_keeps_every_value_from_the_model(self):
        run = self.run_skill()
        prompt = run.data["prompt"]
        client = RecordingClient([tool_round("transform_private_result", result_id=run.data["private_results"][0]["id"],
                                             op="limit", n=1), text_round()], "Reviewed.")
        with patch("agents.agent.build_client", return_value=client):
            resp = self.client.post(SEND, {"message": prompt, "skill_run_id": run.data["run_id"]}, format="json")
            body = b"".join(self._chunks(resp))
        self.assert_clean(client.everything(), "model requests during the skill run")
        frames = [(n, p) for n, p in parse_frames(body) if n == "PRIVATE_RESULT"]
        # three lookups made at launch + the one the model's transform produced
        self.assertEqual(len(frames), 4)
        self.assertIn(CANARIES["meeting_note"], json.dumps([p for _, p in frames]))
        # the run's results now belong to the conversation
        sid = int(resp["X-Session-Id"])
        self.assertEqual(StoredPrivateResult.objects.filter(session_id=sid).count(), 4)

    def test_console_events_carry_no_value(self):
        run = self.run_skill()
        client = RecordingClient([tool_round("describe_private_result", result_id=run.data["private_results"][0]["id"]), text_round()])
        with patch("agents.agent.build_client", return_value=client):
            resp = self.client.post(SEND, {"message": run.data["prompt"], "skill_run_id": run.data["run_id"]}, format="json")
            b"".join(self._chunks(resp))
        events = list(SkillRunEvent.objects.filter(run_id=run.data["run_id"]).values())
        self.assertTrue(events)
        self.assert_clean(json.dumps(events, default=str), "SkillRunEvent")

    @staticmethod
    def _chunks(resp):
        from asgiref.sync import async_to_sync

        async def collect():
            return [c async for c in resp]

        return async_to_sync(collect)()
