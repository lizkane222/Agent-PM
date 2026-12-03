"""
Tests for gong-notes CRUD and Airtable write-through on AirtableMeeting.

Airtable API calls are always mocked — tests verify:
  1. Django DB is updated correctly.
  2. The Airtable client is called with the right arguments.
  3. Edge cases (stub meetings, missing events, promotion to real ID).
"""

from unittest.mock import MagicMock, patch, call
import datetime as dt
import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase
from django.test import TestCase

from .models import AirtableAccount, AirtableActionItem, AirtableMeeting, CalendarEventAccountLink

User = get_user_model()


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_user(username="testuser"):
    return User.objects.create_user(username=username, password="pass")


def make_airtable_account(airtable_id="recACCT001"):
    return AirtableAccount.objects.create(
        airtable_id=airtable_id,
        name="Acme Corp",
    )


def make_meeting(airtable_id="recMTG001", account=None, name="Q2 Review", gong_notes=""):
    return AirtableMeeting.objects.create(
        airtable_id=airtable_id,
        account=account,
        name=name,
        date=timezone.now(),
        gong_notes=gong_notes,
    )


def make_calendar_event(owner, title="Sync", agentpm_airtable_id=""):
    from scheduler.models import CalendarEvent
    return CalendarEvent.objects.create(
        owner=owner,
        title=title,
        start_datetime=timezone.now(),
        end_datetime=timezone.now(),
        agentpm_airtable_id=agentpm_airtable_id,
    )


# ── write_back unit tests ─────────────────────────────────────────────────────

class PushMeetingGongNotesUnitTests(TestCase):
    """Tests for write_back.push_meeting_gong_notes — no HTTP, pure function."""

    def setUp(self):
        self.account = make_airtable_account()

    @patch("airtable_sync.write_back.get_table")
    def test_real_meeting_updates_airtable(self, mock_get_table):
        """A meeting with a real airtable_id calls table.update with Gong Notes."""
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTG001", account=self.account, gong_notes="Notes here")

        from .write_back import push_meeting_gong_notes
        result = push_meeting_gong_notes(meeting)

        self.assertTrue(result)
        mock_table.update.assert_called_once_with("recMTG001", {"Gong Notes": "Notes here"})
        mock_table.create.assert_not_called()

    @patch("airtable_sync.write_back.get_table")
    def test_stub_meeting_creates_airtable_record_and_promotes(self, mock_get_table):
        """A local- stub meeting creates a new Airtable record and replaces the stub ID."""
        fake_record_id = "recNEW999"
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": fake_record_id}
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="local-42-abcd1234", account=self.account, gong_notes="Pasted notes")

        from .write_back import push_meeting_gong_notes
        result = push_meeting_gong_notes(meeting)

        self.assertTrue(result)
        # create was called, not update
        mock_table.create.assert_called_once()
        created_fields = mock_table.create.call_args[0][0]
        self.assertEqual(created_fields["Gong Notes"], "Pasted notes")
        self.assertEqual(created_fields["Name"], "Q2 Review")
        mock_table.update.assert_not_called()

        # Django record is promoted to the real ID
        meeting.refresh_from_db()
        self.assertEqual(meeting.airtable_id, fake_record_id)

    @patch("airtable_sync.write_back.get_table")
    def test_stub_promotion_updates_calendar_event_link(self, mock_get_table):
        """After stub promotion, any CalendarEvent pointing to the old stub ID is updated."""
        user = make_user("caluser")
        old_stub = f"local-{uuid.uuid4().hex[:8]}"
        event = make_calendar_event(user, agentpm_airtable_id=old_stub)

        fake_record_id = "recPROMOTED"
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": fake_record_id}
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id=old_stub, gong_notes="Notes")

        from .write_back import push_meeting_gong_notes
        push_meeting_gong_notes(meeting)

        event.refresh_from_db()
        self.assertEqual(event.agentpm_airtable_id, fake_record_id)

    @patch("airtable_sync.write_back.get_table")
    def test_airtable_failure_returns_false(self, mock_get_table):
        """When Airtable raises, push_meeting_gong_notes returns False without re-raising."""
        mock_table = MagicMock()
        mock_table.update.side_effect = Exception("Airtable 422")
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTG001", gong_notes="Notes")

        from .write_back import push_meeting_gong_notes
        result = push_meeting_gong_notes(meeting)

        self.assertFalse(result)
        # Django record is unchanged (gong_notes still saved before push)
        meeting.refresh_from_db()
        self.assertEqual(meeting.gong_notes, "Notes")

    def test_missing_airtable_id_returns_false(self):
        """Meeting with no airtable_id returns False immediately."""
        meeting = AirtableMeeting(pk=None, airtable_id="", gong_notes="x")
        from .write_back import push_meeting_gong_notes
        result = push_meeting_gong_notes(meeting)
        self.assertFalse(result)


# ── API endpoint tests ────────────────────────────────────────────────────────

class GongNotesByPkAPITests(TestCase):
    """PATCH /airtable/meetings/<pk>/gong-notes/ — saves by Django PK."""

    def setUp(self):
        self.user = User.objects.create_user("pkuser", password="pass", is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.account = make_airtable_account()

    @patch("airtable_sync.write_back.get_table")
    def test_save_gong_notes_django_and_airtable(self, mock_get_table):
        """Notes are saved to Django and pushed to Airtable."""
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTG001", account=self.account)

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/gong-notes/",
            {"gong_notes": "Summary bullet 1\nSummary bullet 2"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)

        # Django saved
        meeting.refresh_from_db()
        self.assertEqual(meeting.gong_notes, "Summary bullet 1\nSummary bullet 2")

        # Airtable called
        mock_table.update.assert_called_once_with(
            "recMTG001", {"Gong Notes": "Summary bullet 1\nSummary bullet 2"}
        )

    @patch("airtable_sync.write_back.get_table")
    def test_overwrite_existing_notes(self, mock_get_table):
        """Pasting new notes overwrites the old ones in both stores."""
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTG001", gong_notes="Old notes")

        self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/gong-notes/",
            {"gong_notes": "New notes"},
            format="json",
        )

        meeting.refresh_from_db()
        self.assertEqual(meeting.gong_notes, "New notes")
        mock_table.update.assert_called_with("recMTG001", {"Gong Notes": "New notes"})

    @patch("airtable_sync.write_back.get_table")
    def test_clear_notes(self, mock_get_table):
        """Sending empty string clears the notes field."""
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTG001", gong_notes="Some notes")

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/gong-notes/",
            {"gong_notes": ""},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        meeting.refresh_from_db()
        self.assertEqual(meeting.gong_notes, "")

    def test_404_for_unknown_meeting(self):
        """Returns 404 when the meeting PK does not exist."""
        resp = self.client.patch(
            "/api/v1/airtable/meetings/999999/gong-notes/",
            {"gong_notes": "Notes"},
            format="json",
        )
        self.assertEqual(resp.status_code, 404)

    def test_401_unauthenticated(self):
        """Unauthenticated requests are rejected."""
        meeting = make_meeting(airtable_id="recMTG001")
        unauth = APIClient()
        resp = unauth.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/gong-notes/",
            {"gong_notes": "Notes"},
            format="json",
        )
        self.assertEqual(resp.status_code, 401)


class EnsureMeetingForEventTests(TestCase):
    """POST /airtable/meetings/by-event/<event_id>/ensure/ — the meeting row behind an event."""

    def setUp(self):
        self.user = make_user("ensureuser")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        make_airtable_account()

    def url(self, event):
        return f"/api/v1/airtable/meetings/by-event/{event.pk}/ensure/"

    def test_unauthenticated_is_401(self):
        event = make_calendar_event(self.user, agentpm_airtable_id="")
        self.assertEqual(APIClient().post(self.url(event)).status_code, 401)

    def test_returns_the_linked_meeting_without_creating_another(self):
        meeting = make_meeting(airtable_id="recENSURE1")
        event = make_calendar_event(self.user, agentpm_airtable_id="recENSURE1")
        before = AirtableMeeting.objects.count()
        resp = self.client.post(self.url(event))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["id"], meeting.pk)
        self.assertEqual(AirtableMeeting.objects.count(), before)

    def test_creates_a_stub_when_the_event_has_none_and_is_idempotent(self):
        event = make_calendar_event(self.user, title="Calendar only", agentpm_airtable_id="")
        first = self.client.post(self.url(event))
        self.assertEqual(first.status_code, 200)
        self.assertTrue(AirtableMeeting.objects.filter(pk=first.data["id"], name="Calendar only").exists())
        event.refresh_from_db()
        self.assertTrue(event.agentpm_airtable_id.startswith("local-"))
        second = self.client.post(self.url(event))
        self.assertEqual(second.data["id"], first.data["id"])
        self.assertEqual(AirtableMeeting.objects.filter(name="Calendar only").count(), 1)

    def test_another_users_event_is_404_and_creates_nothing(self):
        other = make_user("someoneelse")
        event = make_calendar_event(other, title="Private", agentpm_airtable_id="")
        resp = self.client.post(self.url(event))
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(AirtableMeeting.objects.filter(name="Private").exists())

    def test_unknown_event_is_404(self):
        self.assertEqual(self.client.post("/api/v1/airtable/meetings/by-event/999999/ensure/").status_code, 404)


class GongNotesByEventAPITests(TestCase):
    """PATCH /airtable/meetings/by-event/<event_id>/gong-notes/ — saves via CalendarEvent."""

    def setUp(self):
        self.user = make_user("evtuser")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.account = make_airtable_account()

    @patch("airtable_sync.write_back.get_table")
    def test_saves_to_linked_meeting(self, mock_get_table):
        """When the event already has a linked AirtableMeeting, saves to it."""
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTGEVT")
        event = make_calendar_event(self.user, agentpm_airtable_id="recMTGEVT")

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "Via event"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        meeting.refresh_from_db()
        self.assertEqual(meeting.gong_notes, "Via event")
        mock_table.update.assert_called_once_with("recMTGEVT", {"Gong Notes": "Via event"})

    @patch("airtable_sync.write_back.get_table")
    def test_creates_stub_when_no_meeting_linked(self, mock_get_table):
        """When the event has no linked meeting, a stub is created and notes are saved."""
        fake_airtable_id = "recCREATED"
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": fake_airtable_id}
        mock_get_table.return_value = mock_table

        event = make_calendar_event(self.user, title="New Event", agentpm_airtable_id="")

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "Fresh notes"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)

        # A meeting was created in Django
        meeting = AirtableMeeting.objects.get(name="New Event")
        self.assertEqual(meeting.gong_notes, "Fresh notes")

        # The stub was promoted to the real Airtable ID
        meeting.refresh_from_db()
        self.assertEqual(meeting.airtable_id, fake_airtable_id)

        # Event was linked back
        event.refresh_from_db()
        self.assertEqual(event.agentpm_airtable_id, fake_airtable_id)

    @patch("airtable_sync.write_back.get_table")
    def test_second_paste_reuses_existing_meeting(self, mock_get_table):
        """Second paste to the same event reuses the meeting created by the first paste."""
        fake_id = "recREUSED"
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": fake_id}
        mock_get_table.return_value = mock_table

        event = make_calendar_event(self.user, agentpm_airtable_id="")

        # First paste — creates stub then promotes
        self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "First paste"},
            format="json",
        )
        mock_table.reset_mock()

        # Second paste — event now has the real ID linked
        event.refresh_from_db()
        self.assertEqual(event.agentpm_airtable_id, fake_id)

        self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "Second paste"},
            format="json",
        )

        # create should NOT have been called again — only update
        mock_table.create.assert_not_called()
        mock_table.update.assert_called_once_with(fake_id, {"Gong Notes": "Second paste"})

    def test_404_for_unknown_event(self):
        resp = self.client.patch(
            "/api/v1/airtable/meetings/by-event/999999/gong-notes/",
            {"gong_notes": "Notes"},
            format="json",
        )
        self.assertEqual(resp.status_code, 404)


# ── Stub meeting account resolution ───────────────────────────────────────────

class MeetingStubAccountResolutionTests(TestCase):
    """A stub meeting must pick up the account CalendarEventAccountLink already resolved
    for the event — the same account the calendar page's own meeting panel shows —
    not the never-populated CalendarEvent.account Django FK."""

    def setUp(self):
        self.user = make_user("acctresuser")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.account = make_airtable_account(airtable_id="recACCTLINK")

    @patch("airtable_sync.write_back.get_table")
    def test_new_stub_picks_up_the_matched_account(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": "recNEWLINKED"}
        mock_get_table.return_value = mock_table

        event = make_calendar_event(self.user, title="Acme Sync", agentpm_airtable_id="")
        CalendarEventAccountLink.objects.create(
            calendar_event_uid=str(event.pk),
            account=self.account,
            match_method="manual",
        )

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "Notes"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        meeting = AirtableMeeting.objects.get(name="Acme Sync")
        self.assertEqual(meeting.account_id, self.account.pk)

    @patch("airtable_sync.write_back.get_table")
    def test_existing_accountless_stub_is_backfilled_on_next_save(self, mock_get_table):
        """A stub created before a link existed (or before it resolved) must not stay
        accountless forever — the next touch should backfill it."""
        mock_get_table.return_value = MagicMock()

        event = make_calendar_event(self.user, agentpm_airtable_id="recEXISTINGSTUB")
        make_meeting(airtable_id="recEXISTINGSTUB", account=None, gong_notes="")
        CalendarEventAccountLink.objects.create(
            calendar_event_uid=str(event.pk),
            account=self.account,
            match_method="domain",
        )

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "Backfilled"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        meeting = AirtableMeeting.objects.get(airtable_id="recEXISTINGSTUB")
        self.assertEqual(meeting.account_id, self.account.pk)
        self.assertEqual(meeting.gong_notes, "Backfilled")

    @patch("airtable_sync.write_back.get_table")
    def test_prefers_the_account_link_over_the_django_fk(self, mock_get_table):
        """CalendarEventAccountLink — what the UI actually shows — must win over
        CalendarEvent.account even when the latter happens to be set."""
        from accounts.models import Account as DjangoAccount

        mock_table = MagicMock()
        mock_table.create.return_value = {"id": "recPRIORITY"}
        mock_get_table.return_value = mock_table

        other_at_account = make_airtable_account(airtable_id="recOTHERACCT")
        django_acct = DjangoAccount.objects.create(
            company_name="Other Co", airtable_id="recOTHERACCT"
        )
        event = make_calendar_event(self.user, agentpm_airtable_id="")
        event.account = django_acct
        event.save(update_fields=["account"])
        CalendarEventAccountLink.objects.create(
            calendar_event_uid=str(event.pk),
            account=self.account,
            match_method="title",
        )

        self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "Notes"},
            format="json",
        )

        meeting = AirtableMeeting.objects.get(airtable_id="recPRIORITY")
        self.assertEqual(meeting.account_id, self.account.pk)
        self.assertNotEqual(meeting.account_id, other_at_account.pk)

    @patch("airtable_sync.write_back.get_table")
    def test_falls_back_to_the_django_fk_when_no_link_exists(self, mock_get_table):
        """No CalendarEventAccountLink row: falls back to CalendarEvent.account when a
        caller does set it (e.g. some future direct assignment), still resolved to the
        matching AirtableAccount by airtable_id."""
        from accounts.models import Account as DjangoAccount

        mock_table = MagicMock()
        mock_table.create.return_value = {"id": "recFALLBACK"}
        mock_get_table.return_value = mock_table

        django_acct = DjangoAccount.objects.create(
            company_name="Fallback Co", airtable_id="recACCTLINK"
        )
        event = make_calendar_event(self.user, agentpm_airtable_id="")
        event.account = django_acct
        event.save(update_fields=["account"])

        self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "Notes"},
            format="json",
        )

        meeting = AirtableMeeting.objects.get(airtable_id="recFALLBACK")
        self.assertEqual(meeting.account_id, self.account.pk)

    @patch("airtable_sync.write_back.get_table")
    def test_no_link_and_no_django_account_leaves_meeting_accountless(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": "recNOACCT"}
        mock_get_table.return_value = mock_table

        event = make_calendar_event(self.user, agentpm_airtable_id="")

        self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/gong-notes/",
            {"gong_notes": "Notes"},
            format="json",
        )

        meeting = AirtableMeeting.objects.get(airtable_id="recNOACCT")
        self.assertIsNone(meeting.account_id)


# ── Response shape tests ──────────────────────────────────────────────────────

class GongNotesResponseShapeTests(TestCase):
    """Verify the response body contains the expected fields."""

    def setUp(self):
        self.user = User.objects.create_user("shapeuser", password="pass", is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    @patch("airtable_sync.write_back.get_table")
    def test_response_contains_meeting_fields(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        meeting = make_meeting(airtable_id="recMTG001", name="Shape Test")

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/gong-notes/",
            {"gong_notes": "Test content"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("id", data)
        self.assertIn("airtable_id", data)
        self.assertIn("gong_notes", data)
        self.assertEqual(data["gong_notes"], "Test content")
        self.assertEqual(data["name"], "Shape Test")


# ── Action item visibility (Admin privacy rule) ───────────────────────────────

class AirtableActionItemVisibilityTests(APITestCase):
    """AirtableActionItemViewSet.get_queryset — the Admin-account privacy filter.

    Items under an account named "Admin" are private to their assignee. Items with a
    BLANK assignee have no owner, so they are shared and visible to everyone. Before
    the fix, blank-assignee Admin items failed every branch of the filter and were
    unreachable for every user.
    """

    LIST_URL = "/api/v1/airtable/action-items/"

    def setUp(self):
        # These tests issue many list calls; clear DRF's throttle counters so they
        # neither trip the 200/min user rate nor leak counts into later tests.
        cache.clear()
        self.admin_account = AirtableAccount.objects.create(airtable_id="recADMIN", name="ADMIN")
        self.acme_account = AirtableAccount.objects.create(airtable_id="recACME", name="Acme Corp")

        self.alice = self._make_user_with_collab("alice", "usrAlice")
        self.bob = self._make_user_with_collab("bob", "usrBob")
        self.nocollab = self._make_user_with_collab("nocollab", "")
        self.staffer = self._make_user_with_collab("staffer", "usrStaff", is_staff=True)

        self.admin_blank = self._make_item("recAdminBlank", self.admin_account, "")
        self.admin_alice = self._make_item("recAdminAlice", self.admin_account, "usrAlice")
        self.admin_bob = self._make_item("recAdminBob", self.admin_account, "usrBob")
        self.acme_item = self._make_item("recAcme", self.acme_account, "")
        self.no_account_item = self._make_item("recNoAcct", None, "")

    def _make_user_with_collab(self, username, collab_id, is_staff=False):
        from team.models import UserProfile
        user = User.objects.create_user(username=username, password="pass", is_staff=is_staff)
        UserProfile.objects.create(user=user, airtable_collaborator_id=collab_id)
        return user

    def _make_item(self, airtable_id, account, assignee_airtable_id):
        return AirtableActionItem.objects.create(
            airtable_id=airtable_id,
            account=account,
            task=f"Task {airtable_id}",
            assignee_airtable_id=assignee_airtable_id,
        )

    def _visible_ids(self, user):
        self.client.force_authenticate(user=user)
        resp = self.client.get(self.LIST_URL)
        self.assertEqual(resp.status_code, 200)
        return {row["airtable_id"] for row in resp.json()}

    def test_401_unauthenticated(self):
        self.client.force_authenticate(user=None)
        resp = self.client.get(self.LIST_URL)
        self.assertEqual(resp.status_code, 401)

    def test_response_is_a_bare_list(self):
        """pagination_class = None — callers index .data directly, not .data.results."""
        self.client.force_authenticate(user=self.alice)
        resp = self.client.get(self.LIST_URL)
        self.assertIsInstance(resp.json(), list)

    def test_unassigned_admin_item_is_visible_to_its_assignee_peer(self):
        """The regression test: a blank-assignee Admin item must not vanish."""
        self.assertIn("recAdminBlank", self._visible_ids(self.alice))

    def test_user_sees_own_admin_item_but_not_another_users(self):
        visible = self._visible_ids(self.alice)
        self.assertIn("recAdminAlice", visible)
        self.assertNotIn("recAdminBob", visible)

    def test_other_user_sees_blank_admin_item_but_not_alices(self):
        visible = self._visible_ids(self.bob)
        self.assertIn("recAdminBlank", visible)
        self.assertIn("recAdminBob", visible)
        self.assertNotIn("recAdminAlice", visible)

    def test_user_without_collaborator_id_sees_blank_admin_item_only(self):
        visible = self._visible_ids(self.nocollab)
        self.assertIn("recAdminBlank", visible)
        self.assertNotIn("recAdminAlice", visible)
        self.assertNotIn("recAdminBob", visible)

    def test_non_admin_and_no_account_items_are_always_visible(self):
        for user in (self.alice, self.bob, self.nocollab):
            visible = self._visible_ids(user)
            self.assertIn("recAcme", visible)
            self.assertIn("recNoAcct", visible)

    def test_staff_does_not_bypass_admin_privacy(self):
        """Deliberate: staff must not see another user's private Admin items."""
        visible = self._visible_ids(self.staffer)
        self.assertIn("recAdminBlank", visible)
        self.assertNotIn("recAdminAlice", visible)
        self.assertNotIn("recAdminBob", visible)

    def test_status_filter_composes_with_admin_exclusion(self):
        AirtableActionItem.objects.filter(airtable_id="recAdminBlank").update(status="Done")
        self.client.force_authenticate(user=self.alice)
        resp = self.client.get(self.LIST_URL, {"status": "Done"})
        self.assertEqual(resp.status_code, 200)
        ids = {row["airtable_id"] for row in resp.json()}
        self.assertEqual(ids, {"recAdminBlank"})

    def test_account_name_filter_composes_with_admin_exclusion(self):
        self.client.force_authenticate(user=self.alice)
        resp = self.client.get(self.LIST_URL, {"account_name": "ADMIN"})
        self.assertEqual(resp.status_code, 200)
        ids = {row["airtable_id"] for row in resp.json()}
        self.assertEqual(ids, {"recAdminBlank", "recAdminAlice"})


class ActionItemStepViewSetTests(APITestCase):
    """/api/v1/airtable/steps/ — the checklist API.

    The model, serializer, viewset and route were all missing: only migration 0011 was ever
    committed, so the table existed while every step request 404'd. The frontend's hook
    tests passed regardless because MSW mocked the endpoint.
    """

    LIST_URL = "/api/v1/airtable/steps/"

    def setUp(self):
        cache.clear()
        from team.models import UserProfile
        self.user = User.objects.create_user("stepuser", password="pass", is_staff=True)
        UserProfile.objects.create(user=self.user, airtable_collaborator_id="usrMINE", staff_view_override=False)
        self.client.force_authenticate(user=self.user)
        self.account = AirtableAccount.objects.create(airtable_id="recACCT", name="Acme Corp")
        self.item = self._item("", "recItem")
        self.other_item = self._item("", "recOther")

    def _item(self, assignee, airtable_id, account=None):
        return AirtableActionItem.objects.create(
            airtable_id=airtable_id,
            account=self.account if account is None else account,
            task="Task",
            assignee_airtable_id=assignee,
        )

    def _step(self, item, title, order=0, status="Open"):
        from airtable_sync.models import ActionItemStep
        return ActionItemStep.objects.create(action_item=item, title=title, order=order, status=status)

    def test_401_unauthenticated(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(self.LIST_URL).status_code, 401)

    def test_list_is_scoped_to_the_requested_action_item(self):
        self._step(self.item, "Mine")
        self._step(self.other_item, "Theirs")

        resp = self.client.get(self.LIST_URL, {"action_item": self.item.pk})

        self.assertEqual(resp.status_code, 200)
        self.assertEqual([s["title"] for s in resp.json()], ["Mine"])

    def test_list_is_ordered_by_order_then_creation(self):
        self._step(self.item, "third", order=2)
        self._step(self.item, "first", order=0)
        self._step(self.item, "second", order=1)

        resp = self.client.get(self.LIST_URL, {"action_item": self.item.pk})

        self.assertEqual([s["title"] for s in resp.json()], ["first", "second", "third"])

    def test_response_is_a_bare_list(self):
        """pagination_class = None — stepsApi.list reads r.data directly."""
        self._step(self.item, "One")
        self.assertIsInstance(self.client.get(self.LIST_URL, {"action_item": self.item.pk}).json(), list)

    def test_create_step(self):
        resp = self.client.post(
            self.LIST_URL,
            {"action_item": self.item.pk, "title": "Draft the doc", "order": 0},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["title"], "Draft the doc")
        self.assertEqual(resp.data["status"], "Open")
        self.assertEqual(self.item.steps.count(), 1)

    def test_check_a_step_off(self):
        step = self._step(self.item, "Draft the doc")
        resp = self.client.patch(f"{self.LIST_URL}{step.pk}/", {"status": "Done"}, format="json")
        self.assertEqual(resp.status_code, 200)
        step.refresh_from_db()
        self.assertEqual(step.status, "Done")

    def test_uncheck_a_step(self):
        step = self._step(self.item, "Draft the doc", status="Done")
        self.client.patch(f"{self.LIST_URL}{step.pk}/", {"status": "Open"}, format="json")
        step.refresh_from_db()
        self.assertEqual(step.status, "Open")

    def test_rename_a_step(self):
        step = self._step(self.item, "Old title")
        self.client.patch(f"{self.LIST_URL}{step.pk}/", {"title": "New title"}, format="json")
        step.refresh_from_db()
        self.assertEqual(step.title, "New title")

    def test_invalid_status_is_rejected(self):
        step = self._step(self.item, "Draft")
        resp = self.client.patch(f"{self.LIST_URL}{step.pk}/", {"status": "Bogus"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_delete_a_step(self):
        step = self._step(self.item, "Draft")
        resp = self.client.delete(f"{self.LIST_URL}{step.pk}/")
        self.assertIn(resp.status_code, (200, 204))
        self.assertEqual(self.item.steps.count(), 0)

    def test_deleting_the_action_item_cascades_to_its_steps(self):
        from airtable_sync.models import ActionItemStep
        self._step(self.item, "Draft")
        self.item.delete()
        self.assertEqual(ActionItemStep.objects.count(), 0)

    # ── Permission parity with the parent action item ────────────────────────────

    def test_cannot_create_a_step_on_another_users_item(self):
        theirs = self._item("usrOTHER", "recTheirs")
        resp = self.client.post(
            self.LIST_URL, {"action_item": theirs.pk, "title": "Nope", "order": 0}, format="json"
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(theirs.steps.count(), 0)

    def test_cannot_modify_a_step_on_another_users_item(self):
        theirs = self._item("usrOTHER", "recTheirs")
        step = self._step(theirs, "Theirs")
        resp = self.client.patch(f"{self.LIST_URL}{step.pk}/", {"status": "Done"}, format="json")
        self.assertEqual(resp.status_code, 403)

    def test_cannot_delete_a_step_on_another_users_item(self):
        theirs = self._item("usrOTHER", "recTheirs")
        step = self._step(theirs, "Theirs")
        self.assertEqual(self.client.delete(f"{self.LIST_URL}{step.pk}/").status_code, 403)

    def test_can_create_a_step_on_an_item_assigned_to_me(self):
        mine = self._item("usrMINE", "recMine")
        resp = self.client.post(
            self.LIST_URL, {"action_item": mine.pk, "title": "Yes", "order": 0}, format="json"
        )
        self.assertEqual(resp.status_code, 201)

    def test_cannot_reparent_a_step_onto_another_users_item(self):
        theirs = self._item("usrOTHER", "recTheirs")
        step = self._step(self.item, "Mine")
        resp = self.client.patch(f"{self.LIST_URL}{step.pk}/", {"action_item": theirs.pk}, format="json")
        self.assertEqual(resp.status_code, 403)
        step.refresh_from_db()
        self.assertEqual(step.action_item_id, self.item.pk)

    def test_steps_on_another_users_private_admin_item_are_not_listed(self):
        """Step visibility follows item visibility, so the Admin privacy rule applies."""
        admin_acct = AirtableAccount.objects.create(airtable_id="recADMIN", name="ADMIN")
        private = self._item("usrOTHER", "recAdminTheirs", account=admin_acct)
        shared = self._item("", "recAdminShared", account=admin_acct)
        self._step(private, "Private step")
        self._step(shared, "Shared step")

        titles = {s["title"] for s in self.client.get(self.LIST_URL).json()}

        self.assertIn("Shared step", titles)
        self.assertNotIn("Private step", titles)


class ActionItemStepReorderTests(APITestCase):
    """POST /api/v1/airtable/steps/reorder/ — drag-to-reorder the checklist."""

    URL = "/api/v1/airtable/steps/reorder/"

    def setUp(self):
        cache.clear()
        from team.models import UserProfile
        self.user = User.objects.create_user("reorderer", password="pass", is_staff=True)
        UserProfile.objects.create(user=self.user, airtable_collaborator_id="usrMINE", staff_view_override=False)
        self.client.force_authenticate(user=self.user)
        self.account = AirtableAccount.objects.create(airtable_id="recACCT", name="Acme Corp")
        self.item = AirtableActionItem.objects.create(
            airtable_id="recItem", account=self.account, task="Task", assignee_airtable_id="",
        )
        self.a = self._step("a", 0)
        self.b = self._step("b", 1)
        self.c = self._step("c", 2)

    def _step(self, title, order, item=None):
        from airtable_sync.models import ActionItemStep
        return ActionItemStep.objects.create(
            action_item=item or self.item, title=title, order=order,
        )

    def _titles_in_order(self):
        resp = self.client.get("/api/v1/airtable/steps/", {"action_item": self.item.pk})
        return [s["title"] for s in resp.json()]

    def test_401_unauthenticated(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post(self.URL, {}, format="json").status_code, 401)

    def test_reorders_the_checklist(self):
        resp = self.client.post(
            self.URL,
            {"action_item": self.item.pk, "ids": [self.c.pk, self.a.pk, self.b.pk]},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual([s["title"] for s in resp.data], ["c", "a", "b"])
        self.assertEqual(self._titles_in_order(), ["c", "a", "b"])

    def test_assigns_contiguous_order_values_from_zero(self):
        self.client.post(
            self.URL, {"action_item": self.item.pk, "ids": [self.c.pk, self.b.pk, self.a.pk]}, format="json"
        )
        for step, expected in ((self.c, 0), (self.b, 1), (self.a, 2)):
            step.refresh_from_db()
            self.assertEqual(step.order, expected)

    def test_a_step_added_concurrently_is_appended_not_rejected(self):
        late = self._step("late arrival", 99)
        resp = self.client.post(
            self.URL,
            {"action_item": self.item.pk, "ids": [self.b.pk, self.a.pk, self.c.pk]},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._titles_in_order(), ["b", "a", "c", "late arrival"])
        late.refresh_from_db()
        self.assertEqual(late.order, 3)

    def test_rejects_a_step_from_another_action_item(self):
        other_item = AirtableActionItem.objects.create(
            airtable_id="recOther", account=self.account, task="Other", assignee_airtable_id="",
        )
        foreign = self._step("foreign", 0, item=other_item)

        resp = self.client.post(
            self.URL, {"action_item": self.item.pk, "ids": [self.a.pk, foreign.pk]}, format="json"
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("do not belong", resp.data["error"])
        # Nothing moved.
        self.assertEqual(self._titles_in_order(), ["a", "b", "c"])

    def test_rejects_duplicate_ids(self):
        resp = self.client.post(
            self.URL, {"action_item": self.item.pk, "ids": [self.a.pk, self.a.pk]}, format="json"
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("duplicates", resp.data["error"])

    def test_rejects_a_non_list_ids_payload(self):
        resp = self.client.post(self.URL, {"action_item": self.item.pk, "ids": "nope"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_404_for_an_unknown_action_item(self):
        resp = self.client.post(self.URL, {"action_item": 999999, "ids": []}, format="json")
        self.assertEqual(resp.status_code, 404)

    def test_cannot_reorder_another_users_checklist(self):
        theirs = AirtableActionItem.objects.create(
            airtable_id="recTheirs", account=self.account, task="Theirs", assignee_airtable_id="usrOTHER",
        )
        s1 = self._step("t1", 0, item=theirs)
        s2 = self._step("t2", 1, item=theirs)

        resp = self.client.post(
            self.URL, {"action_item": theirs.pk, "ids": [s2.pk, s1.pk]}, format="json"
        )

        self.assertEqual(resp.status_code, 403)
        s1.refresh_from_db()
        self.assertEqual(s1.order, 0)


class ActionItemAttachmentUploadTests(APITestCase):
    """POST /airtable/action-items/<pk>/attachments/ — who may attach a file.

    Regression: attaching to an UNASSIGNED item used to 403, even though the very same
    caller could rename/re-status that item through /fields/. Most items in the dev DB are
    unassigned, so the file picker silently did nothing for nearly all of them.
    """

    def setUp(self):
        cache.clear()
        from team.models import UserProfile
        # Mirrors the real dev user: is_staff, but staff_view_override off, so
        # _staff_sees_all() is False and the assignee rule actually applies.
        self.user = User.objects.create_user("attacher", password="pass", is_staff=True)
        UserProfile.objects.create(user=self.user, airtable_collaborator_id="usrMINE", staff_view_override=False)
        self.client.force_authenticate(user=self.user)
        self.account = AirtableAccount.objects.create(airtable_id="recACCT", name="Acme Corp")

    def _item(self, assignee, airtable_id):
        return AirtableActionItem.objects.create(
            airtable_id=airtable_id, account=self.account, task="Task", assignee_airtable_id=assignee,
        )

    def _upload(self, item, filename="notes.pdf", content=b"%PDF-1.4 x"):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return self.client.post(
            f"/api/v1/airtable/action-items/{item.pk}/attachments/",
            {
                "artifact_type": "file",
                "name": filename,
                "file": SimpleUploadedFile(filename, content, content_type="application/pdf"),
            },
            format="multipart",
        )

    def test_upload_to_unassigned_item_is_allowed(self):
        """The regression: nobody owns an unassigned item, so anyone who sees it may attach."""
        item = self._item("", "recUnassigned")
        resp = self._upload(item)
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(item.attachments.count(), 1)
        self.assertEqual(resp.data["artifact_type"], "file")
        self.assertEqual(resp.data["name"], "notes.pdf")
        self.assertTrue(resp.data["file_url"])

    def test_upload_to_own_item_is_allowed(self):
        item = self._item("usrMINE", "recMine")
        self.assertEqual(self._upload(item).status_code, 201)

    def test_upload_to_another_users_item_is_denied(self):
        """Unchanged boundary — an assigned item still belongs to its assignee."""
        item = self._item("usrOTHER", "recTheirs")
        resp = self._upload(item)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(item.attachments.count(), 0)

    def test_uploaded_attachment_appears_in_the_list_response(self):
        """What the modal re-reads on open — the file must come back, not just 201."""
        item = self._item("", "recRoundTrip")
        self._upload(item)
        resp = self.client.get(f"/api/v1/airtable/action-items/{item.pk}/attachments/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([a["name"] for a in resp.json()], ["notes.pdf"])

    def test_blocked_extension_is_rejected_with_a_message(self):
        item = self._item("", "recBlocked")
        resp = self._upload(item, filename="payload.svg", content=b"<svg/>")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("not permitted", resp.data["error"])

    def test_oversize_file_is_rejected_with_a_message(self):
        item = self._item("", "recBig")
        resp = self._upload(item, filename="huge.pdf", content=b"x" * (25 * 1024 * 1024 + 1))
        self.assertEqual(resp.status_code, 400)
        self.assertIn("too large", resp.data["error"].lower())

    def test_deleting_an_attachment_on_an_unassigned_item_is_allowed(self):
        item = self._item("", "recDel")
        attach_id = self._upload(item).data["id"]
        resp = self.client.delete(
            f"/api/v1/airtable/action-items/{item.pk}/attachments/{attach_id}/"
        )
        self.assertIn(resp.status_code, (200, 204))
        self.assertEqual(item.attachments.count(), 0)


class ActionItemWriteEndpointPermissionParityTests(APITestCase):
    """PATCH .../fields/, PATCH .../status/, POST /time-logs/ — ownership parity.

    Regression: these three function-based views each had their own inline ownership
    check (`assignee_airtable_id != user_collab_id`, denying whenever the item had no
    assignee) instead of the shared `_can_write_action_item` — the exact divergence
    `_can_write_action_item`'s docstring says was fixed for attachments/steps but never
    was here. Reassigning the account of an unassigned item (the common case) through
    the Edit Action Item modal — which PATCHes /fields/ — silently 403'd: the optimistic
    UI update showed the new account, then a background reload re-fetched the
    never-persisted old value and the card appeared to "revert".
    """

    def setUp(self):
        cache.clear()
        from team.models import UserProfile
        # Mirrors the real dev user: is_staff, but staff_view_override off, so
        # _staff_sees_all() is False and the assignee rule actually applies.
        self.user = User.objects.create_user("editor", password="pass", is_staff=True)
        UserProfile.objects.create(user=self.user, airtable_collaborator_id="usrMINE", staff_view_override=False)
        self.client.force_authenticate(user=self.user)
        self.account_a = AirtableAccount.objects.create(airtable_id="recACCTA", name="Acme Corp")
        self.account_b = AirtableAccount.objects.create(airtable_id="recACCTB", name="Globex")

    def _item(self, assignee, airtable_id, **extra):
        return AirtableActionItem.objects.create(
            airtable_id=airtable_id, account=self.account_a, task="Task",
            assignee_airtable_id=assignee, **extra,
        )

    @patch("airtable_sync.views.get_table")
    def test_reassigning_the_account_of_an_unassigned_item_is_allowed(self, mock_get_table):
        """The regression: nobody owns an unassigned item, so anyone who sees it may re-file it."""
        mock_get_table.return_value = MagicMock()
        item = self._item("", "recUnassigned")
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/",
            {"account": self.account_b.pk, "account_name": self.account_b.name},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        self.assertEqual(item.account_id, self.account_b.pk)
        self.assertEqual(resp.data["account_name"], "Globex")

    @patch("airtable_sync.views.get_table")
    def test_editing_own_item_fields_is_allowed(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = self._item("usrMINE", "recMine")
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/", {"task": "Renamed"}, format="json",
        )
        self.assertEqual(resp.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.task, "Renamed")

    @patch("airtable_sync.views.get_table")
    def test_pasting_a_slack_link_saves_locally_and_pushes_to_airtable(self, mock_get_table):
        """Regression: slack_thread_url was absent from FIELD_MAP, so /fields/ silently
        dropped it — a 200 response carrying the item's unchanged (old) value, which read
        as the pasted link "not saving"."""
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table
        item = self._item("usrMINE", "recSlack")
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/",
            {"slack_thread_url": "https://acme.slack.com/archives/C1/p123"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        self.assertEqual(item.slack_thread_url, "https://acme.slack.com/archives/C1/p123")
        self.assertEqual(resp.data["slack_thread_url"], "https://acme.slack.com/archives/C1/p123")
        mock_table.update.assert_called_once_with(
            "recSlack", {"Slack Thread URL": "https://acme.slack.com/archives/C1/p123"},
        )

    def test_editing_another_users_item_fields_is_denied(self):
        """Unchanged boundary — an assigned item still belongs to its assignee."""
        item = self._item("usrOTHER", "recTheirs")
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/", {"task": "Hijacked"}, format="json",
        )
        self.assertEqual(resp.status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.task, "Task")

    @patch("airtable_sync.views.get_table")
    def test_setting_status_on_an_unassigned_item_is_allowed(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = self._item("", "recUnassignedStatus")
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/status/", {"status": "Done"}, format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        self.assertEqual(item.status, "Done")

    def test_setting_status_on_another_users_item_is_denied(self):
        item = self._item("usrOTHER", "recTheirsStatus")
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/status/", {"status": "Done"}, format="json",
        )
        self.assertEqual(resp.status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.status, "Open")

    @patch("airtable_sync.views.get_table")
    def test_logging_time_on_an_unassigned_item_is_allowed(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = self._item("", "recUnassignedTime")
        resp = self.client.post(
            "/api/v1/airtable/time-logs/",
            {"airtable_id": item.airtable_id, "seconds": 60},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        self.assertEqual(item.time_spent, 60)

    def test_logging_time_on_another_users_item_is_denied(self):
        item = self._item("usrOTHER", "recTheirsTime")
        resp = self.client.post(
            "/api/v1/airtable/time-logs/",
            {"airtable_id": item.airtable_id, "seconds": 60},
            format="json",
        )
        self.assertEqual(resp.status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.time_spent, 0)


class AirtableMeetingAccountNameFilterTests(APITestCase):
    """AirtableMeetingViewSet ?account_name= — the fallback used by unlinked accounts.

    An accounts.Account with no airtable_id (notably a per-user Admin account) cannot scope
    by `?account=recXXX`, so AccountDetailPage falls back to the account's name.
    """

    LIST_URL = "/api/v1/airtable/meetings/"

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="mtguser", password="pass")
        self.client.force_authenticate(user=self.user)
        self.admin_account = AirtableAccount.objects.create(airtable_id="recADMIN", name="ADMIN")
        self.acme_account = AirtableAccount.objects.create(airtable_id="recACME", name="Acme Corp")
        make_meeting(airtable_id="recMtgAdmin", account=self.admin_account, name="Admin sync")
        make_meeting(airtable_id="recMtgAcme", account=self.acme_account, name="Acme sync")

    def _names(self, **params):
        resp = self.client.get(self.LIST_URL, params)
        self.assertEqual(resp.status_code, 200)
        return {row["airtable_id"] for row in resp.json()["results"]}

    def test_account_name_filter_scopes_to_that_account(self):
        self.assertEqual(self._names(account_name="ADMIN"), {"recMtgAdmin"})

    def test_account_name_filter_is_case_insensitive(self):
        # The app-side account is titled "Admin"; the Airtable record is "ADMIN".
        self.assertEqual(self._names(account_name="Admin"), {"recMtgAdmin"})

    def test_unknown_account_name_returns_nothing(self):
        self.assertEqual(self._names(account_name="Nope Ltd"), set())

    def test_no_params_returns_all(self):
        self.assertEqual(self._names(), {"recMtgAdmin", "recMtgAcme"})


class ClientPageSizePaginationTests(APITestCase):
    """?page_size= must widen the account list endpoints past the default PAGE_SIZE of 50."""

    def setUp(self):
        from team.models import UserProfile
        cache.clear()
        self.user = User.objects.create_user(username="pager", password="pass", is_staff=True)
        UserProfile.objects.create(user=self.user, airtable_collaborator_id="usrPager")
        self.client.force_authenticate(user=self.user)
        for i in range(60):
            AirtableAccount.objects.create(airtable_id=f"recPAGE{i:03d}", name=f"Account {i:03d}")

    def test_airtable_accounts_default_page_size_is_50(self):
        resp = self.client.get("/api/v1/airtable/accounts/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["results"]), 50)

    def test_airtable_accounts_honours_page_size(self):
        resp = self.client.get("/api/v1/airtable/accounts/", {"page_size": "500"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["count"], 60)
        self.assertEqual(len(body["results"]), 60)

    def test_app_accounts_honours_page_size(self):
        from accounts.models import Account
        for i in range(60):
            Account.objects.create(company_name=f"App Co {i:03d}")
        resp = self.client.get("/api/v1/accounts/accounts/", {"page_size": "500"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["results"]), 60)


# ── Scheduler mirror: Admin account routing ───────────────────────────────────

class ResolveSchedulerAccountTests(TestCase):
    """`_resolve_scheduler_account` — where a mirrored scheduler.ActionItem lands.

    There is no shared Django counterpart to the Airtable "ADMIN" account: admin
    accounts are per-user workspaces (`accounts.Account.is_admin_account=True`).
    Items under it therefore route to their assignee's own Admin account. Without
    this, mirroring resolved Admin items by airtable_id and re-attached them to the
    stale shared "ADMIN" row on every sync.
    """

    def setUp(self):
        from team.models import UserProfile

        self.admin_account = AirtableAccount.objects.create(
            airtable_id="recADMINACCT", name="ADMIN"
        )
        self.acme_account = AirtableAccount.objects.create(
            airtable_id="recACMEACCT", name="Acme Corp"
        )
        self.alice = User.objects.create_user(username="mirror_alice", password="pass")
        UserProfile.objects.create(user=self.alice, airtable_collaborator_id="usrAlice")

    def _make_item(self, airtable_id, account, assignee_airtable_id=""):
        return AirtableActionItem.objects.create(
            airtable_id=airtable_id,
            account=account,
            task=f"Task {airtable_id}",
            assignee_airtable_id=assignee_airtable_id,
        )

    def test_admin_item_resolves_to_assignees_personal_admin_account(self):
        from airtable_sync.sync import _resolve_scheduler_account

        item = self._make_item("recAdminAlice", self.admin_account, "usrAlice")
        resolved = _resolve_scheduler_account(item)

        self.assertIsNotNone(resolved)
        self.assertTrue(resolved.is_admin_account)
        self.assertEqual(resolved.admin_owner, self.alice)
        self.assertEqual(resolved.company_name, "Admin")

    def test_admin_item_creates_the_personal_admin_account_on_first_use(self):
        from accounts.models import Account as DjangoAccount
        from airtable_sync.sync import _resolve_scheduler_account

        self.assertFalse(DjangoAccount.objects.filter(admin_owner=self.alice).exists())
        _resolve_scheduler_account(self._make_item("recAdminNew", self.admin_account, "usrAlice"))
        self.assertEqual(DjangoAccount.objects.filter(admin_owner=self.alice).count(), 1)

    def test_admin_item_never_resolves_to_a_shared_admin_row(self):
        """A stale shared "ADMIN" Account must not be picked up by airtable_id."""
        from accounts.models import Account as DjangoAccount
        from airtable_sync.sync import _resolve_scheduler_account

        orphan = DjangoAccount.objects.create(
            company_name="ADMIN", airtable_id="recADMINACCT", is_admin_account=False
        )
        resolved = _resolve_scheduler_account(
            self._make_item("recAdminAlice2", self.admin_account, "usrAlice")
        )
        self.assertNotEqual(resolved.id, orphan.id)
        self.assertEqual(resolved.admin_owner, self.alice)

    def test_unassigned_admin_item_resolves_to_no_account(self):
        """Blank assignee means no owner, so there is no workspace to attach to."""
        from airtable_sync.sync import _resolve_scheduler_account

        item = self._make_item("recAdminBlank2", self.admin_account, "")
        self.assertIsNone(_resolve_scheduler_account(item))

    def test_admin_item_with_unknown_collaborator_resolves_to_no_account(self):
        from airtable_sync.sync import _resolve_scheduler_account

        item = self._make_item("recAdminGhost", self.admin_account, "usrNobody")
        self.assertIsNone(_resolve_scheduler_account(item))

    def test_non_admin_item_still_resolves_by_airtable_id(self):
        from accounts.models import Account as DjangoAccount
        from airtable_sync.sync import _resolve_scheduler_account

        acme = DjangoAccount.objects.create(
            company_name="Acme Corp", airtable_id="recACMEACCT"
        )
        item = self._make_item("recAcme2", self.acme_account, "usrAlice")
        self.assertEqual(_resolve_scheduler_account(item), acme)

    def test_item_with_no_account_resolves_to_none(self):
        from airtable_sync.sync import _resolve_scheduler_account

        self.assertIsNone(_resolve_scheduler_account(self._make_item("recNoAcct2", None)))

    def test_mirror_action_item_attaches_admin_item_to_assignees_workspace(self):
        from airtable_sync.sync import mirror_action_item_to_scheduler
        from scheduler.models import ActionItem as SchedulerActionItem

        item = self._make_item("recAdminMirror", self.admin_account, "usrAlice")
        mirror_action_item_to_scheduler(item)

        mirrored = SchedulerActionItem.objects.get(airtable_record_id="recAdminMirror")
        self.assertEqual(mirrored.assigned_to, self.alice)
        self.assertTrue(mirrored.account.is_admin_account)
        self.assertEqual(mirrored.account.admin_owner, self.alice)

    def test_mirror_action_item_leaves_unassigned_admin_item_account_blank(self):
        from airtable_sync.sync import mirror_action_item_to_scheduler
        from scheduler.models import ActionItem as SchedulerActionItem

        item = self._make_item("recAdminMirrorBlank", self.admin_account, "")
        mirror_action_item_to_scheduler(item)

        mirrored = SchedulerActionItem.objects.get(airtable_record_id="recAdminMirrorBlank")
        self.assertIsNone(mirrored.account)
        self.assertIsNone(mirrored.assigned_to)


# ── AirtableMeetingViewSet — batched filters ───────────────────────────────────


class AirtableMeetingBatchedFilterTests(APITestCase):
    """?account= and ?calendar_event_id= accept comma-separated batches so callers
    rendering many accounts or events issue one request instead of one apiece —
    the fan-out that used to trip the DRF 200/min user throttle."""

    LIST_URL = "/api/v1/airtable/meetings/"

    def setUp(self):
        # These tests issue many list calls; clear DRF's throttle counters so they
        # neither trip the 200/min user rate nor leak counts into later tests.
        cache.clear()
        self.user = User.objects.create_user(username="meetings_user", password="pass")

        self.acct_a = AirtableAccount.objects.create(airtable_id="recA", name="Account A")
        self.acct_b = AirtableAccount.objects.create(airtable_id="recB", name="Account B")
        self.acct_c = AirtableAccount.objects.create(airtable_id="recC", name="Account C")

        self.m_a = self._make_meeting("recMeetA", self.acct_a)
        self.m_b = self._make_meeting("recMeetB", self.acct_b)
        self.m_c = self._make_meeting("recMeetC", self.acct_c)
        self.m_orphan = self._make_meeting("recMeetOrphan", None)

        self.client.force_authenticate(user=self.user)

    def _make_meeting(self, airtable_id, account):
        return AirtableMeeting.objects.create(
            airtable_id=airtable_id,
            account=account,
            name=f"Meeting {airtable_id}",
            date=timezone.now(),
        )

    def _ids(self, params):
        resp = self.client.get(self.LIST_URL, params)
        self.assertEqual(resp.status_code, 200)
        return {row["airtable_id"] for row in resp.json()["results"]}

    def _make_event(self, airtable_id):
        from scheduler.models import CalendarEvent
        return CalendarEvent.objects.create(
            owner=self.user,
            title="Event",
            start_datetime=timezone.now(),
            end_datetime=timezone.now(),
            agentpm_airtable_id=airtable_id,
        )

    # ── ?account= ─────────────────────────────────────────────────────────────

    def test_single_numeric_account_unchanged(self):
        self.assertEqual(self._ids({"account": str(self.acct_a.pk)}), {"recMeetA"})

    def test_single_airtable_id_account_unchanged(self):
        self.assertEqual(self._ids({"account": "recA"}), {"recMeetA"})

    def test_batched_numeric_accounts(self):
        params = {"account": f"{self.acct_a.pk},{self.acct_b.pk}"}
        self.assertEqual(self._ids(params), {"recMeetA", "recMeetB"})

    def test_batched_airtable_id_accounts(self):
        self.assertEqual(self._ids({"account": "recA,recB"}), {"recMeetA", "recMeetB"})

    def test_batched_mixed_pk_and_airtable_id_accounts(self):
        """A batch may mix both ID forms — the frontend joins whatever it holds."""
        params = {"account": f"{self.acct_a.pk},recB"}
        self.assertEqual(self._ids(params), {"recMeetA", "recMeetB"})

    def test_batched_accounts_exclude_unlisted_and_orphan_meetings(self):
        params = {"account": f"{self.acct_a.pk},{self.acct_b.pk}"}
        ids = self._ids(params)
        self.assertNotIn("recMeetC", ids)
        self.assertNotIn("recMeetOrphan", ids)

    def test_results_carry_account_for_client_side_attribution(self):
        """CalendarPage attributes each meeting by its own `account` field rather
        than by result index, so that field must be present and correct."""
        resp = self.client.get(
            self.LIST_URL, {"account": f"{self.acct_a.pk},{self.acct_b.pk}"}
        )
        by_id = {r["airtable_id"]: r["account"] for r in resp.json()["results"]}
        self.assertEqual(by_id["recMeetA"], self.acct_a.pk)
        self.assertEqual(by_id["recMeetB"], self.acct_b.pk)

    def test_unresolvable_account_returns_empty_not_everything(self):
        self.assertEqual(self._ids({"account": "recDOESNOTEXIST"}), set())

    def test_partially_resolvable_account_batch_returns_the_matches(self):
        params = {"account": f"{self.acct_a.pk},recNOPE"}
        self.assertEqual(self._ids(params), {"recMeetA"})

    def test_whitespace_and_empty_tokens_tolerated_in_account_batch(self):
        params = {"account": f" {self.acct_a.pk} ,,recB,"}
        self.assertEqual(self._ids(params), {"recMeetA", "recMeetB"})

    # ── ?calendar_event_id= ───────────────────────────────────────────────────

    def test_single_calendar_event_id_unchanged(self):
        ev = self._make_event("recMeetA")
        self.assertEqual(self._ids({"calendar_event_id": str(ev.pk)}), {"recMeetA"})

    def test_batched_calendar_event_ids(self):
        ev1 = self._make_event("recMeetA")
        ev2 = self._make_event("recMeetB")
        params = {"calendar_event_id": f"{ev1.pk},{ev2.pk}"}
        self.assertEqual(self._ids(params), {"recMeetA", "recMeetB"})

    def test_batched_calendar_events_skip_those_without_a_link(self):
        """An event with no agentpm_airtable_id contributes nothing, but must not
        void the whole batch."""
        ev_linked = self._make_event("recMeetA")
        ev_unlinked = self._make_event("")
        params = {"calendar_event_id": f"{ev_linked.pk},{ev_unlinked.pk}"}
        self.assertEqual(self._ids(params), {"recMeetA"})

    def test_calendar_event_batch_with_no_links_returns_empty(self):
        ev = self._make_event("")
        self.assertEqual(self._ids({"calendar_event_id": str(ev.pk)}), set())

    def test_nonexistent_calendar_event_returns_empty(self):
        self.assertEqual(self._ids({"calendar_event_id": "999999"}), set())

    def test_unparseable_calendar_event_returns_empty_not_everything(self):
        self.assertEqual(self._ids({"calendar_event_id": "not-an-id"}), set())

    # ── Pagination ───────────────────────────────────────────────────────────

    def test_page_size_widens_batched_response(self):
        """Batched requests span many accounts and would otherwise be silently
        truncated at the project-default PAGE_SIZE of 50."""
        for i in range(60):
            self._make_meeting(f"recBulk{i}", self.acct_a)
        resp = self.client.get(
            self.LIST_URL, {"account": str(self.acct_a.pk), "page_size": "500"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["results"]), 61)

    def test_response_keeps_the_drf_envelope(self):
        """Attaching ClientPageSizePagination must not change the response shape —
        callers read .data.results."""
        resp = self.client.get(self.LIST_URL, {"account": str(self.acct_a.pk)})
        body = resp.json()
        self.assertIn("results", body)
        self.assertIn("count", body)

    def test_401_unauthenticated(self):
        self.client.force_authenticate(user=None)
        resp = self.client.get(self.LIST_URL, {"account": "recA,recB"})
        self.assertEqual(resp.status_code, 401)


# ── Zoom notes: storage, endpoints, and write-back isolation ───────────────────

class PushMeetingZoomNotesUnitTests(TestCase):
    """write_back.push_meeting_zoom_notes — isolated from the Gong push."""

    def setUp(self):
        self.account = make_airtable_account()

    @patch("airtable_sync.write_back.get_table")
    def test_real_meeting_updates_zoom_columns(self, mock_get_table):
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTG001", account=self.account)
        meeting.zoom_notes = "Zoom recap"
        meeting.zoom_url = "https://zoom.us/rec/abc"
        meeting.save()

        from .write_back import push_meeting_zoom_notes
        self.assertTrue(push_meeting_zoom_notes(meeting))

        mock_table.update.assert_called_once_with(
            "recMTG001",
            {"Zoom Notes": "Zoom recap", "Zoom URL": "https://zoom.us/rec/abc"},
        )
        mock_table.create.assert_not_called()

    @patch("airtable_sync.write_back.get_table")
    def test_zoom_url_omitted_when_blank(self, mock_get_table):
        """A blank URL is left out so it can't clear an existing Airtable value."""
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTG002")
        meeting.zoom_notes = "Just notes"
        meeting.save()

        from .write_back import push_meeting_zoom_notes
        push_meeting_zoom_notes(meeting)

        mock_table.update.assert_called_once_with("recMTG002", {"Zoom Notes": "Just notes"})

    @patch("airtable_sync.write_back.get_table")
    def test_missing_airtable_column_returns_false_without_raising(self, mock_get_table):
        """An Airtable base with no 'Zoom Notes' column degrades, it doesn't explode."""
        mock_table = MagicMock()
        mock_table.update.side_effect = Exception("UNKNOWN_FIELD_NAME: Zoom Notes")
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="recMTG003")
        meeting.zoom_notes = "Zoom recap"
        meeting.save()

        from .write_back import push_meeting_zoom_notes
        self.assertFalse(push_meeting_zoom_notes(meeting))

        # The local copy is still there — that's the point of isolating the call.
        meeting.refresh_from_db()
        self.assertEqual(meeting.zoom_notes, "Zoom recap")

    @patch("airtable_sync.write_back.get_table")
    def test_gong_create_payload_never_carries_zoom_fields(self, mock_get_table):
        """Stub promotion must not send Zoom keys — a missing column would fail the
        whole create and lose the Gong notes with it."""
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": "recPROMO1"}
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="local-9-deadbeef", gong_notes="Gong notes")
        meeting.zoom_notes = "Zoom recap"
        meeting.zoom_url = "https://zoom.us/rec/xyz"
        meeting.save()

        from .write_back import push_meeting_gong_notes
        self.assertTrue(push_meeting_gong_notes(meeting))

        created_fields = mock_table.create.call_args[0][0]
        self.assertEqual(created_fields["Gong Notes"], "Gong notes")
        self.assertNotIn("Zoom Notes", created_fields)
        self.assertNotIn("Zoom URL", created_fields)

    @patch("airtable_sync.write_back.get_table")
    def test_stub_meeting_is_promoted_before_zoom_update(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": "recPROMO2"}
        mock_get_table.return_value = mock_table

        meeting = make_meeting(airtable_id="local-7-cafebabe")
        meeting.zoom_notes = "Zoom recap"
        meeting.save()

        from .write_back import push_meeting_zoom_notes
        self.assertTrue(push_meeting_zoom_notes(meeting))

        meeting.refresh_from_db()
        self.assertEqual(meeting.airtable_id, "recPROMO2")
        mock_table.update.assert_called_once_with("recPROMO2", {"Zoom Notes": "Zoom recap"})


class ZoomNotesAPITests(TestCase):
    """PATCH /airtable/meetings/<pk>/zoom-notes/ and the by-event variant."""

    def setUp(self):
        self.user = User.objects.create_user("zoomuser", password="pass", is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.account = make_airtable_account()

    def test_401_unauthenticated_by_pk(self):
        self.client.force_authenticate(user=None)
        meeting = make_meeting(airtable_id="recMTG001")
        resp = self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/zoom-notes/",
            {"zoom_notes": "x"}, format="json",
        )
        self.assertEqual(resp.status_code, 401)

    def test_401_unauthenticated_by_event(self):
        self.client.force_authenticate(user=None)
        event = make_calendar_event(self.user)
        resp = self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/zoom-notes/",
            {"zoom_notes": "x"}, format="json",
        )
        self.assertEqual(resp.status_code, 401)

    @patch("airtable_sync.write_back.get_table")
    def test_save_zoom_notes_leaves_gong_notes_alone(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        meeting = make_meeting(airtable_id="recMTG001", account=self.account, gong_notes="Gong recap")

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/zoom-notes/",
            {"zoom_notes": "Zoom recap"}, format="json",
        )

        self.assertEqual(resp.status_code, 200)
        meeting.refresh_from_db()
        self.assertEqual(meeting.zoom_notes, "Zoom recap")
        self.assertEqual(meeting.gong_notes, "Gong recap")

    @patch("airtable_sync.write_back.get_table")
    def test_save_gong_notes_leaves_zoom_notes_alone(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        meeting = make_meeting(airtable_id="recMTG001", account=self.account)
        meeting.zoom_notes = "Zoom recap"
        meeting.save()

        self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/gong-notes/",
            {"gong_notes": "Gong recap"}, format="json",
        )

        meeting.refresh_from_db()
        self.assertEqual(meeting.gong_notes, "Gong recap")
        self.assertEqual(meeting.zoom_notes, "Zoom recap")

    @patch("airtable_sync.write_back.get_table")
    def test_by_event_creates_stub_and_saves_zoom_notes(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.create.return_value = {"id": "recSTUBZOOM"}
        mock_get_table.return_value = mock_table

        event = make_calendar_event(self.user, title="Acme Sync")

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/by-event/{event.pk}/zoom-notes/",
            {"zoom_notes": "Zoom recap"}, format="json",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["zoom_notes"], "Zoom recap")
        event.refresh_from_db()
        self.assertEqual(event.agentpm_airtable_id, "recSTUBZOOM")

    def test_by_event_404_for_unknown_event(self):
        resp = self.client.patch(
            "/api/v1/airtable/meetings/by-event/999999/zoom-notes/",
            {"zoom_notes": "x"}, format="json",
        )
        self.assertEqual(resp.status_code, 404)

    @patch("airtable_sync.write_back.get_table")
    def test_non_member_gets_404_not_403(self, mock_get_table):
        """Scoping matches the Gong path: no membership, no existence leak."""
        mock_get_table.return_value = MagicMock()
        outsider = User.objects.create_user("outsider", password="pass")
        self.client.force_authenticate(user=outsider)
        meeting = make_meeting(airtable_id="recMTG001", account=self.account)

        resp = self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/zoom-notes/",
            {"zoom_notes": "x"}, format="json",
        )
        self.assertEqual(resp.status_code, 404)

    @patch("airtable_sync.write_back.get_table")
    def test_serializer_exposes_both_note_fields(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        meeting = make_meeting(airtable_id="recMTG001", account=self.account)
        resp = self.client.patch(
            f"/api/v1/airtable/meetings/{meeting.pk}/zoom-notes/",
            {"zoom_notes": "Zoom recap"}, format="json",
        )
        body = resp.json()
        for key in ("gong_notes", "gong_url", "zoom_notes", "zoom_url"):
            self.assertIn(key, body)


class SyncMeetingsZoomFieldTests(TestCase):
    """sync_meetings must not blank locally-held Zoom notes when Airtable is silent."""

    @patch("airtable_sync.sync.get_table")
    def test_blank_airtable_zoom_notes_preserve_local_value(self, mock_get_table):
        meeting = make_meeting(airtable_id="recMTG001")
        meeting.zoom_notes = "Locally imported recap"
        meeting.save()

        mock_table = MagicMock()
        mock_table.all.return_value = [{
            "id": "recMTG001",
            "fields": {"Name": "Q2 Review", "Gong Notes": ""},
        }]
        mock_get_table.return_value = mock_table

        from .sync import sync_meetings
        sync_meetings()

        meeting.refresh_from_db()
        self.assertEqual(meeting.zoom_notes, "Locally imported recap")

    @patch("airtable_sync.sync.get_table")
    def test_airtable_zoom_notes_are_pulled_in(self, mock_get_table):
        meeting = make_meeting(airtable_id="recMTG001")

        mock_table = MagicMock()
        mock_table.all.return_value = [{
            "id": "recMTG001",
            "fields": {
                "Name": "Q2 Review",
                "Zoom Notes": "From Airtable",
                "Zoom URL": "https://zoom.us/rec/1",
            },
        }]
        mock_get_table.return_value = mock_table

        from .sync import sync_meetings
        sync_meetings()

        meeting.refresh_from_db()
        self.assertEqual(meeting.zoom_notes, "From Airtable")
        self.assertEqual(meeting.zoom_url, "https://zoom.us/rec/1")

    @patch("airtable_sync.sync.get_table")
    def test_newline_only_airtable_notes_do_not_overwrite_local_notes(self, mock_get_table):
        """Airtable richText reports "\\n" for a cleared cell and never drops the key.

        A truthiness test would treat that as content, overwrite the locally-imported
        recap with "\\n", and — since "\\n" is itself truthy — make the meeting look
        already-summarised to the recap-email scanner, which would skip it forever.
        """
        meeting = make_meeting(airtable_id="recMTG001", gong_notes="Locally imported Gong recap")
        meeting.zoom_notes = "Locally imported Zoom recap"
        meeting.save()

        mock_table = MagicMock()
        mock_table.all.return_value = [{
            "id": "recMTG001",
            "fields": {"Name": "Q2 Review", "Gong Notes": "\n", "Zoom Notes": "\n", "Zoom URL": "  "},
        }]
        mock_get_table.return_value = mock_table

        from .sync import sync_meetings
        sync_meetings()

        meeting.refresh_from_db()
        self.assertEqual(meeting.gong_notes, "Locally imported Gong recap")
        self.assertEqual(meeting.zoom_notes, "Locally imported Zoom recap")
        self.assertEqual(meeting.zoom_url, "")


class PushAccountSegmentWorkspacesUnitTests(TestCase):
    """write_back.push_account_segment_workspaces — no HTTP, pure function."""

    @patch("airtable_sync.write_back.get_table")
    def test_pushes_value_to_airtable(self, mock_get_table):
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        account = make_airtable_account(airtable_id="recACCT001")
        account.segment_workspaces = "<https://app.segment.com/acme|Acme Workspace>"
        account.save()

        from .write_back import push_account_segment_workspaces
        self.assertTrue(push_account_segment_workspaces(account))

        mock_table.update.assert_called_once_with(
            "recACCT001",
            {"Segment Workspaces": "<https://app.segment.com/acme|Acme Workspace>"},
        )

    def test_no_airtable_id_returns_false_without_calling_airtable(self):
        account = AirtableAccount(name="No Record Yet", segment_workspaces="x")
        from .write_back import push_account_segment_workspaces
        self.assertFalse(push_account_segment_workspaces(account))

    @patch("airtable_sync.write_back.get_table")
    def test_airtable_failure_returns_false_without_raising(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.update.side_effect = Exception("boom")
        mock_get_table.return_value = mock_table

        account = make_airtable_account(airtable_id="recACCT002")
        account.segment_workspaces = "x"
        account.save()

        from .write_back import push_account_segment_workspaces
        self.assertFalse(push_account_segment_workspaces(account))


class AirtableAccountSegmentWorkspacesAPITests(APITestCase):
    """PATCH /airtable/accounts/<id>/ must write-through segment_workspaces."""

    def setUp(self):
        # Staff bypasses the team-membership scoping in get_queryset — sufficient here
        # since this suite is about the write-through push, not visibility.
        self.user = User.objects.create_user(
            username="segworkspaceuser", password="{PASSWORD}", is_staff=True
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.account = make_airtable_account(airtable_id="recACCT001")

    @patch("airtable_sync.write_back.get_table")
    def test_patch_saves_locally_and_pushes_to_airtable(self, mock_get_table):
        mock_table = MagicMock()
        mock_get_table.return_value = mock_table

        resp = self.client.patch(
            f"/api/v1/airtable/accounts/{self.account.pk}/",
            {"segment_workspaces": "<https://app.segment.com/acme|Acme>"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        self.account.refresh_from_db()
        self.assertEqual(self.account.segment_workspaces, "<https://app.segment.com/acme|Acme>")
        mock_table.update.assert_called_once_with(
            "recACCT001",
            {"Segment Workspaces": "<https://app.segment.com/acme|Acme>"},
        )

    @patch("airtable_sync.write_back.get_table")
    def test_airtable_failure_does_not_block_local_save(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.update.side_effect = Exception("boom")
        mock_get_table.return_value = mock_table

        resp = self.client.patch(
            f"/api/v1/airtable/accounts/{self.account.pk}/",
            {"segment_workspaces": "saved locally"},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        self.account.refresh_from_db()
        self.assertEqual(self.account.segment_workspaces, "saved locally")

    def test_patch_with_no_editable_fields_does_not_touch_airtable(self):
        """A PATCH carrying no whitelisted field must not call the Airtable client at all."""
        with patch("airtable_sync.write_back.get_table") as mock_get_table:
            resp = self.client.patch(
                f"/api/v1/airtable/accounts/{self.account.pk}/",
                {"name": "Should be ignored"},
                format="json",
            )
            self.assertEqual(resp.status_code, 200)
            mock_get_table.assert_not_called()

    def test_401_unauthenticated(self):
        self.client.force_authenticate(user=None)
        resp = self.client.patch(
            f"/api/v1/airtable/accounts/{self.account.pk}/",
            {"segment_workspaces": "x"},
            format="json",
        )
        self.assertEqual(resp.status_code, 401)


class SyncAccountsSegmentWorkspacesFieldTests(TestCase):
    """sync_accounts must not blank a locally-saved segment_workspaces when Airtable is silent.

    Same guard, and the same reason, as SyncMeetingsZoomFieldTests above: this field is
    edited only through the app UI (Airtable has no flow that populates it), so an
    unguarded 30-minute pull was blanking whatever the user had just saved back to "".
    """

    @patch("airtable_sync.sync.get_table")
    def test_blank_airtable_value_preserves_local_value(self, mock_get_table):
        account = make_airtable_account(airtable_id="recACCT001")
        account.segment_workspaces = "Locally saved workspace link"
        account.save()

        mock_table = MagicMock()
        mock_table.all.return_value = [{
            "id": "recACCT001",
            "fields": {"Account Name": "Acme Corp"},
        }]
        mock_get_table.return_value = mock_table

        from .sync import sync_accounts
        sync_accounts()

        account.refresh_from_db()
        self.assertEqual(account.segment_workspaces, "Locally saved workspace link")

    @patch("airtable_sync.sync.get_table")
    def test_non_blank_airtable_value_is_pulled_in(self, mock_get_table):
        account = make_airtable_account(airtable_id="recACCT001")

        mock_table = MagicMock()
        mock_table.all.return_value = [{
            "id": "recACCT001",
            "fields": {"Account Name": "Acme Corp", "Segment Workspaces": "From Airtable"},
        }]
        mock_get_table.return_value = mock_table

        from .sync import sync_accounts
        sync_accounts()

        account.refresh_from_db()
        self.assertEqual(account.segment_workspaces, "From Airtable")

    @patch("airtable_sync.sync.get_table")
    def test_whitespace_only_airtable_value_does_not_overwrite_local_value(self, mock_get_table):
        account = make_airtable_account(airtable_id="recACCT001")
        account.segment_workspaces = "Locally saved workspace link"
        account.save()

        mock_table = MagicMock()
        mock_table.all.return_value = [{
            "id": "recACCT001",
            "fields": {"Account Name": "Acme Corp", "Segment Workspaces": "\n"},
        }]
        mock_get_table.return_value = mock_table

        from .sync import sync_accounts
        sync_accounts()

        account.refresh_from_db()
        self.assertEqual(account.segment_workspaces, "Locally saved workspace link")


class CalendarEventAccountLinkAdminDisplayNameTests(APITestCase):
    """categorize_event / get_event_link / batch_event_links must display "Admin", never
    the shared Airtable "ADMIN" row's literal casing.

    CalendarEventAccountLink can only FK to AirtableAccount, so an event dragged onto the
    sidebar's per-user "Admin" pill (an accounts.Account) still ends up stored against the
    shared AirtableAccount named "ADMIN" — set_manual_categorization's name__iexact fallback.
    The frontend then does an exact-string compare against the sidebar's "Admin" label, so
    the mismatched case made the event disappear from that account's view entirely.
    """

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="admindisplayuser", password="pass")
        self.client.force_authenticate(user=self.user)
        self.admin_account = AirtableAccount.objects.create(airtable_id="recADMINDISP", name="ADMIN")
        self.acme_account = AirtableAccount.objects.create(airtable_id="recACMEDISP", name="Acme Corp")

    def test_categorize_event_returns_admin_not_all_caps(self):
        # Mirrors the real drag flow: the sidebar's "Admin" pill is a Django
        # accounts.Account, so account_id is that PK — a different sequence than
        # AirtableAccount's, hence a value guaranteed not to collide with either
        # AirtableAccount created in setUp.
        resp = self.client.post(
            "/api/v1/airtable/categorize/",
            {"event_uid": "evt-admin-1", "account_id": 999999, "account_name": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["account"]["name"], "Admin")

    def test_categorize_event_leaves_ordinary_account_name_untouched(self):
        resp = self.client.post(
            "/api/v1/airtable/categorize/",
            {"event_uid": "evt-acme-1", "account_id": self.acme_account.id, "account_name": "Acme Corp"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["account"]["name"], "Acme Corp")

    def test_get_event_link_returns_admin_not_all_caps(self):
        CalendarEventAccountLink.objects.create(
            calendar_event_uid="evt-admin-2", account=self.admin_account, match_method="manual"
        )
        resp = self.client.get("/api/v1/airtable/event-link/", {"event_uid": "evt-admin-2"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["account_name"], "Admin")

    def test_get_event_link_leaves_ordinary_account_name_untouched(self):
        CalendarEventAccountLink.objects.create(
            calendar_event_uid="evt-acme-2", account=self.acme_account, match_method="manual"
        )
        resp = self.client.get("/api/v1/airtable/event-link/", {"event_uid": "evt-acme-2"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["account_name"], "Acme Corp")

    def test_batch_event_links_returns_admin_not_all_caps(self):
        CalendarEventAccountLink.objects.create(
            calendar_event_uid="evt-admin-3", account=self.admin_account, match_method="manual"
        )
        CalendarEventAccountLink.objects.create(
            calendar_event_uid="evt-acme-3", account=self.acme_account, match_method="manual"
        )
        resp = self.client.post(
            "/api/v1/airtable/event-links/batch/",
            {"event_uids": ["evt-admin-3", "evt-acme-3"]},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["evt-admin-3"]["account_name"], "Admin")
        self.assertEqual(body["evt-acme-3"]["account_name"], "Acme Corp")


class UnassignedAndTeamMemberAssigneeWriteTests(APITestCase):
    """Who may update — and reassign — an action item.

    Unassigned items are shared: anyone who can see one may edit it, including assigning it
    to someone else. And "the assignee" may be stored as either an Airtable collaborator id
    (``usr…``, from the sync) or a TeamMember pk (from every in-app assignee picker); the
    latter used to lock the item against its own assignee.
    """

    FIELDS = "/api/v1/airtable/action-items/{}/fields/"

    def setUp(self):
        cache.clear()
        from team.models import TeamMember, UserProfile
        self.me = User.objects.create_user("writer_me", password="{PASSWORD}")
        UserProfile.objects.create(user=self.me, airtable_collaborator_id="usrMINE", staff_view_override=False)
        self.my_member = TeamMember.objects.create(user=self.me, full_name="Me Writer", email="me@x.test")
        self.other = User.objects.create_user("writer_other", password="{PASSWORD}")
        self.other_member = TeamMember.objects.create(user=self.other, full_name="Other Person", email="o@x.test")
        self.account = AirtableAccount.objects.create(airtable_id="recWACCT", name="Acme Corp")
        from accounts.models import Account
        Account.objects.create(company_name="Acme Corp", airtable_id="recWACCT").team_members.add(self.my_member)
        self.client.force_authenticate(user=self.me)

    def _item(self, assignee, airtable_id="recW1"):
        return AirtableActionItem.objects.create(
            airtable_id=airtable_id, account=self.account, task="Task", assignee_airtable_id=assignee,
        )

    def test_unauthenticated_is_401(self):
        self.client.force_authenticate(user=None)
        item = self._item("")
        resp = self.client.patch(self.FIELDS.format(item.airtable_id), {"task": "x"}, format="json")
        self.assertEqual(resp.status_code, 401)

    @patch("airtable_sync.views.get_table")
    def test_anyone_can_assign_an_unassigned_item_to_someone_else(self, mock_get_table):
        # "Anyone" on the item's account — the assignee must be on it too (assignment.py).
        from accounts.models import Account
        Account.objects.get(company_name="Acme Corp").team_members.add(self.other_member)
        mock_get_table.return_value = MagicMock()
        item = self._item("")
        resp = self.client.patch(
            self.FIELDS.format(item.airtable_id),
            {"assignee_airtable_id": str(self.other_member.pk), "assignee_name": "Other Person"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        self.assertEqual(item.assignee_airtable_id, str(self.other_member.pk))
        self.assertEqual(item.assignee_name, "Other Person")

    @patch("airtable_sync.views.get_table")
    def test_viewset_patch_on_unassigned_item_is_allowed(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = self._item("")
        resp = self.client.patch(f"/api/v1/airtable/action-items/{item.pk}/", {"priority": "High"}, format="json")
        self.assertEqual(resp.status_code, 200, getattr(resp, "data", None))

    @patch("airtable_sync.views.get_table")
    def test_item_assigned_by_team_member_pk_is_writable_by_that_member(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = self._item(str(self.my_member.pk))
        resp = self.client.patch(self.FIELDS.format(item.airtable_id), {"task": "Renamed"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)

    @patch("airtable_sync.views.get_table")
    def test_item_assigned_to_another_team_member_is_still_denied(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = self._item(str(self.other_member.pk))
        resp = self.client.patch(self.FIELDS.format(item.airtable_id), {"task": "Renamed"}, format="json")
        self.assertEqual(resp.status_code, 403)

    @patch("airtable_sync.views.get_table")
    def test_item_assigned_to_another_collaborator_is_still_denied(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = self._item("usrSOMEONEELSE")
        resp = self.client.patch(self.FIELDS.format(item.airtable_id), {"task": "Renamed"}, format="json")
        self.assertEqual(resp.status_code, 403)

    def test_user_without_team_member_cannot_match_a_pk_assignee(self):
        from airtable_sync.views import _can_write_action_item
        loner = User.objects.create_user("loner", password="{PASSWORD}")
        item = self._item(str(self.other_member.pk))
        self.assertFalse(_can_write_action_item(loner, item))


class AccountIdSpaceCollisionTests(APITestCase):
    """Regression: the calendar's account pickers mix AirtableAccount ids with Django `Account` ids
    (an account that exists only in the app — each user's "Admin" workspace — carries its Django id).
    The create path read that number as an AirtableAccount id, so an action item made for "Admin"
    (Django id 18) was filed under whichever AirtableAccount happened to have pk 18 (GoodInside)."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("collide", password="{PASSWORD}", is_staff=True)
        self.client.force_authenticate(user=self.user)
        self.admin_at = AirtableAccount.objects.create(airtable_id="recADMIN", name="ADMIN")
        self.other_at = AirtableAccount.objects.create(airtable_id="recGOOD", name="GoodInside")

    @patch("airtable_sync.write_back.push_action_item_create", return_value="recSLACK")
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_create_with_a_colliding_id_and_a_name_files_under_the_named_account(self, _m, _p):
        resp = self.client.post(
            "/api/v1/airtable/action-items/",
            # `account` is a Django id that happens to equal GoodInside's AirtableAccount pk.
            {"task": "Slack / Email", "status": "Open", "priority": "Medium",
             "account": self.other_at.pk, "account_name": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        item = AirtableActionItem.objects.get(airtable_id="recSLACK")
        self.assertEqual(item.account_id, self.admin_at.pk)
        self.assertEqual(resp.data["account_name"], "ADMIN")

    @patch("airtable_sync.write_back.push_action_item_create", return_value="recSAME")
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_create_with_a_matching_id_and_name_is_unchanged(self, _m, _p):
        resp = self.client.post(
            "/api/v1/airtable/action-items/",
            {"task": "T", "status": "Open", "priority": "Medium",
             "account": self.other_at.pk, "account_name": "goodinside"},  # case differs only
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(AirtableActionItem.objects.get(airtable_id="recSAME").account_id, self.other_at.pk)

    @patch("airtable_sync.write_back.push_action_item_create", return_value="recDRIFT")
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_a_name_that_matches_nothing_falls_back_to_the_id(self, _m, _p):
        """An account whose Django name drifted from its Airtable name still resolves by id."""
        resp = self.client.post(
            "/api/v1/airtable/action-items/",
            {"task": "T", "status": "Open", "priority": "Medium",
             "account": self.other_at.pk, "account_name": "GoodInside Holdings, Inc."},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(AirtableActionItem.objects.get(airtable_id="recDRIFT").account_id, self.other_at.pk)

    @patch("airtable_sync.views.get_table")
    def test_reassigning_with_a_colliding_id_and_a_name_also_follows_the_name(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = AirtableActionItem.objects.create(airtable_id="recMOVE", task="T", account=self.other_at)
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/",
            {"account": self.other_at.pk, "account_name": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        self.assertEqual(item.account_id, self.admin_at.pk)

    def test_resolver_directly(self):
        from airtable_sync.account_mirror import resolve_airtable_account
        self.assertEqual(resolve_airtable_account(pk=self.other_at.pk, name="Admin"), self.admin_at)
        self.assertEqual(resolve_airtable_account(pk=self.other_at.pk, name="GoodInside"), self.other_at)
        self.assertEqual(resolve_airtable_account(pk=self.other_at.pk), self.other_at)
        self.assertEqual(resolve_airtable_account(name="admin"), self.admin_at)
        self.assertIsNone(resolve_airtable_account(pk=99999, name="Nobody"))


class AccountIdGuardTests(APITestCase):
    """Guards around the two account id spaces (see AccountIdSpaceCollisionTests)."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("guard", password="pass", is_staff=True)
        self.client.force_authenticate(user=self.user)
        self.admin_at = AirtableAccount.objects.create(airtable_id="recADMIN", name="ADMIN")
        self.other_at = AirtableAccount.objects.create(airtable_id="recGOOD", name="GoodInside")

    @patch("airtable_sync.write_back.push_action_item_create", return_value="recNOPE")
    def test_create_with_a_nonexistent_id_is_a_fixed_400_without_the_id(self, push):
        resp = self.client.post(
            "/api/v1/airtable/action-items/",
            {"task": "T", "status": "Open", "priority": "Medium", "account": 987654},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("987654", str(resp.data))
        push.assert_not_called()

    @patch("airtable_sync.write_back.push_action_item_create", return_value="recIDONLY")
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_id_only_that_resolves_is_accepted(self, _m, _p):
        resp = self.client.post(
            "/api/v1/airtable/action-items/",
            {"task": "T", "status": "Open", "priority": "Medium", "account": self.other_at.pk},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(AirtableActionItem.objects.get(airtable_id="recIDONLY").account_id, self.other_at.pk)

    @patch("airtable_sync.views.get_table")
    def test_fields_with_a_nonexistent_id_is_a_fixed_400_and_changes_nothing(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        item = AirtableActionItem.objects.create(airtable_id="recKEEP", task="T", account=self.other_at)
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/", {"account": 987654}, format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("987654", str(resp.data))
        item.refresh_from_db()
        self.assertEqual(item.account_id, self.other_at.pk)

    @patch("airtable_sync.views.get_table")
    @patch("airtable_sync.write_back.push_action_item_update", return_value=True)
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_generic_patch_name_wins_on_mismatch(self, _m, _p, mock_get_table):
        item = AirtableActionItem.objects.create(airtable_id="recGEN", task="T", account=self.other_at)
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.pk}/",
            {"account": self.other_at.pk, "account_name": "Admin"}, format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        self.assertEqual(item.account_id, self.admin_at.pk)

    @patch("airtable_sync.write_back.push_action_item_update", return_value=True)
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_generic_patch_with_a_nonexistent_id_is_refused(self, _m, _p):
        item = AirtableActionItem.objects.create(airtable_id="recGEN2", task="T", account=self.other_at)
        resp = self.client.patch(f"/api/v1/airtable/action-items/{item.pk}/", {"account": 987654}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("987654", str(resp.data))
        item.refresh_from_db()
        self.assertEqual(item.account_id, self.other_at.pk)

    def test_a_mismatch_override_is_logged_at_warning(self):
        from airtable_sync.account_mirror import resolve_airtable_account
        with self.assertLogs("airtable_sync.account_mirror", level="WARNING") as cm:
            resolve_airtable_account(pk=self.other_at.pk, name="Admin")
        self.assertIn("name won", cm.output[0])

    def test_agreeing_id_and_name_do_not_log(self):
        from airtable_sync.account_mirror import resolve_airtable_account
        with self.assertNoLogs("airtable_sync.account_mirror", level="WARNING"):
            resolve_airtable_account(pk=self.other_at.pk, name="goodinside")


class SharedAdminAccountMembershipTests(APITestCase):
    """The shared Airtable "Admin" row is every user's own workspace. No Django Account carries its
    airtable_id, so the membership lookup must not be what decides (it 403'd everyone without the
    staff data view once the name started winning over a misfiling id)."""

    def setUp(self):
        cache.clear()
        from accounts.models import Account
        from team.models import UserProfile
        self.admin_at = AirtableAccount.objects.create(airtable_id="recOyHsTVIH3VgWTF", name="ADMIN")
        self.good_at = AirtableAccount.objects.create(airtable_id="recGOOD", name="GoodInside")
        self.other_at = AirtableAccount.objects.create(airtable_id="recSECRET", name="Secret Co")
        Account.objects.create(company_name="Secret Co", airtable_id="recSECRET")  # nobody here is on it
        self.basic = User.objects.create_user("basicu", password="pass")
        self.staff_no_view = User.objects.create_user("staffu", password="pass", is_staff=True)
        UserProfile.objects.update_or_create(user=self.staff_no_view, defaults={"staff_view_override": False})
        self.staff_no_view.refresh_from_db()

    def _users(self):
        return [("basic", self.basic), ("staff-view-off", self.staff_no_view)]

    @patch("airtable_sync.write_back.push_action_item_create")
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_create_on_admin_by_name_and_by_id_is_allowed_and_filed_under_ADMIN(self, _m, push):
        n = 0
        for label, user in self._users():
            for form in ("name", "id", "colliding-id+name"):
                n += 1
                push.return_value = f"recAD{n}"
                body = {"task": f"{label}-{form}", "status": "Open", "priority": "Medium"}
                if form == "name":
                    body["account_name"] = "Admin"
                elif form == "id":
                    body["account"] = self.admin_at.pk
                else:
                    body.update(account=self.good_at.pk, account_name="Admin")
                self.client.force_authenticate(user=user)
                resp = self.client.post("/api/v1/airtable/action-items/", body, format="json")
                self.assertEqual(resp.status_code, 201, (label, form, resp.data))
                self.assertEqual(AirtableActionItem.objects.get(airtable_id=f"recAD{n}").account_id, self.admin_at.pk)

    @patch("airtable_sync.write_back.push_action_item_create", return_value="recNOPE")
    def test_an_ordinary_account_the_user_is_not_on_is_still_403(self, push):
        for label, user in self._users():
            self.client.force_authenticate(user=user)
            resp = self.client.post(
                "/api/v1/airtable/action-items/",
                {"task": "x", "status": "Open", "priority": "Medium", "account_name": "Secret Co"}, format="json",
            )
            self.assertEqual(resp.status_code, 403, label)
        push.assert_not_called()

    @patch("airtable_sync.views.get_table")
    def test_reassign_onto_admin_and_not_onto_a_foreign_account(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        for label, user in self._users():
            self.client.force_authenticate(user=user)
            item = AirtableActionItem.objects.create(airtable_id=f"recR{label}", task="T", account=self.good_at)
            resp = self.client.patch(
                f"/api/v1/airtable/action-items/{item.airtable_id}/fields/",
                {"account": self.good_at.pk, "account_name": "Admin"}, format="json",
            )
            self.assertEqual(resp.status_code, 200, (label, resp.data))
            item.refresh_from_db()
            self.assertEqual(item.account_id, self.admin_at.pk)

    @patch("airtable_sync.write_back.push_action_item_update", return_value=True)
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_generic_patch_onto_admin_allowed_foreign_refused(self, _m, _p):
        for label, user in self._users():
            self.client.force_authenticate(user=user)
            item = AirtableActionItem.objects.create(airtable_id=f"recG{label}", task="T", account=self.good_at)
            ok = self.client.patch(f"/api/v1/airtable/action-items/{item.pk}/",
                                   {"account": self.admin_at.pk}, format="json")
            self.assertEqual(ok.status_code, 200, (label, ok.data))
            bad = self.client.patch(f"/api/v1/airtable/action-items/{item.pk}/",
                                    {"account": self.other_at.pk}, format="json")
            self.assertEqual(bad.status_code, 403, label)

    def test_another_users_private_admin_items_stay_invisible(self):
        mine = AirtableActionItem.objects.create(
            airtable_id="recPRIV", task="private", account=self.admin_at, assignee_airtable_id="usrOTHER")
        for label, user in self._users():
            self.client.force_authenticate(user=user)
            resp = self.client.get("/api/v1/airtable/action-items/")
            rows = resp.data["results"] if isinstance(resp.data, dict) else resp.data
            self.assertNotIn(mine.airtable_id, [r["airtable_id"] for r in rows], label)
            self.assertEqual(self.client.get(f"/api/v1/airtable/action-items/{mine.pk}/").status_code, 404, label)

    def test_only_the_admin_name_is_widened(self):
        from airtable_sync.account_mirror import is_shared_admin_account
        self.assertTrue(is_shared_admin_account(self.admin_at))
        self.assertFalse(is_shared_admin_account(self.good_at))
        self.assertFalse(is_shared_admin_account(None))
        self.assertFalse(is_shared_admin_account(AirtableAccount(name="Admin Corp")))


class AppCreatedAccountLinkingTests(APITestCase):
    """Regression: an account created in the app had an `airtable_id` but no
    AirtableAccount mirror until the next pull sync, so every attempt to attach an
    action item to it (create from the account page, create on the action items
    page, reassign in the modal) resolved no account and saved the item unlinked
    with a 200/201 — no error anywhere."""

    def setUp(self):
        cache.clear()
        from accounts.models import Account
        from team.models import TeamMember
        self.user = User.objects.create_user("owner", password="pass", is_staff=True)
        self.client.force_authenticate(user=self.user)
        self.member = TeamMember.objects.create(full_name="Owner", email="owner@example.com", user=self.user)
        self.account = Account.objects.create(company_name="Archistrator", airtable_id="recNEWACCT", created_by=self.user)
        self.account.team_members.add(self.member)

    @patch("airtable_sync.write_back.push_action_item_create", return_value="recITEM1")
    @patch("airtable_sync.sync.mirror_action_item_to_scheduler")
    def test_create_by_account_name_links_unmirrored_account(self, _mirror, _push):
        self.assertFalse(AirtableAccount.objects.filter(airtable_id="recNEWACCT").exists())
        resp = self.client.post(
            "/api/v1/airtable/action-items/",
            {"task": "Mermaid Integration", "status": "Open", "priority": "Medium", "account_name": "Archistrator"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        item = AirtableActionItem.objects.get(airtable_id="recITEM1")
        self.assertIsNotNone(item.account)
        self.assertEqual(item.account.airtable_id, "recNEWACCT")
        self.assertEqual(resp.data["account_name"], "Archistrator")

    @patch("airtable_sync.write_back.push_action_item_create", return_value="recITEM2")
    def test_create_with_unknown_account_name_is_rejected_not_saved_unlinked(self, push):
        resp = self.client.post(
            "/api/v1/airtable/action-items/",
            {"task": "X", "status": "Open", "priority": "Medium", "account_name": "Nonexistent Co"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Nonexistent Co", resp.data["error"])
        push.assert_not_called()
        self.assertFalse(AirtableActionItem.objects.filter(task="X").exists())

    @patch("airtable_sync.views.get_table")
    def test_reassign_with_null_pk_and_name_links_unmirrored_account(self, mock_get_table):
        """The modal sends `account: null` for an account with no mirror — that is a
        name-only link, not a clear."""
        mock_get_table.return_value = MagicMock()
        item = AirtableActionItem.objects.create(airtable_id="recORPHAN", task="Mermaid Integration")
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/",
            {"account": None, "account_name": "Archistrator"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        self.assertEqual(item.account.airtable_id, "recNEWACCT")
        self.assertEqual(resp.data["account_name"], "Archistrator")

    @patch("airtable_sync.views.get_table")
    def test_reassign_to_unknown_account_returns_400(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        acct = AirtableAccount.objects.create(airtable_id="recOLD", name="Old Co")
        item = AirtableActionItem.objects.create(airtable_id="recKEEP", task="T", account=acct)
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/",
            {"account": 99999, "account_name": "Nonexistent Co"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.account_id, acct.pk)

    @patch("airtable_sync.views.get_table")
    def test_clearing_the_account_still_works(self, mock_get_table):
        mock_get_table.return_value = MagicMock()
        acct = AirtableAccount.objects.create(airtable_id="recOLD2", name="Old Co")
        item = AirtableActionItem.objects.create(airtable_id="recCLR", task="T", account=acct)
        resp = self.client.patch(
            f"/api/v1/airtable/action-items/{item.airtable_id}/fields/",
            {"account": None, "account_name": None},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        item.refresh_from_db()
        self.assertIsNone(item.account)

    def test_ensure_mirror_is_idempotent_and_tracks_renames(self):
        from .account_mirror import ensure_airtable_account_mirror
        m1 = ensure_airtable_account_mirror(self.account)
        m2 = ensure_airtable_account_mirror(self.account)
        self.assertEqual(m1.pk, m2.pk)
        self.account.company_name = "Archistrator Inc"
        ensure_airtable_account_mirror(self.account)
        m1.refresh_from_db()
        self.assertEqual(m1.name, "Archistrator Inc")
        self.assertEqual(AirtableAccount.objects.filter(airtable_id="recNEWACCT").count(), 1)

    def test_ensure_mirror_skips_accounts_without_airtable_id(self):
        from accounts.models import Account
        from .account_mirror import ensure_airtable_account_mirror
        a = Account.objects.create(company_name="Local only", created_by=self.user)
        self.assertIsNone(ensure_airtable_account_mirror(a))
        self.assertFalse(AirtableAccount.objects.filter(name="Local only").exists())

    @patch("airtable_sync.write_back.push_account_create", return_value="recCREATED")
    def test_creating_an_account_creates_its_mirror(self, _push):
        resp = self.client.post("/api/v1/accounts/accounts/", {"company_name": "Brand New"}, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        mirror = AirtableAccount.objects.get(airtable_id="recCREATED")
        self.assertEqual(mirror.name, "Brand New")


class ActionItemDurationUnitsTests(TestCase):
    """Airtable's Time Spent / Estimated Time / Prep Time are `duration` fields, which
    store seconds — the same unit as the local columns. Converting on either side
    (the old `* 60` on pull, `// 60` on push) inflated or deflated every round trip."""

    @patch("airtable_sync.sync.get_table")
    def test_pull_stores_airtable_seconds_unchanged(self, mock_get_table):
        mock_table = MagicMock()
        mock_table.all.return_value = [{
            "id": "recDUR001",
            "fields": {"Task": "Units", "Time Spent": 5400, "Estimated Time": 3600, "Prep Time": 900},
        }]
        mock_get_table.return_value = mock_table

        from .sync import sync_action_items
        sync_action_items()

        item = AirtableActionItem.objects.get(airtable_id="recDUR001")
        self.assertEqual((item.time_spent, item.estimated_time, item.prep_time), (5400, 3600, 900))

    def test_push_sends_local_seconds_unchanged(self):
        from .write_back import _action_item_fields
        item = AirtableActionItem(
            airtable_id="recDUR002", task="Units", time_spent=5400, estimated_time=3600, prep_time=900,
        )
        fields = _action_item_fields(item)
        self.assertEqual(fields["Time Spent"], 5400)
        self.assertEqual(fields["Estimated Time"], 3600)
        self.assertEqual(fields["Prep Time"], 900)

    @patch("airtable_sync.sync.get_table")
    def test_round_trip_is_stable(self, mock_get_table):
        from .write_back import _action_item_fields
        from .sync import sync_action_items
        pushed = _action_item_fields(AirtableActionItem(airtable_id="recDUR003", task="RT", time_spent=1234))
        mock_table = MagicMock()
        mock_table.all.return_value = [{"id": "recDUR003", "fields": pushed}]
        mock_get_table.return_value = mock_table
        sync_action_items()
        self.assertEqual(AirtableActionItem.objects.get(airtable_id="recDUR003").time_spent, 1234)


class RepairActionItemDurationsCommandTests(TestCase):
    def setUp(self):
        self.big = AirtableActionItem.objects.create(airtable_id="recBIG", task="Inflated", time_spent=6314400)
        self.ok = AirtableActionItem.objects.create(airtable_id="recOK", task="Fine", time_spent=1380)
        self.table = MagicMock()
        self.table.all.return_value = [
            {"id": "recBIG", "fields": {"Time Spent": 105240}},
            {"id": "recOK", "fields": {"Time Spent": 23}},
        ]

    def _run(self, *args):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        with patch("airtable_sync.management.commands.repair_action_item_durations.get_table",
                   return_value=self.table):
            call_command("repair_action_item_durations", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_writes_nothing(self):
        out = self._run("--set", "recBIG=900")
        self.assertIn("Dry run", out)
        self.big.refresh_from_db()
        self.assertEqual(self.big.time_spent, 6314400)
        self.table.update.assert_not_called()

    def test_commit_applies_override_and_pushes_seconds(self):
        self._run("--set", "recBIG=900", "--commit")
        self.big.refresh_from_db(); self.ok.refresh_from_db()
        self.assertEqual(self.big.time_spent, 900)
        self.assertEqual(self.ok.time_spent, 1380)  # local is authoritative
        pushed = {c.args[0]: c.args[1] for c in self.table.update.call_args_list}
        self.assertEqual(pushed["recBIG"]["Time Spent"], 900)
        self.assertEqual(pushed["recOK"]["Time Spent"], 1380)

    def test_already_consistent_items_are_not_pushed(self):
        self.table.all.return_value = [
            {"id": "recBIG", "fields": {"Time Spent": 6314400}},
            {"id": "recOK", "fields": {"Time Spent": 1380}},
        ]
        self._run("--commit")
        self.table.update.assert_not_called()

    def test_bad_override_is_rejected(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            self._run("--set", "recBIG=abc")
        with self.assertRaises(CommandError):
            self._run("--set", "recNOPE=10")


class LiveTrackingTimerTests(APITestCase):
    """Server-side Live Tracking: start/stop, the two totals, and the 15-minute block rule."""

    T0 = dt.datetime(2026, 10, 14, 16, 0, tzinfo=dt.timezone.utc)

    def setUp(self):
        cache.clear()
        self.user = make_user("tracker")
        self.client.force_authenticate(user=self.user)
        self.item = AirtableActionItem.objects.create(airtable_id="recTRACK1", task="Build widget", time_spent=600)
        self.get_table = patch("airtable_sync.airtable_client.get_table").start()
        self.addCleanup(patch.stopall)

    def _at(self, minutes):
        return self.T0 + dt.timedelta(minutes=minutes)

    def _call(self, action, minutes):
        with patch("airtable_sync.live_tracking.timezone.now", return_value=self._at(minutes)):
            return self.client.post(f"/api/v1/airtable/timers/{action}/", {"airtable_id": "recTRACK1"}, format="json")

    def _blocks(self):
        from scheduler.models import CalendarEvent
        return list(CalendarEvent.objects.filter(agentpm_airtable_id="recTRACK1", calendar_id="work_tracking")
                    .order_by("start_datetime"))

    def test_start_puts_a_block_on_the_calendar_immediately(self):
        resp = self._call("start", 0)
        self.assertEqual(resp.status_code, 201, resp.data)
        blocks = self._blocks()
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].start_datetime, self.T0)
        self.assertEqual(blocks[0].end_datetime, self._at(15))
        self.assertEqual(blocks[0].owner, self.user)

    def test_stop_adds_seconds_to_both_totals(self):
        self._call("start", 0)
        resp = self._call("stop", 7)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.item.refresh_from_db()
        self.assertEqual(self.item.tracked_time, 420)
        self.assertEqual(self.item.time_spent, 600 + 420)  # manual 600 preserved
        self.assertEqual(resp.data["item"]["tracked_time"], 420)

    def test_restart_under_15_minutes_reuses_the_block(self):
        # The agreed example: 9:00–9:05, then 9:40–9:48 → 13 min, one block 9:00–9:15.
        self._call("start", 0); self._call("stop", 5)
        self._call("start", 40); self._call("stop", 48)
        blocks = self._blocks()
        self.assertEqual(len(blocks), 1)
        self.assertEqual((blocks[0].start_datetime, blocks[0].end_datetime), (self.T0, self._at(15)))
        self.item.refresh_from_db()
        self.assertEqual(self.item.tracked_time, 13 * 60)

    def test_block_grows_in_quarter_hours_while_a_session_runs_past_15(self):
        self._call("start", 0); self._call("stop", 20)
        blocks = self._blocks()
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].end_datetime, self._at(30))

    def test_restart_after_exceeding_15_minutes_opens_a_new_block_at_the_new_start(self):
        self._call("start", 0); self._call("stop", 20)
        self._call("start", 60); self._call("stop", 65)
        blocks = self._blocks()
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[1].start_datetime, self._at(60))
        self.assertEqual(blocks[1].end_datetime, self._at(75))

    def test_exactly_15_minutes_is_not_exceeding(self):
        self._call("start", 0); self._call("stop", 15)
        self._call("start", 30); self._call("stop", 31)
        self.assertEqual(len(self._blocks()), 1)

    def test_start_is_idempotent_one_running_timer_per_user_item(self):
        a = self._call("start", 0).data["session"]["id"]
        b = self._call("start", 1).data["session"]["id"]
        self.assertEqual(a, b)
        self.assertEqual(len(self._blocks()), 1)

    def test_running_timers_are_listed_for_every_tab_and_device(self):
        self._call("start", 0)
        resp = self.client.get("/api/v1/airtable/timers/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([r["action_item"] for r in resp.data["results"]], ["recTRACK1"])
        self._call("stop", 3)
        self.assertEqual(self.client.get("/api/v1/airtable/timers/").data["results"], [])

    def test_stop_without_a_running_timer_is_a_conflict(self):
        self.assertEqual(self._call("stop", 1).status_code, 409)

    def test_cancel_logs_nothing_and_drops_a_fresh_block(self):
        self._call("start", 0)
        resp = self._call("cancel", 5)
        self.assertEqual(resp.status_code, 204)
        self.item.refresh_from_db()
        self.assertEqual((self.item.tracked_time, self.item.time_spent), (0, 600))
        self.assertEqual(self._blocks(), [])

    def test_two_users_tracking_the_same_item_both_count(self):
        other = make_user("teammate")
        self._call("start", 0)
        with patch("airtable_sync.live_tracking.timezone.now", return_value=self._at(0)):
            self.client.force_authenticate(user=other)
            self.client.post("/api/v1/airtable/timers/start/", {"airtable_id": "recTRACK1"}, format="json")
        with patch("airtable_sync.live_tracking.timezone.now", return_value=self._at(10)):
            self.client.post("/api/v1/airtable/timers/stop/", {"airtable_id": "recTRACK1"}, format="json")
        self.client.force_authenticate(user=self.user)
        self._call("stop", 4)
        self.item.refresh_from_db()
        self.assertEqual(self.item.tracked_time, 14 * 60)
        self.assertEqual(self.item.time_spent, 600 + 14 * 60)

    def test_stop_pushes_the_total_to_airtable_in_seconds(self):
        self._call("start", 0); self._call("stop", 2)
        self.get_table.return_value.update.assert_called_with("recTRACK1", {"Time Spent": 720})

    def test_another_users_assigned_item_is_denied(self):
        AirtableActionItem.objects.filter(pk=self.item.pk).update(assignee_airtable_id="usrSOMEONEELSE")
        self.assertEqual(self._call("start", 0).status_code, 403)

    def test_unauthenticated_is_rejected(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get("/api/v1/airtable/timers/").status_code, 401)

    def test_local_blank_ids_are_rejected(self):
        resp = self.client.post("/api/v1/airtable/timers/start/", {"airtable_id": "local-1"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_deleting_a_tracked_block_subtracts_only_its_tracked_seconds(self):
        self._call("start", 0); self._call("stop", 5)  # block shown as 15 min, 5 min tracked
        block = self._blocks()[0]
        resp = self.client.delete(f"/api/v1/scheduler/events/{block.pk}/")
        self.assertEqual(resp.status_code, 204)
        self.item.refresh_from_db()
        self.assertEqual((self.item.tracked_time, self.item.time_spent), (0, 600))

    def test_deleting_a_planned_block_subtracts_nothing(self):
        from scheduler.models import CalendarEvent
        planned = CalendarEvent.objects.create(
            owner=self.user, title="Build widget", calendar_id="work_tracking", agentpm_airtable_id="recTRACK1",
            start_datetime=self.T0, end_datetime=self._at(60),
        )
        self.client.delete(f"/api/v1/scheduler/events/{planned.pk}/")
        self.item.refresh_from_db()
        self.assertEqual(self.item.time_spent, 600)

    def test_deleting_the_block_of_a_running_timer_cancels_it(self):
        self._call("start", 0)
        self.client.delete(f"/api/v1/scheduler/events/{self._blocks()[0].pk}/")
        self.assertEqual(self.client.get("/api/v1/airtable/timers/").data["results"], [])
        self.item.refresh_from_db()
        self.assertEqual(self.item.time_spent, 600)



class AssignmentRuleTests(APITestCase):
    """Basic users assign to themselves or teammates on the item's account; PM/Admin anyone."""

    FIELDS = "/api/v1/airtable/action-items/{}/fields/"

    def setUp(self):
        cache.clear()
        from accounts.models import Account
        from team.models import TeamMember
        self.me = User.objects.create_user("asg_me", password="{PASSWORD}")
        self.me_m = TeamMember.objects.create(user=self.me, full_name="Me", email="asg_me@x.test")
        self.mate = User.objects.create_user("asg_mate", password="{PASSWORD}")
        self.mate_m = TeamMember.objects.create(user=self.mate, full_name="Mate", email="asg_mate@x.test")
        self.stranger = User.objects.create_user("asg_stranger", password="{PASSWORD}")
        self.stranger_m = TeamMember.objects.create(user=self.stranger, full_name="Stranger", email="asg_s@x.test")
        self.at = AirtableAccount.objects.create(airtable_id="recASG", name="Assign Co")
        Account.objects.create(company_name="Assign Co", airtable_id="recASG").team_members.add(self.me_m, self.mate_m)
        self.item = AirtableActionItem.objects.create(airtable_id="recASG1", account=self.at, task="T")
        self.client.force_authenticate(user=self.me)
        patcher = patch("airtable_sync.views.get_table", return_value=MagicMock())
        patcher.start(); self.addCleanup(patcher.stop)

    def _assign(self, member):
        return self.client.patch(self.FIELDS.format("recASG1"),
                                 {"assignee_airtable_id": str(member.pk), "assignee_name": member.full_name},
                                 format="json")

    def test_basic_can_assign_a_teammate_on_the_account(self):
        self.assertEqual(self._assign(self.mate_m).status_code, 200)

    def test_basic_can_assign_themselves(self):
        self.assertEqual(self._assign(self.me_m).status_code, 200)

    def test_basic_cannot_assign_someone_off_the_account(self):
        self.assertEqual(self._assign(self.stranger_m).status_code, 403)
        self.item.refresh_from_db()
        self.assertEqual(self.item.assignee_airtable_id, "")

    def test_pm_can_assign_anyone(self):
        from team.models import UserProfile
        UserProfile.objects.update_or_create(user=self.me, defaults={"access_level": "pm"})
        self.assertEqual(self._assign(self.stranger_m).status_code, 200)

    def test_viewset_patch_applies_the_same_rule(self):
        resp = self.client.patch(f"/api/v1/airtable/action-items/{self.item.pk}/",
                                 {"assignee_airtable_id": str(self.stranger_m.pk)}, format="json")
        self.assertEqual(resp.status_code, 400)
        resp = self.client.patch(f"/api/v1/airtable/action-items/{self.item.pk}/",
                                 {"assignee_airtable_id": str(self.mate_m.pk)}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)


# Airtable's Action Items "Status" / "Priority" are single-select fields and the sync
# token cannot create new options, so any value we send that is not already an option
# is rejected with INVALID_MULTIPLE_CHOICE_OPTIONS and the whole write fails. These are
# the options the base actually has (read from the metadata API, 2026-10-16).
AIRTABLE_STATUS_OPTIONS = {"Not Started", "In Progress", "Blocked", "Ready", "Completed", "Backlogged"}
AIRTABLE_PRIORITY_OPTIONS = {"Low", "Medium", "High", "Urgent"}


class ActionItemSelectOptionMappingTests(TestCase):
    """Every status/priority the app can hold must map to an option Airtable has."""

    def _fields(self, **kw):
        from .write_back import _action_item_fields
        return _action_item_fields(AirtableActionItem(airtable_id="x", task="t", **kw))

    def test_every_app_status_maps_to_an_existing_airtable_option(self):
        for status in ("Open", "In Progress", "Done", "Blocked", "Backlogged"):
            with self.subTest(status=status):
                self.assertIn(self._fields(status=status)["Status"], AIRTABLE_STATUS_OPTIONS)

    def test_done_is_written_as_completed(self):
        self.assertEqual(self._fields(status="Done")["Status"], "Completed")

    def test_every_app_priority_maps_to_an_existing_airtable_option(self):
        for priority in ("Critical", "High", "Medium", "Low"):
            with self.subTest(priority=priority):
                self.assertIn(self._fields(priority=priority)["Priority"], AIRTABLE_PRIORITY_OPTIONS)

    def test_status_round_trips_through_the_pull_sync_map(self):
        # What we push must come back as the status we started with (Backlogged is
        # many-to-one on the way out, so it is excluded from the round trip).
        from .sync import _AT_TO_STATUS
        for status in ("Open", "In Progress", "Done", "Blocked"):
            with self.subTest(status=status):
                self.assertEqual(_AT_TO_STATUS[self._fields(status=status)["Status"]], status)


class RecurringEventAccountLinkTests(APITestCase):
    """Linking one instance of a recurring meeting can reach the rest of the series, but only
    when the user switched "update subsequent recurring" / "update historical" on."""

    SERIES = "abc123def"

    def setUp(self):
        from scheduler.models import CalendarEvent
        cache.clear()
        self.user = User.objects.create_user(username="seriesuser", password="{PASSWORD}")
        self.other = User.objects.create_user(username="seriesother", password="{PASSWORD}")
        self.client.force_authenticate(user=self.user)
        self.acme = AirtableAccount.objects.create(airtable_id="recSERIESACME", name="Acme Corp")
        self.beta = AirtableAccount.objects.create(airtable_id="recSERIESBETA", name="Beta Inc")
        now = timezone.now()
        self.uids = {}
        for label, days in (("past2", -14), ("past1", -7), ("this", 0), ("next1", 7), ("next2", 14)):
            uid = f"{self.SERIES}_{(now + dt.timedelta(days=days)).strftime('%Y%m%d')}"
            self.uids[label] = uid
            CalendarEvent.objects.create(
                owner=self.user, google_event_id=uid, title="Weekly sync",
                start_datetime=now + dt.timedelta(days=days),
                end_datetime=now + dt.timedelta(days=days, hours=1),
            )
        # Another user's copy of the same series must never be touched.
        CalendarEvent.objects.create(
            owner=self.other, google_event_id=f"{self.SERIES}_20200101", title="Weekly sync",
            start_datetime=now - dt.timedelta(days=2000), end_datetime=now - dt.timedelta(days=2000, hours=-1),
        )

    def _link(self, label="this", **flags):
        return self.client.post(
            "/api/v1/airtable/categorize/",
            {"event_uid": self.uids[label], "account_id": self.acme.id, "account_name": "Acme Corp", **flags},
            format="json",
        )

    def _linked(self, label):
        return CalendarEventAccountLink.objects.filter(
            calendar_event_uid=self.uids[label], account=self.acme
        ).exists()

    def test_both_off_by_default_links_only_the_one_event(self):
        resp = self._link()
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("series_updated", resp.json())
        self.assertEqual(
            [l for l in self.uids if self._linked(l)], ["this"],
        )

    def test_subsequent_links_later_instances_only(self):
        resp = self._link(update_subsequent=True)
        self.assertEqual(resp.json()["series_updated"]["subsequent"], 2)
        self.assertEqual(sorted(l for l in self.uids if self._linked(l)), ["next1", "next2", "this"])

    def test_historical_links_earlier_instances_only(self):
        resp = self._link(update_historical=True)
        self.assertEqual(resp.json()["series_updated"]["historical"], 2)
        self.assertEqual(sorted(l for l in self.uids if self._linked(l)), ["past1", "past2", "this"])

    def test_never_touches_another_users_copy(self):
        self._link(update_subsequent=True, update_historical=True)
        self.assertFalse(CalendarEventAccountLink.objects.filter(
            calendar_event_uid=f"{self.SERIES}_20200101").exists())

    def test_a_non_recurring_event_is_unaffected_by_the_options(self):
        resp = self.client.post(
            "/api/v1/airtable/categorize/",
            {"event_uid": "plain-event-1", "account_id": self.acme.id, "account_name": "Acme Corp",
             "update_subsequent": True, "update_historical": True},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["series_updated"]["uids"], [])
        self.assertEqual(CalendarEventAccountLink.objects.count(), 1)

    def test_subsequent_also_covers_instances_that_sync_later(self):
        self._link(update_subsequent=True)
        future = f"{self.SERIES}_{(timezone.now() + dt.timedelta(days=60)).strftime('%Y%m%d')}"
        resp = self.client.post("/api/v1/airtable/event-links/batch/", {"event_uids": [future]}, format="json")
        self.assertEqual(resp.json()[future]["account_name"], "Acme Corp")
        # ...and an earlier unsynced instance does not inherit it.
        earlier = f"{self.SERIES}_20100101"
        resp = self.client.post("/api/v1/airtable/event-links/batch/", {"event_uids": [earlier]}, format="json")
        self.assertFalse(resp.json()[earlier]["linked"])

    def test_without_the_option_a_future_instance_stays_unlinked(self):
        self._link()
        future = f"{self.SERIES}_{(timezone.now() + dt.timedelta(days=60)).strftime('%Y%m%d')}"
        resp = self.client.post("/api/v1/airtable/event-links/batch/", {"event_uids": [future]}, format="json")
        self.assertFalse(resp.json()[future]["linked"])

    def test_relinking_with_the_option_off_stops_inheritance(self):
        self._link(update_subsequent=True)
        self._link()  # same event again, option now off
        future = f"{self.SERIES}_{(timezone.now() + dt.timedelta(days=60)).strftime('%Y%m%d')}"
        resp = self.client.post("/api/v1/airtable/event-links/batch/", {"event_uids": [future]}, format="json")
        self.assertFalse(resp.json()[future]["linked"])

    def test_a_later_rule_wins_over_an_earlier_one(self):
        self._link(update_subsequent=True)
        self.client.post(
            "/api/v1/airtable/categorize/",
            {"event_uid": self.uids["next1"], "account_id": self.beta.id, "account_name": "Beta Inc",
             "update_subsequent": True},
            format="json",
        )
        future = f"{self.SERIES}_{(timezone.now() + dt.timedelta(days=60)).strftime('%Y%m%d')}"
        resp = self.client.post("/api/v1/airtable/event-links/batch/", {"event_uids": [future]}, format="json")
        self.assertEqual(resp.json()[future]["account_name"], "Beta Inc")

    def test_unauthenticated_is_refused(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self._link(update_subsequent=True).status_code, 401)

    def test_numeric_event_key_resolves_to_the_series(self):
        from scheduler.models import CalendarEvent
        pk = CalendarEvent.objects.get(owner=self.user, google_event_id=self.uids["this"]).pk
        resp = self.client.post(
            "/api/v1/airtable/categorize/",
            {"event_uid": str(pk), "account_id": self.acme.id, "account_name": "Acme Corp",
             "update_historical": True},
            format="json",
        )
        self.assertEqual(resp.json()["series_updated"]["historical"], 2)


class MeetingNotesScanHonoursCalendarLinksTests(TestCase):
    """The scoped notes scan found events only through the unpopulated CalendarEvent.account FK,
    so a series linked on the calendar page was invisible to it."""

    def test_an_event_linked_on_the_calendar_page_is_a_scoped_candidate(self):
        from integrations.meeting_notes import candidate_events
        from scheduler.models import CalendarEvent
        user = User.objects.create_user(username="notesscanuser", password="{PASSWORD}")
        acct = AirtableAccount.objects.create(airtable_id="recNOTESSCAN", name="Notes Scan Co")
        now = timezone.now()
        linked = CalendarEvent.objects.create(
            owner=user, google_event_id="zzz999_20200101", title="Totally unrelated title",
            start_datetime=now - dt.timedelta(days=3), end_datetime=now - dt.timedelta(days=3, hours=-1))
        CalendarEvent.objects.create(
            owner=user, google_event_id="zzz999_20200108", title="Other unrelated title",
            start_datetime=now - dt.timedelta(days=2), end_datetime=now - dt.timedelta(days=2, hours=-1))
        CalendarEventAccountLink.objects.create(
            calendar_event_uid="zzz999_20200101", account=acct, match_method="series")
        self.assertEqual(
            list(candidate_events(user, 30, account=str(acct.pk))), [linked])
        self.assertEqual(list(candidate_events(user, 30, account_name="Notes Scan Co")), [linked])


class AddDependencyPrivateItemTests(AirtableActionItemVisibilityTests):
    """add-dependency must not reveal or link another user's private Admin item."""

    def test_cannot_wait_on_someone_elses_private_admin_item(self):
        self.client.force_authenticate(self.alice)
        r = self.client.post(
            f"/api/v1/airtable/action-items/{self.acme_item.pk}/add-dependency/",
            {"waiting_on_id": self.admin_bob.pk}, format="json",
        )
        self.assertEqual(r.status_code, 404)
        self.assertNotIn(self.admin_bob.task, r.content.decode())
        self.assertFalse(self.acme_item.waiting_on_deps.exists())

    def test_can_wait_on_a_visible_item(self):
        self.client.force_authenticate(self.alice)
        r = self.client.post(
            f"/api/v1/airtable/action-items/{self.acme_item.pk}/add-dependency/",
            {"waiting_on_id": self.admin_alice.pk}, format="json",
        )
        self.assertEqual(r.status_code, 200)


class CategorizeAccountIdSpaceTests(APITestCase):
    """POST /airtable/categorize/ reads `account_id` as an AirtableAccount pk, but the calendar's
    picker mixes AirtableAccount and Django Account ids. A bare id must never decide the account
    when the name says otherwise, and an account that exists nowhere must be refused, not saved
    as "no account" (which would also wipe an existing link)."""

    URL = "/api/v1/airtable/categorize/"

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="catspaceuser", password="{PASSWORD}")
        self.client.force_authenticate(user=self.user)
        self.goodinside = AirtableAccount.objects.create(airtable_id="recGOODI", name="GoodInside")
        self.admin_row = AirtableAccount.objects.create(airtable_id="recADMINC", name="ADMIN")
        self.acme = AirtableAccount.objects.create(airtable_id="recACMEC", name="Acme Corp")

    def _post(self, **body):
        return self.client.post(self.URL, {"event_uid": "evt-space-1", **body}, format="json")

    def _link(self):
        return CalendarEventAccountLink.objects.filter(calendar_event_uid="evt-space-1").first()

    def test_a_colliding_django_id_with_the_right_name_files_under_the_name(self):
        # Django Account 18 is "Admin"; AirtableAccount <goodinside.pk> is GoodInside. Same number.
        with self.assertLogs("airtable_sync.account_mirror", level="WARNING") as logs:
            resp = self._post(account_id=self.goodinside.pk, account_name="Admin")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._link().account_id, self.admin_row.pk)
        self.assertEqual(resp.json()["account"]["name"], "Admin")
        self.assertTrue(any("mismatch" in m for m in logs.output))

    def test_a_name_alone_files_the_account(self):
        resp = self._post(account_id=None, account_name="Acme Corp")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._link().account_id, self.acme.pk)

    def test_a_matching_id_and_name_is_accepted(self):
        resp = self._post(account_id=self.acme.pk, account_name="acme corp")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._link().account_id, self.acme.pk)

    def test_an_id_alone_still_resolves(self):
        resp = self._post(account_id=self.acme.pk)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._link().account_id, self.acme.pk)

    def test_a_nonexistent_id_with_no_name_is_refused_and_saves_nothing(self):
        resp = self._post(account_id=999999)
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("999999", resp.content.decode())
        self.assertIsNone(self._link())

    def test_a_nonexistent_id_and_unknown_name_is_refused_and_does_not_wipe_an_existing_link(self):
        CalendarEventAccountLink.objects.create(
            calendar_event_uid="evt-space-1", account=self.acme, match_method="manual",
        )
        resp = self._post(account_id=999999, account_name="No Such Company")
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("No Such Company", resp.content.decode())
        self.assertEqual(self._link().account_id, self.acme.pk)

    def test_a_name_that_matches_nothing_is_refused_not_saved_as_no_account(self):
        resp = self._post(account_name="No Such Company")
        self.assertEqual(resp.status_code, 400)
        self.assertIsNone(self._link())

    def test_an_unlink_and_a_plain_category_still_work(self):
        CalendarEventAccountLink.objects.create(
            calendar_event_uid="evt-space-1", account=self.acme, match_method="manual",
        )
        resp = self._post(account_id=None)
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(self._link().account_id)
        resp = self._post(account_id=None, categorization="Internal")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._link().categorization, "Internal")

    def test_unauthenticated_is_refused(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self._post(account_name="Acme Corp").status_code, 401)
