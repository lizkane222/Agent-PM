"""The pull merges a plain-id row into its recurring instance instead of creating a twin."""

from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from integrations import views as integrations_views
from integrations.models import GoogleWriteLog, SyncState
from integrations.tests.test_incremental_sync import _Base
from scheduler.models import CalendarEvent, MeetingNote

MASTER = "mastr1"


class MasterMergeGuardTests(_Base):
    def setUp(self):
        super().setUp()
        SyncState.objects.create(user=self.user, provider="google", resource="calendar",
                                 sync_token="T", last_synced_at=timezone.now() - timedelta(minutes=5))
        self.start = (timezone.now() + timedelta(days=2)).replace(second=0, microsecond=0)

    def _inst(self, gid=None, start=None, recurring=MASTER):
        start = start or self.start
        gid = gid or f"{MASTER}_{start:%Y%m%dT%H%M%SZ}"
        item = {"id": gid, "summary": "Weekly", "status": "confirmed",
                "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": (start + timedelta(hours=1)).isoformat()}}
        if recurring:
            item["recurringEventId"] = recurring
        return item

    def _run(self, items):
        self.pages = [{"items": items, "nextSyncToken": "T2"}]
        return self.sync()

    def test_master_row_is_merged_and_no_google_call(self):
        m = self.event(MASTER, start=self.start, attended=False)
        # Not "edited since the last sync", so PHASE 1 (a separate, gateway-audited push) stays idle.
        CalendarEvent.objects.filter(pk=m.pk).update(updated_at=timezone.now() - timedelta(hours=1))
        MeetingNote.objects.create(event=m, text="n")
        res = self._run([self._inst()])
        rows = CalendarEvent.objects.filter(owner=self.user)
        self.assertEqual(rows.count(), 1)
        kept = rows.get()
        self.assertTrue(kept.google_event_id.startswith(MASTER + "_"))
        self.assertIs(kept.attended, False)
        self.assertEqual(MeetingNote.objects.get().event_id, kept.pk)
        self.assertEqual(res["created"], 1)
        self.assertEqual(GoogleWriteLog.objects.count(), 0)
        for name in ("insert", "patch", "update", "delete"):
            getattr(self.service.events.return_value, name).assert_not_called()

    def test_other_instance_start_is_not_merged(self):
        self.event(MASTER, start=self.start)
        self._run([self._inst(start=self.start + timedelta(days=7))])
        self.assertEqual(CalendarEvent.objects.filter(owner=self.user).count(), 2)

    def test_instance_without_master_row_just_imports(self):
        self._run([self._inst()])
        self.assertEqual(CalendarEvent.objects.filter(owner=self.user).count(), 1)

    def test_other_users_master_is_untouched(self):
        from django.contrib.auth import get_user_model
        other = get_user_model().objects.create_user("o2", password="x")
        CalendarEvent.objects.create(owner=other, google_event_id=MASTER, title="x",
                                     start_datetime=self.start, end_datetime=self.start + timedelta(hours=1))
        self._run([self._inst()])
        self.assertEqual(CalendarEvent.objects.filter(owner=other).count(), 1)
        self.assertEqual(CalendarEvent.objects.filter(owner=self.user).count(), 1)

    def test_merge_failure_is_non_fatal_and_leaves_both(self):
        self.event(MASTER, start=self.start)
        with patch("scheduler.event_merge.merge_master_into_instance", side_effect=RuntimeError("x")):
            res = self._run([self._inst()])
        self.assertEqual(res["created"], 1)
        self.assertEqual(CalendarEvent.objects.filter(owner=self.user).count(), 2)

    def test_pinned_updated_at_not_bumped_by_merge(self):
        self.event(MASTER, start=self.start)
        self._run([self._inst()])
        state = self.state()
        kept = CalendarEvent.objects.get(owner=self.user)
        self.assertLessEqual(kept.updated_at, state.last_synced_at)
