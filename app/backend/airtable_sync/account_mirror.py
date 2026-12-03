"""
Keep the local `AirtableAccount` mirror in step with app-created accounts.

Action items FK to `AirtableAccount`, not to `accounts.Account`. Before this
module existed, the only writer of `AirtableAccount` rows was the pull sync
(`sync.sync_accounts`), so an account created in the app — which is pushed to
Airtable and gets an `airtable_id` immediately — had no mirror row until the
next successful pull. Every attempt to attach an action item to it resolved to
no account and was silently saved unlinked.
"""

import logging

from .models import AirtableAccount

logger = logging.getLogger(__name__)


def ensure_airtable_account_mirror(account):
    """Create or refresh the AirtableAccount row for a Django `Account`.

    Returns the mirror, or None when the account has no `airtable_id` (the
    Airtable push failed, or it is a per-user Admin workspace).
    """
    airtable_id = (getattr(account, "airtable_id", "") or "").strip()
    if not airtable_id:
        return None
    mirror, created = AirtableAccount.objects.get_or_create(
        airtable_id=airtable_id,
        defaults={"name": account.company_name},
    )
    if not created and mirror.name != account.company_name:
        mirror.name = account.company_name
        mirror.save(update_fields=["name"])
    if created:
        logger.info("Created AirtableAccount mirror %s for '%s'", airtable_id, account.company_name)
    return mirror


def _by_name(name):
    """The AirtableAccount for a typed/chosen account name (mirror name, else a Django Account)."""
    acct = AirtableAccount.objects.filter(name__iexact=name).first()
    if acct is not None:
        return acct

    from accounts.models import Account

    django_acct = (
        Account.objects.filter(company_name__iexact=name, is_admin_account=False)
        .exclude(airtable_id="")
        .first()
    )
    if django_acct is None:
        return None
    return ensure_airtable_account_mirror(django_acct)


def resolve_airtable_account(pk=None, name=None):
    """Resolve the AirtableAccount an action item should link to.

    Tries the mirror PK, then the mirror name, then a Django `Account` with that
    name — creating its mirror on the spot. Returns None when nothing matches.

    When BOTH are given and they disagree, the NAME wins. The frontend's account pickers mix two
    id spaces: an account that exists only in the app (each user's "Admin" workspace is Django
    `Account` 18) carries its Django id, but this function reads `pk` as an AirtableAccount id —
    where 18 is a different account entirely (GoodInside). A name is unambiguous; a bare id is
    not. The pk-matched account is only used when the name is blank, matches it, or matches
    nothing (an account whose Django name drifted from its Airtable name).
    """
    pk_acct = None
    if pk not in (None, "", "null"):
        try:
            pk_acct = AirtableAccount.objects.filter(pk=int(pk)).first()
        except (ValueError, TypeError):
            pk_acct = None

    name = (name or "").strip()
    if pk_acct is not None and (not name or pk_acct.name.strip().casefold() == name.casefold()):
        return pk_acct
    if not name:
        return pk_acct

    by_name = _by_name(name)
    if by_name is not None and pk_acct is not None and by_name.pk != pk_acct.pk:
        # A client sent an id from the wrong id space (see above). The name already won; make the
        # bad client visible. Ids and names only.
        logger.warning(
            "Account id/name mismatch: id %s is '%s' but the name is '%s' (id %s); the name won.",
            pk_acct.pk, pk_acct.name, by_name.name, by_name.pk,
        )
    return by_name if by_name is not None else pk_acct


UNKNOWN_ACCOUNT_MESSAGE = "That account could not be found - nothing was saved."


def has_account_input(pk):
    """True when the request carried a real account id (not null / blank)."""
    return pk not in (None, "", "null")


def is_shared_admin_account(airtable_account):
    """True for the shared Airtable "Admin" account.

    Every user's own Admin workspace is a Django `Account` with no `airtable_id`, so the
    membership lookup (which joins on `airtable_id`) can never find one. Action items filed under
    the shared Airtable "Admin" row are each user's own workspace: an assigned item stays private
    to its assignee (`_exclude_private_admin_items`) and the assignment rules still apply.
    """
    from accounts.models import ADMIN_ACCOUNT_NAME

    name = (getattr(airtable_account, "name", "") or "").strip().casefold()
    return bool(name) and name == ADMIN_ACCOUNT_NAME.casefold()
