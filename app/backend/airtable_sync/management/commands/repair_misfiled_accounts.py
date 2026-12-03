"""Repair rows that were filed under the wrong account because of the two account id spaces.

Background (CLAUDE.md, 2026-11-18): the calendar used to send a list id from the wrong id space
(AirtableAccount pk vs Django Account pk), so an event link could land on an account whose pk merely
equalled that number (the per-user "Admin" workspace is Django Account 18; AirtableAccount 18 is
GoodInside).

The ONLY ground truth for what the user meant is the account NAME recorded in the activity log:

* Event links: the frontend logs ``Account "<name>" linked to event "<title>"`` (event_type
  ``calendar``) with the CalendarEvent id in ``metadata.resource`` - the name the user clicked.
  Those rows are repaired when the evidence is exact.
* Artifacts: ``artifact.created`` is written by the SERVER with the account the artifact was filed
  under, i.e. the already-misfiled account. It is not evidence of intent, so artifacts are REPORTED
  (when they have since been moved) and never repaired.
* Contacts: nothing is logged when a contact is created, so there is no evidence at all. Reported
  as such; nothing is repaired.

Dry run by default; ``--commit`` writes. DB only: no Airtable, Google or Twilio call. Nothing is
deleted. Rows that are not exact and unambiguous are listed as "needs a human" with the reason.
"""
import re
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from airtable_sync.models import AirtableAccount, CalendarEventAccountLink
from airtable_sync.series import parse_instance

LINK_TITLE_RE = re.compile(r'^Account "(?P<name>.*)" linked to event "(?P<title>.*)"$', re.DOTALL)
ARTIFACT_MATCH_WINDOW = timedelta(minutes=2)
LINK_MATCH_WINDOW = timedelta(minutes=2)
# The frontend writes the link, then logs it ~100 ms later. A link modified well after the log
# line was written again by somebody (a later re-link, a sync): that later action wins.
LATER_WRITE_GRACE = timedelta(seconds=10)

KINDS = ("links", "artifacts", "contacts")
AUDIT_LINK_TYPE = "calendar.repaired"


class Row:
    def __init__(self, kind, row_id, label, current, target, action, reason=""):
        self.kind, self.row_id, self.label = kind, row_id, label
        self.current, self.target, self.action, self.reason = current, target, action, reason


def resolve_account_by_name_readonly(name):
    """Name-only mirror of ``account_mirror._by_name`` that never writes.

    Returns ``(AirtableAccount | None, reason)``. ``reason`` is "" on success.
    """
    name = (name or "").strip()
    if not name:
        return None, "the log line has no account name"
    matches = list(AirtableAccount.objects.filter(name__iexact=name)[:2])
    if len(matches) > 1:
        return None, f'"{name}" matches more than one Airtable account'
    if matches:
        return matches[0], ""
    from accounts.models import Account

    django = list(Account.objects.filter(company_name__iexact=name, is_admin_account=False)
                  .exclude(airtable_id="")[:2])
    if len(django) > 1:
        return None, f'"{name}" matches more than one app account'
    if not django:
        return None, f'no account named "{name}" exists'
    mirror = AirtableAccount.objects.filter(airtable_id=django[0].airtable_id).first()
    if mirror is None:
        return None, f'"{name}" has no Airtable mirror row yet'
    return mirror, ""


def _uid_of(event):
    return event.google_event_id or str(event.pk)


def _is_series_link(link):
    return bool(link.apply_to_future or link.match_method == "series" or parse_instance(link.calendar_event_uid))


def collect_link_rows(users, since):
    from realtime.models import AgentActivityEvent
    from scheduler.models import CalendarEvent

    events = (AgentActivityEvent.objects.filter(event_type="calendar", title__startswith='Account "',
                                                title__contains="linked to event")
              .order_by("created_at", "id").select_related("user"))
    if users:
        events = events.filter(user__in=users)
    if since:
        events = events.filter(created_at__gte=since)

    newest = {}  # (user_id, uid) -> (activity, name, title)
    unattributed = 0
    for act in events:
        m = LINK_TITLE_RE.match(act.title or "")
        if not m:
            continue
        name, ev_title = m.group("name"), m.group("title").strip()
        resource = (act.metadata or {}).get("resource") or {}
        uid = None
        if resource.get("type") == "calendar_event" and resource.get("id") is not None:
            ev = CalendarEvent.objects.filter(pk=resource["id"], owner=act.user).first()
            if ev is not None:
                uid = _uid_of(ev)
        else:
            # Older rows: tie to a link by exact title + the link having been written at that moment.
            found = set()
            for ev in CalendarEvent.objects.filter(owner=act.user, title__iexact=ev_title):
                link = CalendarEventAccountLink.objects.filter(calendar_event_uid=_uid_of(ev)).first()
                if link and abs(link.updated_at - act.created_at) <= LINK_MATCH_WINDOW:
                    found.add(link.calendar_event_uid)
            if len(found) == 1:
                uid = found.pop()
        if uid is None:
            unattributed += 1
            continue
        newest[(act.user_id, uid)] = (act, name, ev_title)  # ascending order: last wins

    rows = []
    for (_, uid), (act, name, ev_title) in newest.items():
        link = CalendarEventAccountLink.objects.select_related("account").filter(calendar_event_uid=uid).first()
        if link is None:
            continue
        target, why = resolve_account_by_name_readonly(name)
        current = link.account.name if link.account_id else "(no account)"
        label = f'event "{ev_title}" [{uid[:24]}]'
        if target is not None and link.account_id == target.pk:
            continue  # agrees (this also absorbs name drift such as "Move Inc" vs "RDC (Move Inc)")
        if target is None:
            rows.append(Row("link", link.pk, label, current, name, "needs a human", why))
        elif _is_series_link(link):
            rows.append(Row("link", link.pk, label, current, target.name, "needs a human",
                            "recurring/series link: not repaired automatically"))
        elif link.updated_at > act.created_at + LATER_WRITE_GRACE:
            rows.append(Row("link", link.pk, label, current, target.name, "needs a human",
                            "the link was changed after the user chose this account (later re-link wins)"))
        else:
            row = Row("link", link.pk, label, current, target.name, "repair")
            row.link, row.target_obj, row.activity, row.user, row.ev_title = link, target, act, act.user, ev_title
            rows.append(row)
    return rows, unattributed


def collect_artifact_rows(users, since):
    from accounts.models import AccountArtifact
    from realtime.models import AgentActivityEvent

    events = AgentActivityEvent.objects.filter(event_type="artifact.created").order_by("created_at", "id")
    if users:
        events = events.filter(user__in=users)
    if since:
        events = events.filter(created_at__gte=since)
    rows, unmatched = [], 0
    for act in events.select_related("user"):
        prefix, sep, art_name = (act.detail or "").partition(" — ")
        if not sep:
            continue
        cands = list(AccountArtifact.objects.select_related("account").filter(
            uploaded_by=act.user, name=art_name,
            created_at__gte=act.created_at - ARTIFACT_MATCH_WINDOW,
            created_at__lte=act.created_at + ARTIFACT_MATCH_WINDOW)[:2])
        if len(cands) != 1:
            unmatched += 1
            continue
        art = cands[0]
        current = art.account.company_name if art.account_id else "unassigned"
        if current.strip().casefold() == prefix.strip().casefold():
            continue
        rows.append(Row(
            "artifact", art.pk, f'artifact "{art.name}"', current, prefix, "needs a human",
            "filed under a different account than at creation (moved since; may be deliberate). The "
            "creation log records where the server filed it, not where the user meant it, so there "
            "is no evidence of intent"))
    return rows, unmatched


class Command(BaseCommand):
    help = "Find (and with --commit, fix) event links filed under the wrong account. Dry run by default."

    def add_arguments(self, parser):
        parser.add_argument("--commit", action="store_true", help="Write changes (default: dry run)")
        parser.add_argument("--username", help="Only this user's activity")
        parser.add_argument("--since", help="Only activity on/after this date (YYYY-MM-DD or ISO datetime)")
        parser.add_argument("--kind", choices=KINDS + ("all",), default="all")
        parser.add_argument("--verbose", action="store_true",
                            help="List every needs-a-human row instead of grouping identical ones")

    def handle(self, *args, commit, username, since, kind, verbose=False, **options):
        users = None
        if username:
            user = get_user_model().objects.filter(username=username).first()
            if user is None:
                raise CommandError(f"No user named {username!r}")
            users = [user]
        since_dt = None
        if since:
            since_dt = parse_datetime(since)
            if since_dt is None:
                d = parse_date(since)
                if d is None:
                    raise CommandError("--since expects YYYY-MM-DD or an ISO datetime")
                since_dt = datetime(d.year, d.month, d.day)
            if timezone.is_naive(since_dt):
                since_dt = timezone.make_aware(since_dt)

        out = self.stdout
        out.write(("COMMIT" if commit else "DRY RUN (nothing is written; pass --commit)") + "\n")
        all_rows = []
        if kind in ("links", "all"):
            rows, unattributed = collect_link_rows(users, since_dt)
            all_rows += rows
            out.write(f"links: {len(rows)} disagree with the account the user chose; {unattributed} older "
                      "activity line(s) could not be tied to a link and are not listed.\n")
        if kind in ("artifacts", "all"):
            rows, unmatched = collect_artifact_rows(users, since_dt)
            all_rows += rows
            out.write(f"artifacts: {len(rows)} filed under a different account than at creation (report only, "
                      f"never repaired); {unmatched} creation line(s) matched no single artifact.\n")
        if kind in ("contacts", "all"):
            out.write("contacts: nothing is logged when a contact is created, so there is no evidence of the "
                      "account the user chose. Nothing repaired; check them by hand.\n")

        repairs = [r for r in all_rows if r.action == "repair"]
        human = [r for r in all_rows if r.action != "repair"]
        out.write("\nBEFORE -> AFTER\n")
        if not repairs:
            out.write("  (nothing to repair)\n")
        for r in repairs:
            out.write(f"  {r.kind} #{r.row_id}  {r.label}:  {r.current}  ->  {r.target}\n")
        out.write("\nNEEDS A HUMAN\n")
        if not human:
            out.write("  (none)\n")
        elif verbose:
            for r in human:
                out.write(f"  {r.kind} #{r.row_id}  {r.label}: now {r.current}, log says {r.target}. {r.reason}\n")
        else:
            groups = {}
            for r in human:
                groups.setdefault((r.kind, r.current, r.target, r.reason), []).append(r)
            for (k, cur, tgt, reason), rs in groups.items():
                ids = ", ".join(f"#{r.row_id}" for r in rs[:6]) + (", ..." if len(rs) > 6 else "")
                out.write(f"  {len(rs)} x {k} ({ids}): now {cur}, log says {tgt}. {reason}\n")

        if commit and repairs:
            from realtime.models import AgentActivityEvent

            with transaction.atomic():
                for r in repairs:
                    old = r.link.account
                    r.link.account = r.target_obj
                    r.link.save(update_fields=["account", "updated_at"])
                    AgentActivityEvent.objects.create(
                        user=r.user, event_type=AUDIT_LINK_TYPE,
                        title=f'Repaired: event "{r.ev_title}" moved from account '
                              f'{old.name if old else "(none)"} to {r.target_obj.name}',
                        detail="repair_misfiled_accounts",
                        metadata={
                            "repair": "repair_misfiled_accounts", "kind": "event_link", "link_id": r.row_id,
                            "old_account_id": old.pk if old else None, "new_account_id": r.target_obj.pk,
                            "evidence_activity_id": r.activity.pk,
                        })
            out.write(f"\nRepaired {len(repairs)} row(s).\n")
        elif repairs:
            out.write(f"\n{len(repairs)} row(s) would be repaired. Re-run with --commit.\n")
