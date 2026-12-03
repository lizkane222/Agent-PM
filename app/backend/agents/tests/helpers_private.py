"""Test helpers for private results: read what a dispatch result's handle points at."""

import json

from agents import private_results
from agents.models import StoredPrivateResult


def stored(result):
    """The StoredPrivateResult rows named by the handle(s) inside a dispatch result, oldest first."""
    ids = [h["id"] for h in private_results.handles_in(result)]
    return list(StoredPrivateResult.objects.filter(pk__in=ids).order_by("created_at"))


def stored_text(result) -> str:
    """Every stored cell of a result as one string (for "is this value in there" assertions)."""
    return json.dumps([r.rows for r in stored(result)], default=str)


# ── A seeded account whose every customer/people value is a unique canary string ───────────────

from unittest import mock  # noqa: E402

from django.contrib.auth import get_user_model  # noqa: E402
from django.utils import timezone  # noqa: E402

CANARIES = {
    "twilio_email": "tess.canary@twilio-test.example",
    "twilio_alt": "tess.alt.canary@twilio-test.example",
    "twilio_name": "Tessa Canaryteam",
    "customer_email": "hans.canary@siemens-test.example",
    "customer_email2": "greta.canary@siemens-test.example",
    "customer_name": "Hansel Canaryname",
    "customer_role": "Chief Canary Officer",
    "meeting_note": "CANARY-MEETING-NOTE-roadmap-is-secret",
    "account_note": "CANARY-ACCOUNT-NOTE-pricing-is-secret",
    "contact_note": "CANARY-CONTACT-NOTE-dislikes-blue",
    "artifact_desc": "CANARY-ARTIFACT-DESCRIPTION-internal",
}


def seed_siemens(owner=None):
    """
    A "Siemens" account that `owner` is on, with a Twilio teammate, customer contacts, a meeting
    with a Gong summary, an account note, a contact note and an artifact. Every customer/people
    value is in CANARIES, so a test can search any outgoing payload for them.
    """
    from accounts.models import Account, AccountArtifact, AccountNote, CustomerContact, CustomerContactNote
    from airtable_sync.models import AirtableAccount, AirtableMeeting
    from team.models import TeamMember, UserProfile

    User = get_user_model()
    owner = owner or User.objects.create_user("liz", email="liz@twilio.com", password="x")
    UserProfile.objects.get_or_create(user=owner, defaults={"timezone": "UTC"})
    me = TeamMember.objects.create(user=owner, full_name="Liz Kane", email="liz@twilio.com", title="SA")
    tess = TeamMember.objects.create(
        full_name=CANARIES["twilio_name"], email=CANARIES["twilio_email"], title="CSM",
        additional_emails=[CANARIES["twilio_alt"]])
    account = Account.objects.create(company_name="Siemens")
    account.team_members.add(me, tess)
    hans = CustomerContact.objects.create(
        account=account, name=CANARIES["customer_name"], role=CANARIES["customer_role"],
        email=CANARIES["customer_email"], team="Plant IT")
    CustomerContact.objects.create(account=account, name="Greta Canarygreta", email=CANARIES["customer_email2"], team="Ops")
    # the same address again under another name: dedupe must collapse it
    CustomerContact.objects.create(account=account, name="Hansel Duplicate", email=CANARIES["customer_email"])
    CustomerContactNote.objects.create(contact=hans, author=owner, content=CANARIES["contact_note"])
    AccountNote.objects.create(account=account, author=owner, content=CANARIES["account_note"])
    AccountArtifact.objects.create(account=account, artifact_type="link", name="Design doc", url="https://x.example/d",
                                   description=CANARIES["artifact_desc"], uploaded_by=owner)
    at = AirtableAccount.objects.create(airtable_id="recSIEMENS", name="Siemens")
    AirtableMeeting.objects.create(airtable_id="recM1", account=at, name="Quarterly review", date=timezone.now(),
                                   gong_notes=CANARIES["meeting_note"])
    return {"owner": owner, "account": account, "me": me, "tess": tess}


def all_canaries() -> list[str]:
    return list(CANARIES.values())


def patch_writebacks():
    """Airtable is a third party: the views' write-back must not leave the test."""
    for target in ("airtable_sync.write_back.push_customer_contact_create", "airtable_sync.write_back.push_customer_contact_update"):
        mock.patch(target, return_value=None).start()
