"""repair_misfiled_accounts: event links moved to the account the user chose (per the activity log);
artifacts and contacts reported, never moved. Dates are relative to now."""
from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from accounts.models import Account, AccountArtifact
from realtime.models import AgentActivityEvent
from scheduler.models import CalendarEvent

from .models import AirtableAccount, CalendarEventAccountLink

User = get_user_model()


def run(*args, **kw):
    out = StringIO()
    call_command("repair_misfiled_accounts", *args, stdout=out, **kw)
    return out.getvalue()


class Base(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.user = User.objects.create_user("lizk", password="x")
        self.other = User.objects.create_user("other", password="x")
        self.admin = AirtableAccount.objects.create(airtable_id="recADMIN", name="ADMIN")
        self.good = AirtableAccount.objects.create(airtable_id="recGOOD", name="GoodInside")
        self.acme = AirtableAccount.objects.create(airtable_id="recACME", name="Acme")

    def event(self, title="Slack", gid="g1", owner=None):
        s = self.now + timedelta(days=1)
        return CalendarEvent.objects.create(
            owner=owner or self.user, title=title, google_event_id=gid,
            start_datetime=s, end_datetime=s + timedelta(hours=1))

    def link(self, ev, account, *, method="manual", at=None, future=False, uid=None):
        l = CalendarEventAccountLink.objects.create(
            calendar_event_uid=uid or ev.google_event_id or str(ev.pk), account=account,
            categorization="Internal Meeting", match_method=method, apply_to_future=future)
        if at:
            CalendarEventAccountLink.objects.filter(pk=l.pk).update(updated_at=at)
        return l

    def log(self, name, ev, *, at=None, resource=True, user=None, title=None):
        a = AgentActivityEvent.objects.create(
            user=user or self.user, event_type="calendar",
            title=f'Account "{name}" linked to event "{title or ev.title}"',
            metadata={"resource": {"type": "calendar_event", "id": ev.pk}} if resource else {})
        if at:
            AgentActivityEvent.objects.filter(pk=a.pk).update(created_at=at)
        return a


class LinkRepairTests(Base):
    def misfiled(self):
        ev = self.event()
        t = self.now - timedelta(minutes=5)
        l = self.link(ev, self.good, at=t)
        self.log("Admin", ev, at=t + timedelta(milliseconds=80))
        return ev, l

    def test_dry_run_proposes_and_writes_nothing(self):
        ev, l = self.misfiled()
        before = AgentActivityEvent.objects.count()
        out = run("--kind", "links")
        self.assertIn("GoodInside  ->  ADMIN", out)
        l.refresh_from_db()
        self.assertEqual(l.account, self.good)
        self.assertEqual(AgentActivityEvent.objects.count(), before)

    def test_commit_moves_link_keeps_fields_and_audits(self):
        ev, l = self.misfiled()
        run("--kind", "links", "--commit")
        l.refresh_from_db()
        self.assertEqual(l.account, self.admin)
        self.assertEqual(l.categorization, "Internal Meeting")
        self.assertEqual(l.match_method, "manual")
        audit = AgentActivityEvent.objects.get(event_type="calendar.repaired")
        self.assertEqual(audit.metadata["old_account_id"], self.good.pk)
        self.assertEqual(audit.metadata["new_account_id"], self.admin.pk)
        self.assertEqual(audit.metadata["link_id"], l.pk)
        self.assertIn("moved from account GoodInside to ADMIN", audit.title)

    def test_idempotent(self):
        self.misfiled()
        run("--kind", "links", "--commit")
        n = AgentActivityEvent.objects.count()
        self.assertIn("(nothing to repair)", run("--kind", "links", "--commit"))
        self.assertEqual(AgentActivityEvent.objects.count(), n)

    def test_later_manual_relink_is_respected(self):
        ev = self.event()
        t = self.now - timedelta(hours=1)
        l = self.link(ev, self.acme, at=self.now - timedelta(minutes=1))  # re-linked after the log line
        self.log("Admin", ev, at=t)
        out = run("--kind", "links", "--commit")
        l.refresh_from_db()
        self.assertEqual(l.account, self.acme)
        self.assertIn("later re-link wins", out)

    def test_newest_activity_per_event_wins(self):
        ev = self.event()
        t = self.now - timedelta(minutes=5)
        l = self.link(ev, self.admin, at=t)
        self.log("Acme", ev, at=t - timedelta(seconds=3))
        self.log("Admin", ev, at=t + timedelta(milliseconds=50))
        self.assertIn("(nothing to repair)", run("--kind", "links", "--commit"))
        l.refresh_from_db()
        self.assertEqual(l.account, self.admin)

    def test_unresolvable_and_ambiguous_names_are_listed_not_moved(self):
        ev = self.event(gid="g2")
        l = self.link(ev, self.good, at=self.now - timedelta(minutes=5))
        self.log("Nonexistent Co", ev, at=self.now - timedelta(minutes=5))
        ev2 = self.event(title="Dup", gid="g3")
        l2 = self.link(ev2, self.good, at=self.now - timedelta(minutes=5))
        AirtableAccount.objects.create(airtable_id="recA1", name="Twin")
        AirtableAccount.objects.create(airtable_id="recA2", name="twin")
        self.log("Twin", ev2, at=self.now - timedelta(minutes=5))
        out = run("--kind", "links", "--commit", "--verbose")
        self.assertIn("no account named", out)
        self.assertIn("more than one Airtable account", out)
        l.refresh_from_db(); l2.refresh_from_db()
        self.assertEqual((l.account, l2.account), (self.good, self.good))

    def test_renamed_account_that_resolves_to_current_is_not_flagged(self):
        acct = Account.objects.create(company_name="Move Inc", airtable_id="recGOOD")
        ev = self.event()
        self.link(ev, self.good, at=self.now - timedelta(minutes=5))
        self.log("Move Inc", ev, at=self.now - timedelta(minutes=5))
        self.assertIn("(nothing to repair)", run("--kind", "links"))
        self.assertIn("(none)", run("--kind", "links"))
        self.assertTrue(acct.pk)

    def test_recurring_and_series_links_are_listed_not_moved(self):
        t = self.now - timedelta(minutes=5)
        inst = self.event(title="Weekly", gid="abc123_20261201T180000Z")
        l1 = self.link(inst, self.good, at=t)
        self.log("Admin", inst, at=t)
        flagged = self.event(title="Flagged", gid="zzz")
        l2 = self.link(flagged, self.good, at=t, future=True)
        self.log("Admin", flagged, at=t)
        out = run("--kind", "links", "--commit", "--verbose")
        l1.refresh_from_db(); l2.refresh_from_db()
        self.assertEqual((l1.account, l2.account), (self.good, self.good))
        self.assertEqual(out.count("recurring/series link"), 2)

    def test_event_owned_by_someone_else_is_not_trusted(self):
        ev = self.event(owner=self.other)
        l = self.link(ev, self.good, at=self.now - timedelta(minutes=5))
        self.log("Admin", ev, at=self.now - timedelta(minutes=5))  # logged by self.user
        run("--kind", "links", "--commit")
        l.refresh_from_db()
        self.assertEqual(l.account, self.good)

    def test_old_line_without_resource_id_matches_only_when_unambiguous(self):
        t = self.now - timedelta(minutes=5)
        ev = self.event(title="Slack & Email", gid="u1")
        l = self.link(ev, self.good, at=t)
        self.log("Admin", ev, at=t, resource=False)
        run("--kind", "links", "--commit")
        l.refresh_from_db()
        self.assertEqual(l.account, self.admin)
        # two events with the same title linked at the same moment: ambiguous, nothing moves
        e1, e2 = self.event(title="Dup", gid="d1"), self.event(title="Dup", gid="d2")
        l1, l2 = self.link(e1, self.good, at=t), self.link(e2, self.good, at=t)
        self.log("Admin", e1, at=t, resource=False)
        run("--kind", "links", "--commit")
        l1.refresh_from_db(); l2.refresh_from_db()
        self.assertEqual((l1.account, l2.account), (self.good, self.good))

    def test_username_scoping_and_unknown_user(self):
        self.misfiled()
        self.assertIn("(nothing to repair)", run("--kind", "links", "--username", "other"))
        self.assertIn("GoodInside  ->  ADMIN", run("--kind", "links", "--username", "lizk"))
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            run("--username", "nobody")

    def test_since_filters_old_activity(self):
        self.misfiled()
        future = (self.now + timedelta(days=1)).date().isoformat()
        self.assertIn("(nothing to repair)", run("--kind", "links", "--since", future))


class ArtifactAndContactTests(Base):
    def test_artifacts_are_reported_never_moved(self):
        a1 = Account.objects.create(company_name="Acme")
        a2 = Account.objects.create(company_name="Beta")
        art = AccountArtifact.objects.create(account=a2, uploaded_by=self.user, name="deck.pdf")
        AgentActivityEvent.objects.create(
            user=self.user, event_type="artifact.created", title="**Created** Artifact",
            detail="Acme — deck.pdf", metadata={"artifact_type": "file"})
        out = run("--kind", "artifacts", "--commit")
        art.refresh_from_db()
        self.assertEqual(art.account, a2)
        self.assertIn("needs a human".upper(), out)
        self.assertIn("artifact", out)
        self.assertIn("no evidence of intent", out)
        self.assertNotEqual(a1, a2)

    def test_artifact_matching_log_is_silent_and_contacts_say_no_evidence(self):
        a = Account.objects.create(company_name="Acme")
        AccountArtifact.objects.create(account=a, uploaded_by=self.user, name="x.pdf")
        AgentActivityEvent.objects.create(
            user=self.user, event_type="artifact.created", title="**Created** Artifact",
            detail="Acme — x.pdf", metadata={})
        out = run("--commit")
        self.assertIn("0 filed under a different account", out)
        self.assertIn("no evidence of the account", out)


class SafetyTests(Base):
    def test_command_makes_no_external_calls(self):
        import socket
        orig = socket.socket.connect
        socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))
        try:
            ev = self.event()
            self.link(ev, self.good, at=self.now - timedelta(minutes=5))
            self.log("Admin", ev, at=self.now - timedelta(minutes=5))
            run("--commit")
        finally:
            socket.socket.connect = orig
