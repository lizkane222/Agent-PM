"""Merge plain-id calendar rows into their recurring-instance twin.

An event first imported as a single event (id ``abc``) that later became recurring is returned by
the sync as ``abc_<date>``; the old ``abc`` row is left behind, so one occurrence exists twice.
This finds each verified pair (same owner, same start minute, instance id == master id + "_" +
date suffix) and merges the master into the instance with `scheduler.event_merge`.

DB only: nothing here calls Google. Dry run is the default::

    python manage.py merge_recurring_master_rows [--username NAME]
    python manage.py merge_recurring_master_rows --commit
"""

from __future__ import annotations

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Find (dry run) or merge (--commit) master/instance duplicate calendar rows."

    def add_arguments(self, parser):
        parser.add_argument("--commit", action="store_true", help="Write changes (default is a dry run).")
        parser.add_argument("--username", help="Only this user's events.")

    def _pairs(self, username):
        from scheduler.event_merge import check_pair
        from scheduler.models import CalendarEvent

        qs = CalendarEvent.objects.exclude(google_event_id="").exclude(google_event_id__startswith="claiming:")
        if username:
            qs = qs.filter(owner__username=username)
        by_key = {(e.owner_id, e.google_event_id): e for e in qs}
        pairs = []
        for (owner_id, gid), inst in sorted(by_key.items(), key=lambda kv: kv[1].pk):
            if "_" not in gid:
                continue
            master = by_key.get((owner_id, gid.rsplit("_", 1)[0]))
            if master is not None and not check_pair(master, inst):
                pairs.append((master, inst))
        return pairs

    def handle(self, *args, **opts):
        from scheduler.event_merge import merge_master_into_instance

        commit = opts["commit"]
        pairs = self._pairs(opts.get("username"))
        merged = skipped = 0
        orphans = []
        for master, inst in pairs:
            rep = merge_master_into_instance(master, inst, dry_run=not commit)
            self.stdout.write(
                f"{inst.owner.username}: {inst.title!r} at {inst.start_datetime:%Y-%m-%d %H:%M}Z\n"
                f"  keep #{inst.pk} ({inst.google_event_id})  remove #{master.pk} ({master.google_event_id})"
            )
            if rep.skip_reason:
                skipped += 1
                self.stdout.write(f"  SKIPPED: {rep.skip_reason}")
                continue
            self.stdout.write(f"  {'moved' if commit else 'would move'}: {rep.moved or 'nothing'}")
            if rep.kept_link or rep.dropped_link:
                self.stdout.write(f"  meeting link kept: {rep.kept_link or '-'}"
                                  + (f"  (other: {rep.dropped_link})" if rep.dropped_link else ""))
            if rep.orphan_meeting:
                orphans.append(rep.orphan_meeting)
                self.stdout.write(f"  orphan meeting stub (not deleted): {rep.orphan_meeting}")
            for n in rep.notes:
                self.stdout.write(f"  note: {n}")
            merged += 1
        verb = "merged" if commit else "would merge"
        self.stdout.write(
            f"\n{verb} {merged} pair(s); skipped {skipped}; orphan meeting stubs: {len(orphans)}"
            + ("" if commit else "  [dry run; use --commit to write]"))
