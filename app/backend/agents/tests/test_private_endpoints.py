"""REST access to private results: owner only, no-store, CSV safe, deletable, throttled like the rest."""

import csv
import io
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from agents import private_results as pr
from agents.models import StoredPrivateResult
from agents.private_results import PrivateResult

User = get_user_model()
BASE = "/api/v1/agents/private-results/"


class PrivateResultEndpointTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.a = User.objects.create_user("a", password="x")
        self.b = User.objects.create_user("b", password="x")
        self.staff = User.objects.create_user("boss", password="x", is_staff=True, is_superuser=True)
        self.rec = pr.store(self.a, PrivateResult(
            title="Email addresses - Siemens", columns=["email", "note"], kind="email addresses",
            rows=[{"email": "a@x.example", "note": "=HYPERLINK(\"http://evil\")"}, {"email": "b@x.example", "note": "ok, \"quoted\""}]))
        self.client.force_authenticate(self.a)

    def test_the_owner_reads_the_full_rows_and_it_is_not_cached(self):
        r = self.client.get(f"{BASE}{self.rec.pk}/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Cache-Control"], "no-store")
        self.assertEqual(len(r.json()["rows"]), 2)
        self.assertEqual(r.json()["id"], str(self.rec.pk))

    def test_full_rows_even_when_the_inline_frame_would_omit_them(self):
        from django.test import override_settings

        with override_settings(PRIVATE_RESULT_INLINE_ROWS=1):
            body = self.client.get(f"{BASE}{self.rec.pk}/").json()
        self.assertEqual(len(body["rows"]), 2)

    def test_anonymous_is_401(self):
        self.client.force_authenticate(None)
        for suffix in ("", "export/"):
            self.assertEqual(self.client.get(f"{BASE}{self.rec.pk}/{suffix}").status_code, 401)
        self.assertEqual(self.client.delete(f"{BASE}{self.rec.pk}/").status_code, 401)

    def test_another_user_gets_404_for_read_export_and_delete_and_nothing_is_deleted(self):
        self.client.force_authenticate(self.b)
        for call in (self.client.get(f"{BASE}{self.rec.pk}/"), self.client.get(f"{BASE}{self.rec.pk}/export/?fmt=csv"),
                     self.client.delete(f"{BASE}{self.rec.pk}/")):
            self.assertEqual(call.status_code, 404)
            self.assertEqual(call["Cache-Control"], "no-store")
        self.assertTrue(StoredPrivateResult.objects.filter(pk=self.rec.pk).exists())

    def test_staff_get_no_admin_widening(self):
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.get(f"{BASE}{self.rec.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"{BASE}{self.rec.pk}/export/?fmt=csv").status_code, 404)

    def test_expired_and_unknown_ids_are_404(self):
        StoredPrivateResult.objects.filter(pk=self.rec.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(f"{BASE}{self.rec.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"{BASE}00000000-0000-0000-0000-000000000000/").status_code, 404)

    def test_export_is_a_csv_attachment_named_from_the_title(self):
        r = self.client.get(f"{BASE}{self.rec.pk}/export/?fmt=csv")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Type"].startswith("text/csv"))
        self.assertEqual(r["Content-Disposition"], 'attachment; filename="Email-addresses-Siemens.csv"')
        self.assertEqual(r["Cache-Control"], "no-store")

    def test_export_neutralises_formulas_and_round_trips_through_a_csv_reader(self):
        rows = list(csv.reader(io.StringIO(self.client.get(f"{BASE}{self.rec.pk}/export/").content.decode())))
        self.assertEqual(rows[0], ["Email", "Note"])
        self.assertEqual(rows[1][1], "'=HYPERLINK(\"http://evil\")")
        self.assertEqual(rows[2], ["b@x.example", 'ok, "quoted"'])

    def test_only_csv_is_offered(self):
        self.assertEqual(self.client.get(f"{BASE}{self.rec.pk}/export/?fmt=xlsx").status_code, 400)

    def test_delete_forgets_it_now(self):
        self.assertEqual(self.client.delete(f"{BASE}{self.rec.pk}/").status_code, 204)
        self.assertFalse(StoredPrivateResult.objects.filter(pk=self.rec.pk).exists())
        self.assertEqual(self.client.get(f"{BASE}{self.rec.pk}/").status_code, 404)

    def test_the_project_user_throttle_covers_these_routes(self):
        # No bespoke scope and no override: they ride the project's default per-user throttle like the other agents routes.
        from django.conf import settings

        from agents.views import PrivateResultExportView, PrivateResultView

        self.assertIn("rest_framework.throttling.UserRateThrottle", settings.REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"])
        for view in (PrivateResultView, PrivateResultExportView):
            self.assertNotIn("throttle_classes", vars(view))
