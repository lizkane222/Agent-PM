"""publish_activity_event + ActivityFeedConsumer: the live feed is per-user and never service-wide."""

import asyncio
from unittest import mock

from channels.layers import get_channel_layer
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import User
from django.test import TransactionTestCase, override_settings
from rest_framework_simplejwt.tokens import AccessToken
from asgiref.sync import sync_to_async

from core.asgi import application
from realtime.models import AgentActivityEvent
from realtime.sync import publish_activity_event

LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


def _communicator(token=None):
    qs = f"?token={token}" if token else ""
    comm = WebsocketCommunicator(application, f"/ws/activity-feed/{qs}", headers=[(b"origin", b"http://localhost")])
    return comm


@override_settings(CHANNEL_LAYERS=LAYERS, ALLOWED_HOSTS=["*"])
class ActivityFeedTests(TransactionTestCase):
    def setUp(self):
        self.alice = User.objects.create_user("alice", email="a@example.com", password="x")
        self.bob = User.objects.create_user("bob", email="b@example.com", password="x")
        self.alice_tok = str(AccessToken.for_user(self.alice))
        self.bob_tok = str(AccessToken.for_user(self.bob))

    async def _connect(self, token):
        comm = _communicator(token)
        ok, code = await comm.connect()
        return comm, ok, code

    async def _publish(self, user, title="hello"):
        await sync_to_async(publish_activity_event)(user, "reminder", title, detail="d", metadata={"k": 1})

    async def test_own_events_delivered_and_others_not(self):
        a, ok_a, _ = await self._connect(self.alice_tok)
        b, ok_b, _ = await self._connect(self.bob_tok)
        self.assertTrue(ok_a and ok_b)
        # publish_activity_event uses async_to_sync, so run it in a worker thread.
        await self._publish(self.alice, "for alice")
        msg = await a.receive_json_from(timeout=2)
        self.assertEqual(msg["type"], "activity")
        self.assertEqual(msg["event"]["title"], "for alice")
        self.assertTrue(await b.receive_nothing(timeout=0.3))
        await a.disconnect()
        await b.disconnect()

    async def test_anonymous_and_bad_token_refused(self):
        for tok in (None, "garbage"):
            comm, ok, code = await self._connect(tok)
            self.assertFalse(ok)
            self.assertEqual(code, 4401)

    async def test_inactive_user_refused(self):
        await sync_to_async(User.objects.filter(pk=self.alice.pk).update)(is_active=False)
        comm, ok, code = await self._connect(self.alice_tok)
        self.assertFalse(ok)
        self.assertEqual(code, 4401)

    async def test_client_cannot_pick_another_feed(self):
        a, ok, _ = await self._connect(self.alice_tok)
        await a.send_json_to({"user": self.bob.pk, "group": f"feed-{self.bob.pk}", "type": "join"})
        await self._publish(self.bob, "for bob")
        self.assertTrue(await a.receive_nothing(timeout=0.3))
        await a.disconnect()

    async def test_payload_is_bounded(self):
        a, _, _ = await self._connect(self.alice_tok)
        await sync_to_async(publish_activity_event)(
            self.alice, "x", "t" * 5000, detail="d" * 9000, metadata={"big": "m" * 9000}
        )
        msg = await a.receive_json_from(timeout=2)
        self.assertLessEqual(len(msg["event"]["title"]), 300)
        self.assertLessEqual(len(msg["event"]["detail"]), 2000)
        self.assertEqual(msg["event"]["metadata"], {})
        await a.disconnect()


class PublisherNeverRaisesTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user("liz", email="liz@example.com", password="x")

    def test_layer_failure_does_not_raise_and_event_is_saved(self):
        with mock.patch("realtime.sync.get_channel_layer", side_effect=RuntimeError("redis down")):
            publish_activity_event(self.user, "reminder", "Prep")
        self.assertEqual(AgentActivityEvent.objects.count(), 1)

    def test_no_layer_configured(self):
        with mock.patch("realtime.sync.get_channel_layer", return_value=None):
            publish_activity_event(self.user, "reminder", "Prep")
        self.assertEqual(AgentActivityEvent.objects.count(), 1)


class VoiceTokenHasNoSyncGrantTests(TransactionTestCase):
    @override_settings(TWILIO_ACCOUNT_SID="AC" + "0" * 32, TWILIO_API_KEY="SK" + "0" * 32,
                       TWILIO_API_SECRET="s3cret", TWILIO_TWIML_APP_SID="AP" + "0" * 32)
    def test_token_has_voice_grant_only(self):
        import jwt
        from rest_framework.test import APIClient
        u = User.objects.create_user("v", password="x")
        c = APIClient()
        c.force_authenticate(u)
        r = c.get("/api/v1/realtime/sync-token/")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("sync_service_sid", r.json())
        grants = jwt.decode(r.json()["token"], options={"verify_signature": False})["grants"]
        self.assertIn("voice", grants)
        self.assertNotIn("data_sync", grants)
