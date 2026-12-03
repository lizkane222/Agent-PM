"""Merging the plain-id row of a Google event that became recurring into its instance row.

DB only: every test asserts nothing reaches Google (the gateway is patched and must stay unused).
"""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from airtable_sync.models import AirtableMeeting, CalendarEventAccountLink
from comments.models import Comment
from scheduler import event_merge
from scheduler.event_merge import check_pair, merge_master_into_instance
from scheduler.models import CalendarEvent, MeetingNote, Reminder
from sensitive.models import SensitiveMark

User = get_user_model()
MASTER = "abc123master"


class _Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("merger", password="x")
        self.start = (timezone.now() + timedelta(days=3)).replace(second=0, microsecond=0)
        self.gw = patch("integrations.google_calendar_gateway.write_event").start()
        self.gw2 = patch("integrations.google_calendar_gateway.delete_by_id").start()
        self.gw3 = patch("integrations.google_calendar_gateway.write_guestless").start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        for g in (self.gw, self.gw2, self.gw3):
            g.assert_not_called()

    def ev(self, gid, **kw):
        start = kw.pop("start", self.start)
        owner = kw.pop("owner", self.user)
        return CalendarEvent.objects.create(
            owner=owner, google_event_id=gid, title=kw.pop("title", "Weekly"),
            start_datetime=start, end_datetime=start + timedelta(hours=1), is_synced=True, **kw)

    def pair(self, **master_kw):
        m = self.ev(MASTER, **master_kw)
        i = self.ev(f"{MASTER}_{self.start:%Y%m%dT%H%M%SZ}")
        return m, i


class MergeMovesChildrenTests(_Base):
    def test_children_and_generic_references_move_to_the_kept_row(self):
        m, i = self.pair()
        MeetingNote.objects.create(event=m, text="n", html="<p>n</p>")
        Comment.objects.create(author=self.user, resource_type="calendar_event", resource_id=m.pk, content="hi")
        SensitiveMark.objects.create(resource_type="calendar_event", resource_id=str(m.pk),
                                     field="title", text="secret")
        rem = Reminder.objects.create(created_by=self.user, title="r", due_at=self.start,
                                      links=[{"resource_type": "calendar_event", "resource_id": m.pk,
                                              "resource_label": "Weekly"}])
        rep = merge_master_into_instance(m, i)
        self.assertTrue(rep.merged, rep)
        self.assertFalse(CalendarEvent.objects.filter(pk=m.pk).exists())
        self.assertEqual(MeetingNote.objects.get().event_id, i.pk)
        self.assertEqual(Comment.objects.get().resource_id, i.pk)
        self.assertEqual(SensitiveMark.objects.get().resource_id, str(i.pk))
        rem.refresh_from_db()
        self.assertEqual(rem.links[0]["resource_id"], i.pk)

    def test_duplicate_sensitive_mark_is_dropped_not_fatal(self):
        m, i = self.pair()
        for pk in (m.pk, i.pk):
            SensitiveMark.objects.create(resource_type="calendar_event", resource_id=str(pk),
                                         field="title", text="secret")
        self.assertTrue(merge_master_into_instance(m, i).merged)
        self.assertEqual(SensitiveMark.objects.count(), 1)

    def test_account_link_row_moves_to_the_instance_uid(self):
        m, i = self.pair()
        CalendarEventAccountLink.objects.create(calendar_event_uid=MASTER, categorization="Admin")
        merge_master_into_instance(m, i)
        self.assertEqual(CalendarEventAccountLink.objects.get().calendar_event_uid, i.google_event_id)


class ScalarStateTests(_Base):
    def test_attended_invite_account_project_fill(self):
        from accounts.models import Account
        acct = Account.objects.create(company_name="Acme")
        m, i = self.pair(attended=False, invite_sent=True, invited_emails=["a@x.com"], account=acct)
        CalendarEvent.objects.filter(pk=i.pk).update(invited_emails=["b@x.com"])
        merge_master_into_instance(m, i)
        i.refresh_from_db()
        self.assertIs(i.attended, False)
        self.assertTrue(i.invite_sent)
        self.assertEqual(sorted(i.invited_emails), ["a@x.com", "b@x.com"])
        self.assertEqual(i.account_id, acct.pk)

    def test_both_attended_differ_master_wins_and_reports(self):
        m, i = self.pair(attended=False)
        CalendarEvent.objects.filter(pk=i.pk).update(attended=True)
        rep = merge_master_into_instance(m, i)
        i.refresh_from_db()
        self.assertIs(i.attended, False)
        self.assertTrue(any("attended differs" in n for n in rep.notes))

    def test_kept_row_values_are_not_overwritten(self):
        from accounts.models import Account
        a1, a2 = Account.objects.create(company_name="A"), Account.objects.create(company_name="B")
        m, i = self.pair(account=a1)
        CalendarEvent.objects.filter(pk=i.pk).update(account=a2)
        merge_master_into_instance(m, i)
        i.refresh_from_db()
        self.assertEqual(i.account_id, a2.pk)

    def test_updated_at_is_not_bumped(self):
        m, i = self.pair(attended=True)
        old = timezone.now() - timedelta(hours=2)
        CalendarEvent.objects.filter(pk=i.pk).update(updated_at=old)
        merge_master_into_instance(m, i)
        i.refresh_from_db()
        self.assertEqual(i.updated_at, old)


class MeetingLinkTests(_Base):
    def _meetings(self, **notes):
        AirtableMeeting.objects.create(airtable_id="recM", name="M", **notes.get("master", {}))
        AirtableMeeting.objects.create(airtable_id="recK", name="K", **notes.get("kept", {}))

    def _pair(self):
        m, i = self.pair(agentpm_airtable_id="recM")
        CalendarEvent.objects.filter(pk=i.pk).update(agentpm_airtable_id="recK")
        return m, i

    def test_only_master_linked_moves_the_link(self):
        AirtableMeeting.objects.create(airtable_id="recM")
        m, i = self.pair(agentpm_airtable_id="recM")
        merge_master_into_instance(m, i)
        i.refresh_from_db()
        self.assertEqual(i.agentpm_airtable_id, "recM")

    def test_kept_link_with_notes_stays(self):
        self._meetings(kept={"gong_notes": "notes"})
        m, i = self._pair()
        rep = merge_master_into_instance(m, i)
        i.refresh_from_db()
        self.assertEqual(i.agentpm_airtable_id, "recK")
        self.assertEqual(rep.orphan_meeting, "recM")

    def test_master_link_with_notes_wins(self):
        self._meetings(master={"zoom_notes": "notes"})
        m, i = self._pair()
        rep = merge_master_into_instance(m, i)
        i.refresh_from_db()
        self.assertEqual(i.agentpm_airtable_id, "recM")
        self.assertEqual(rep.orphan_meeting, "recK")

    def test_neither_has_notes_keeps_the_older_link(self):
        self._meetings()
        m, i = self._pair()
        merge_master_into_instance(m, i)
        i.refresh_from_db()
        self.assertEqual(i.agentpm_airtable_id, "recM")  # master row is older

    def test_no_airtable_meeting_is_ever_deleted(self):
        self._meetings(master={"gong_notes": "x"})
        m, i = self._pair()
        merge_master_into_instance(m, i)
        self.assertEqual(AirtableMeeting.objects.count(), 2)


class RefusalTests(_Base):
    def test_different_owner(self):
        other = User.objects.create_user("other", password="x")
        m = self.ev(MASTER, owner=other)
        i = self.ev(f"{MASTER}_20261201T170000Z")
        self.assertEqual(merge_master_into_instance(m, i).skip_reason, "different_owner")
        self.assertTrue(CalendarEvent.objects.filter(pk=m.pk).exists())

    def test_different_start(self):
        m = self.ev(MASTER)
        i = self.ev(f"{MASTER}_20261201T170000Z", start=self.start + timedelta(days=7))
        self.assertEqual(merge_master_into_instance(m, i).skip_reason, "different_start")

    def test_bad_id_shape(self):
        m = self.ev(MASTER)
        for gid in (f"{MASTER}x_20261201T170000Z", f"{MASTER}_notadate", "other_20261201T170000Z"):
            i = self.ev(gid)
            self.assertEqual(check_pair(m, i), "not_an_instance_of_master")

    def test_work_tracking_and_claiming(self):
        m = self.ev(MASTER, calendar_id="work_tracking")
        i = self.ev(f"{MASTER}_20261201T170000Z")
        self.assertEqual(merge_master_into_instance(m, i).skip_reason, "agentpm_owned_calendar")
        m2 = self.ev("claiming:xyz")
        self.assertEqual(check_pair(m2, i), "claiming_row")
        self.assertEqual(check_pair(self.ev(""), i), "blank_google_id")

    def test_failure_rolls_back(self):
        m, i = self.pair(attended=True)
        MeetingNote.objects.create(event=m, text="n")
        with patch.object(event_merge, "_move_event_link", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                merge_master_into_instance(m, i)
        self.assertTrue(CalendarEvent.objects.filter(pk=m.pk).exists())
        self.assertEqual(MeetingNote.objects.get().event_id, m.pk)


class CommandTests(_Base):
    def run_cmd(self, *args):
        out = StringIO()
        call_command("merge_recurring_master_rows", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_writes_nothing_commit_merges_rerun_finds_nothing(self):
        m, i = self.pair()
        MeetingNote.objects.create(event=m, text="n")
        out = self.run_cmd()
        self.assertIn("would merge 1 pair", out)
        self.assertTrue(CalendarEvent.objects.filter(pk=m.pk).exists())
        self.assertEqual(MeetingNote.objects.get().event_id, m.pk)
        out = self.run_cmd("--commit")
        self.assertIn("merged 1 pair", out)
        self.assertFalse(CalendarEvent.objects.filter(pk=m.pk).exists())
        self.assertEqual(MeetingNote.objects.get().event_id, i.pk)
        self.assertIn("merged 0 pair", self.run_cmd("--commit"))

    def test_username_scoping(self):
        self.pair()
        User.objects.create_user("zed", password="x")
        self.assertIn("merged 0 pair", self.run_cmd("--commit", "--username", "zed"))
        self.assertEqual(CalendarEvent.objects.count(), 2)
        self.assertIn("merged 1 pair", self.run_cmd("--commit", "--username", "merger"))

    def test_real_series_and_different_start_instances_untouched(self):
        a = self.ev("series1_20261201T170000Z")
        b = self.ev("series1_20261208T170000Z", start=self.start + timedelta(days=7))
        m = self.ev(MASTER)
        far = self.ev(f"{MASTER}_20261215T170000Z", start=self.start + timedelta(days=14))
        self.assertIn("merged 0 pair", self.run_cmd("--commit"))
        self.assertEqual(CalendarEvent.objects.count(), 4)
