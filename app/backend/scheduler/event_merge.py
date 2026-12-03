"""Merge the plain-id row of a Google event that later became recurring into its instance row.

Cause (2026-11-18): an event first imported as a single event (id ``abc``) later became a
recurring series. The sync uses ``singleEvents=True``, so Google now returns the first occurrence
as ``abc_<YYYYMMDDTHHMMSSZ>``; the old ``abc`` row is left behind (the incremental sync never
removes rows by absence), so one occurrence exists twice -- sometimes with two meeting stubs.

The INSTANCE row is kept: it is the occurrence Google addresses and the sync updates. Everything
useful on the master row moves onto it, then the master row is deleted.

DB only. Nothing here calls Google, so nothing here can email anyone. AirtableMeeting rows are
never edited or deleted; a meeting stub left without an event is reported as an orphan.
"""

from __future__ import annotations

import datetime
import logging
import re
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction

logger = logging.getLogger(__name__)

_SUFFIX = re.compile(r"^\d{8}(T\d{6}Z)?$")
AGENTPM_OWNED = ("work_tracking", "reminders")


@dataclass
class MergeReport:
    merged: bool = False
    skip_reason: str = ""
    master_pk: int | None = None
    kept_pk: int | None = None
    moved: dict = field(default_factory=dict)       # what moved, by label -> count
    notes: list = field(default_factory=list)        # conflicts / decisions worth reading
    kept_link: str = ""
    dropped_link: str = ""
    orphan_meeting: str = ""                          # AirtableMeeting.airtable_id left without an event


def _minute(dt):
    return dt.replace(second=0, microsecond=0) if dt else None


def check_pair(master, instance) -> str:
    """Why this pair must not be merged, or "" when it is a verified pair."""
    if master.pk == instance.pk:
        return "same_row"
    if master.owner_id != instance.owner_id:
        return "different_owner"
    mg, ig = master.google_event_id or "", instance.google_event_id or ""
    if not mg or not ig:
        return "blank_google_id"
    if mg.startswith("claiming:") or ig.startswith("claiming:"):
        return "claiming_row"
    if master.calendar_id in AGENTPM_OWNED or instance.calendar_id in AGENTPM_OWNED:
        return "agentpm_owned_calendar"
    if not (ig.startswith(mg + "_") and _SUFFIX.match(ig[len(mg) + 1:])):
        return "not_an_instance_of_master"
    if _minute(master.start_datetime) != _minute(instance.start_datetime):
        return "different_start"
    return ""


def _has_substance(meeting_id: str, event) -> bool:
    from airtable_sync.models import AirtableMeeting
    from scheduler.models import MeetingNote

    m = AirtableMeeting.objects.filter(airtable_id=meeting_id).first()
    if m and (m.gong_notes.strip() or m.zoom_notes.strip() or m.expected_topics.strip()):
        return True
    return MeetingNote.objects.filter(event=event).exists()


def _choose_link(master, kept):
    """(winner, loser) of two differing agentpm_airtable_id values."""
    k_sub = _has_substance(kept.agentpm_airtable_id, kept)
    m_sub = _has_substance(master.agentpm_airtable_id, master)
    if k_sub and not m_sub:
        return kept.agentpm_airtable_id, master.agentpm_airtable_id
    if m_sub and not k_sub:
        return master.agentpm_airtable_id, kept.agentpm_airtable_id
    older, newer = (master, kept) if master.created_at <= kept.created_at else (kept, master)
    return older.agentpm_airtable_id, newer.agentpm_airtable_id


def _repoint_fk_children(master, kept, report):
    from scheduler.models import CalendarEvent

    for rel in CalendarEvent._meta.related_objects:
        if not (rel.one_to_many or rel.one_to_one):
            continue
        model, fname = rel.related_model, rel.field.name
        if model is CalendarEvent:
            continue
        label = f"{model.__name__}.{fname}"
        for child in model.objects.filter(**{fname: master}):
            try:
                with transaction.atomic():
                    model.objects.filter(pk=child.pk).update(**{fname: kept})
            except IntegrityError:
                report.notes.append(f"{label} #{child.pk} not moved (would collide); left on the removed row")
                continue
            report.moved[label] = report.moved.get(label, 0) + 1


def _repoint_generic(master, kept, report):
    from comments.models import Comment
    from sensitive.models import SensitiveMark

    n = Comment.objects.filter(resource_type="calendar_event", resource_id=master.pk).update(resource_id=kept.pk)
    if n:
        report.moved["Comment"] = n
    moved = 0
    for mark in SensitiveMark.objects.filter(resource_type="calendar_event", resource_id=str(master.pk)):
        try:
            with transaction.atomic():
                SensitiveMark.objects.filter(pk=mark.pk).update(resource_id=str(kept.pk))
            moved += 1
        except IntegrityError:
            mark.delete()  # the kept row already hides this exact text
            report.notes.append(f"SensitiveMark #{mark.pk} duplicated one already on the kept row; dropped")
    if moved:
        report.moved["SensitiveMark"] = moved

    # Reminders that link to the event by pk.
    from scheduler.models import Reminder

    n = 0
    for r in Reminder.objects.filter(created_by=master.owner).only("pk", "links", "resource_type", "resource_id"):
        changed, links = False, []
        for link in (r.links or []):
            if (isinstance(link, dict) and link.get("resource_type") == "calendar_event"
                    and str(link.get("resource_id")) == str(master.pk)):
                link = {**link, "resource_id": kept.pk}
                changed = True
            links.append(link)
        upd = {}
        if changed:
            upd["links"] = links
        if r.resource_type == "calendar_event" and r.resource_id == master.pk:
            upd["resource_id"] = kept.pk
        if upd:
            Reminder.objects.filter(pk=r.pk).update(**upd)
            n += 1
    if n:
        report.moved["Reminder.links"] = n


def _move_event_link(master, kept, report):
    from airtable_sync.models import CalendarEventAccountLink as L

    m = L.objects.filter(calendar_event_uid=master.google_event_id).first()
    if m is None:
        return
    if L.objects.filter(calendar_event_uid=kept.google_event_id).exists():
        report.notes.append(f"account link for {master.google_event_id} kept on the old id (instance already has one)")
        return
    L.objects.filter(pk=m.pk).update(calendar_event_uid=kept.google_event_id)
    report.moved["CalendarEventAccountLink"] = 1


def merge_master_into_instance(master, instance, *, dry_run: bool = False) -> MergeReport:
    """Keep `instance`, move everything useful from `master` onto it, delete `master`.

    With ``dry_run`` nothing is written; the report says what would happen.
    """
    from scheduler.models import CalendarEvent

    report = MergeReport(master_pk=getattr(master, "pk", None), kept_pk=getattr(instance, "pk", None))
    try:
        master = CalendarEvent.objects.get(pk=master.pk)
        kept = CalendarEvent.objects.get(pk=instance.pk)
    except CalendarEvent.DoesNotExist:
        report.skip_reason = "row_missing"
        return report
    reason = check_pair(master, kept)
    if reason:
        report.skip_reason = reason
        return report

    with transaction.atomic():
        sid = transaction.savepoint()
        upd = {}
        # Scalar state: only where the kept row has none.
        if kept.account_id is None and master.account_id:
            upd["account_id"] = master.account_id
        if kept.project_id is None and master.project_id:
            upd["project_id"] = master.project_id
        if kept.reminder_id is None and master.reminder_id:
            upd["reminder_id"] = master.reminder_id
        if master.attended is not None and master.attended != kept.attended:
            if kept.attended is not None:
                report.notes.append(
                    f"attended differs (kept {kept.attended}, master {master.attended}); master's wins")
            upd["attended"] = master.attended
        if master.invite_sent and not kept.invite_sent:
            upd["invite_sent"] = True
        emails = list(kept.invited_emails or [])
        for e in master.invited_emails or []:
            if e not in emails:
                emails.append(e)
        if emails != list(kept.invited_emails or []):
            upd["invited_emails"] = emails
        if master.invite_sent_at and (kept.invite_sent_at is None or master.invite_sent_at < kept.invite_sent_at):
            upd["invite_sent_at"] = master.invite_sent_at
        refs = list(kept.references or [])
        for r in master.references or []:
            if r not in refs:
                refs.append(r)
        if refs != list(kept.references or []):
            upd["references"] = refs
        arts = list(kept.artifact_ids or [])
        for a in master.artifact_ids or []:
            if a not in arts:
                arts.append(a)
        if arts != list(kept.artifact_ids or []):
            upd["artifact_ids"] = arts

        # Meeting link.
        mlink, klink = master.agentpm_airtable_id, kept.agentpm_airtable_id
        final = klink
        if mlink and not klink:
            final = mlink
        elif mlink and klink and mlink != klink:
            final, lost = _choose_link(master, kept)
            report.kept_link, report.dropped_link = final, lost
            report.orphan_meeting = lost
        elif klink:
            report.kept_link = klink
        if final != klink:
            upd["agentpm_airtable_id"] = final
        if mlink and not klink:
            report.kept_link = mlink

        report.moved["scalar_fields"] = len(upd)
        if dry_run:
            transaction.savepoint_rollback(sid)
            # Count what would move, without moving it.
            for rel in CalendarEvent._meta.related_objects:
                if (rel.one_to_many or rel.one_to_one) and rel.related_model is not CalendarEvent:
                    n = rel.related_model.objects.filter(**{rel.field.name: master}).count()
                    if n:
                        report.moved[f"{rel.related_model.__name__}.{rel.field.name}"] = n
            from comments.models import Comment
            from sensitive.models import SensitiveMark

            n = Comment.objects.filter(resource_type="calendar_event", resource_id=master.pk).count()
            if n:
                report.moved["Comment"] = n
            n = SensitiveMark.objects.filter(resource_type="calendar_event", resource_id=str(master.pk)).count()
            if n:
                report.moved["SensitiveMark"] = n
            report.merged = False
            return report

        _repoint_fk_children(master, kept, report)
        _repoint_generic(master, kept, report)
        _move_event_link(master, kept, report)
        if upd:
            # .update(): a merge is not a local edit and must not bump updated_at (echo-loop guard).
            CalendarEvent.objects.filter(pk=kept.pk).update(**upd)
        CalendarEvent.objects.filter(pk=master.pk).delete()
        report.merged = True
    logger.info("Merged master calendar row %s into instance row %s", master.pk, kept.pk)
    return report
