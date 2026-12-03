"""Which account-page project a record (action item / meeting) is filed under.

`AccountProject.action_ids` / `meeting_ids` hold the Airtable record ids of what the user has
dragged onto a project or goal. A *goal* is an `AccountProject` row with `kind="goal"`; its
parent project is the project whose `goal_ids` lists it. Used so a calendar block inherits the
project of the item it schedules.
"""
from django.db.models import Q

from core.mixins import _staff_sees_all

from .models import AccountProject


def visible_projects(user):
    qs = AccountProject.objects.all()
    if _staff_sees_all(user):
        return qs
    return qs.filter(Q(account__team_members__user=user) | Q(account__admin_owner=user)).distinct()


def resolve_record_project(candidates, record_id):
    """`project_for_record` over an already-loaded list, so a caller resolving many records
    (a week of calendar events) reads the projects once instead of once per record."""
    if not record_id or not isinstance(record_id, str):
        return None
    holder = next(
        (p for p in candidates if record_id in (p.action_ids or []) or record_id in (p.meeting_ids or [])),
        None,
    )
    if holder is None:
        return None
    return top_level_project(candidates, holder)


def top_level_project(candidates, project):
    """A project is its own top-level project; a goal resolves to the project whose
    `goal_ids` lists it (None when no project does)."""
    if project is None:
        return None
    if project.kind != "goal":
        return project
    gid = str(project.pk)
    return next(
        (p for p in candidates if p.kind == "project" and gid in [str(x) for x in (p.goal_ids or [])]),
        None,
    )


def project_for_record(user, record_id):
    """The project `record_id` belongs to, or None.

    A record filed directly under a project resolves to it; one filed under a goal resolves to
    that goal's parent project. A goal with no parent project resolves to None. Only projects the
    user can already see are considered, so a calendar block can never be tagged with someone
    else's project.
    """
    if not record_id or not isinstance(record_id, str):
        return None
    return resolve_record_project(list(visible_projects(user)), record_id)
