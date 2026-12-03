"""Deploy-time configuration: Redis TLS, DATABASE_URL parsing, PUBLIC_BASE_URL, entrypoints, webhook throttle."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, override_settings
from rest_framework.test import APITestCase

BACKEND = Path(__file__).resolve().parents[2]
GOOD_KEY = "k" * 50
KEYS = ["REDIS_URL", "CELERY_BROKER_URL", "CELERY_BROKER_USE_SSL", "CELERY_REDIS_BACKEND_USE_SSL", "CHANNEL_LAYERS",
        "DATABASES", "PUBLIC_BASE_URL", "GOOGLE_LOGIN_REDIRECT_URI", "SLACK_REDIRECT_URI", "DEBUG"]


def run_settings(code=None, **env):
    base = {k: v for k, v in os.environ.items()
            if not k.startswith(("DJANGO_", "CSRF_", "DRF_", "REDIS_", "PUBLIC_", "DATABASE_URL", "GOOGLE_LOGIN_", "SLACK_REDIRECT"))}
    base.update({"DJANGO_SETTINGS_MODULE": "core.settings", "DJANGO_DEBUG": "False", "DJANGO_SECRET_KEY": GOOD_KEY})
    base.update(env)
    code = code or (
        "import json, ssl; from django.conf import settings as s;"
        "print(json.dumps({k: getattr(s, k, None) for k in %r}, default=str))" % (KEYS,))
    return subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=base, capture_output=True, text=True)


def cfg(**env):
    out = run_settings(**env)
    assert out.returncode == 0, out.stderr[-600:]
    return json.loads(out.stdout.strip().splitlines()[-1])


class RedisSettingsTest(SimpleTestCase):
    def test_production_without_redis_url_is_refused(self):
        self.assertNotEqual(run_settings().returncode, 0)

    def test_plain_redis_and_passwordless_tls_are_refused(self):
        self.assertNotEqual(run_settings(REDIS_URL="redis://:pw@h:6379/0").returncode, 0)
        self.assertNotEqual(run_settings(REDIS_URL="rediss://h:6379/0").returncode, 0)

    def test_error_never_contains_the_url_or_password(self):
        out = run_settings(REDIS_URL="redis://:sUp3rS3cret@cache.example:6379/0")
        self.assertNotEqual(out.returncode, 0)
        self.assertNotIn("sUp3rS3cret", out.stderr)
        self.assertNotIn("cache.example", out.stderr)

    def test_tls_with_password_wires_channels_and_celery(self):
        c = cfg(REDIS_URL="rediss://:tok@cache.example:6379/0")
        self.assertEqual(c["CHANNEL_LAYERS"]["default"]["CONFIG"]["hosts"],
                         [{"address": "rediss://:tok@cache.example:6379/0", "ssl_cert_reqs": "required"}])
        self.assertEqual(c["CELERY_BROKER_USE_SSL"]["ssl_cert_reqs"], 2)  # ssl.CERT_REQUIRED
        self.assertEqual(c["CELERY_REDIS_BACKEND_USE_SSL"]["ssl_cert_reqs"], 2)
        self.assertTrue(c["CELERY_BROKER_URL"].startswith("rediss://"))

    def test_separate_password_is_encoded_into_the_url(self):
        c = cfg(REDIS_URL="rediss://cache.example:6379/0", REDIS_PASSWORD="p@ss/w:rd")
        self.assertEqual(c["REDIS_URL"], "rediss://:p%40ss%2Fw%3Ard@cache.example:6379/0")

    def test_explicit_opt_out_is_allowed_and_warns_without_the_url(self):
        out = run_settings(REDIS_URL="redis://:pw@h:6379/0", REDIS_ALLOW_INSECURE="True",
                           code="import django; from django.conf import settings as s; s.REDIS_URL; print('ok')")
        self.assertEqual(out.returncode, 0, out.stderr[-400:])
        self.assertNotIn("pw@h", out.stderr)

    def test_debug_keeps_the_local_default(self):
        self.assertEqual(cfg(DJANGO_DEBUG="True")["REDIS_URL"], "redis://localhost:6379/0")


class DatabaseUrlTest(SimpleTestCase):
    def _db(self, url):
        return cfg(DATABASE_URL=url, REDIS_ALLOW_INSECURE="True")["DATABASES"]["default"]

    def test_percent_encoded_password_and_sslmode(self):
        db = self._db("postgres://app%40x:p%40ss%3Aw%2Frd%23@db.example:5433/agentpm?sslmode=require")
        self.assertEqual(db["USER"], "app@x")
        self.assertEqual(db["PASSWORD"], "p@ss:w/rd#")
        self.assertEqual((db["HOST"], db["PORT"], db["NAME"]), ("db.example", "5433", "agentpm"))
        self.assertEqual(db["OPTIONS"], {"sslmode": "require"})

    def test_plain_url_has_no_options(self):
        db = self._db("postgres://u:pw@h/agentpm")
        self.assertEqual((db["PORT"], db["OPTIONS"]), ("5432", {}))


class PublicBaseUrlSettingsTest(SimpleTestCase):
    def test_default_is_blank_and_redirects_unchanged(self):
        c = cfg(REDIS_ALLOW_INSECURE="True")
        self.assertEqual(c["PUBLIC_BASE_URL"], "")
        self.assertTrue(c["GOOGLE_LOGIN_REDIRECT_URI"].startswith("http://localhost:8000/"))

    def test_redirects_follow_public_base_but_explicit_env_wins(self):
        c = cfg(REDIS_ALLOW_INSECURE="True", PUBLIC_BASE_URL="https://d1.cloudfront.net/",
                SLACK_REDIRECT_URI="https://other.example/slack/cb/")
        self.assertEqual(c["PUBLIC_BASE_URL"], "https://d1.cloudfront.net")
        self.assertEqual(c["GOOGLE_LOGIN_REDIRECT_URI"], "https://d1.cloudfront.net/api/v1/auth/google/callback/")
        self.assertEqual(c["SLACK_REDIRECT_URI"], "https://other.example/slack/cb/")

    def test_malformed_value_is_refused(self):
        for bad in ("d1.cloudfront.net", "https://d1.example/app", "ftp://x.example"):
            self.assertNotEqual(run_settings(REDIS_ALLOW_INSECURE="True", PUBLIC_BASE_URL=bad).returncode, 0, bad)


class PublicUrlHelperTest(SimpleTestCase):
    def setUp(self):
        self.rf = RequestFactory()

    def test_without_setting_uses_the_request(self):
        from core.public_url import absolute_url, websocket_url
        r = self.rf.post("/api/v1/realtime/voice/twiml/?a=1", HTTP_HOST="testserver")
        with override_settings(PUBLIC_BASE_URL=""):
            self.assertEqual(absolute_url(r), "http://testserver/api/v1/realtime/voice/twiml/?a=1")
            self.assertEqual(websocket_url(r, "/ws/voice-relay/"), "ws://testserver/ws/voice-relay/")

    def test_with_setting_uses_the_public_origin(self):
        from core.public_url import absolute_url, websocket_url
        r = self.rf.post("/api/v1/realtime/voice/twiml/?a=1", HTTP_HOST="internal:8000")
        with override_settings(PUBLIC_BASE_URL="https://d1.cloudfront.net"):
            self.assertEqual(absolute_url(r), "https://d1.cloudfront.net/api/v1/realtime/voice/twiml/?a=1")
            self.assertEqual(websocket_url(r, "/ws/voice-relay/"), "wss://d1.cloudfront.net/ws/voice-relay/")

    def test_twilio_signature_is_validated_against_the_public_url(self):
        from twilio.request_validator import RequestValidator
        from realtime.views import VoiceTwiMLView  # noqa: F401  (mixin lives in core.mixins)
        path = "/api/v1/realtime/voice/twiml/"
        data = {"CallSid": "CA1", "From": "client:1"}
        sig = RequestValidator("tok").compute_signature("https://d1.cloudfront.net" + path, data)
        with override_settings(PUBLIC_BASE_URL="https://d1.cloudfront.net", TWILIO_AUTH_TOKEN="tok"), \
                patch("realtime.views.resolve_user_sync", return_value=None):
            r = self.client_post(path, data, sig)
            self.assertEqual(r.status_code, 200, r.content[:200])
            r = self.client_post(path, data, "bad")
            self.assertEqual(r.status_code, 403)

    def client_post(self, path, data, sig):
        from django.test import Client
        return Client().post(path, data, HTTP_X_TWILIO_SIGNATURE=sig, HTTP_HOST="testserver")


class EntrypointTest(SimpleTestCase):
    def test_every_entrypoint_defaults_to_core_settings(self):
        for f in ("manage.py", "core/asgi.py", "core/celery.py"):
            self.assertRegex((BACKEND / f).read_text(), r'setdefault\("DJANGO_SETTINGS_MODULE", "core\.settings"\)', f)
        self.assertFalse((BACKEND / "core/wsgi.py").exists())

    def test_debug_unset_is_false(self):
        out = run_settings(code="from django.conf import settings as s; print(s.DEBUG)", REDIS_ALLOW_INSECURE="True")
        self.assertEqual(out.stdout.strip().splitlines()[-1], "False")

    def test_check_deploy_is_clean_for_the_cloudfront_profile(self):
        out = run_settings(code="import sys, django; django.setup();"
                           "from django.core.management import call_command;"
                           "call_command('check', deploy=True, fail_level='WARNING')",
                           DJANGO_SECRET_KEY="aB3$xY9!kLmN7pQ2rS5tU8vW1zC4dE6fG0hJ-iOqR_Zt8Yw4Xv2Ub6Nm1Ml", REDIS_URL="rediss://:tok@cache.example:6379/0", DJANGO_ALLOWED_HOSTS="d1.cloudfront.net",
                           DJANGO_SECURE_SSL_REDIRECT="False", DJANGO_COOKIE_SECURE="True",
                           DJANGO_SECURE_HSTS_SECONDS="0", PUBLIC_BASE_URL="https://d1.cloudfront.net")
        # SECURE_SSL_REDIRECT / HSTS are intentionally off behind CloudFront (W008, W004); nothing else may warn.
        found = set(re.findall(r"security\.(W\d+)", out.stderr + out.stdout))
        self.assertLessEqual(found, {"W004", "W008"}, out.stderr[-800:])


@override_settings(PUBLIC_BASE_URL="", TWILIO_AUTH_TOKEN="tok", SLACK_SIGNING_SECRET="s")
class WebhookThrottleTest(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def _rates(self, **rates):
        from rest_framework.settings import api_settings
        merged = dict(api_settings.DEFAULT_THROTTLE_RATES, **rates)
        return patch.object(__import__("rest_framework.throttling", fromlist=["x"]).SimpleRateThrottle,
                            "THROTTLE_RATES", merged)

    def test_webhook_scope_has_a_generous_default(self):
        from django.conf import settings
        self.assertEqual(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["webhook"], "300/min")
        self.assertEqual(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["anon"], "20/min")

    def test_webhooks_do_not_use_the_anon_bucket(self):
        with self._rates(anon="1/min", webhook="1000/min"):
            for _ in range(5):
                r = self.client.post("/api/v1/integrations/webhooks/slack/", {}, format="json")
                self.assertEqual(r.status_code, 403)  # bad signature, not 429

    def test_webhook_flood_is_limited_by_its_own_scope(self):
        with self._rates(webhook="2/min"):
            codes = [self.client.post("/api/v1/integrations/webhooks/slack/", {}, format="json").status_code
                     for _ in range(4)]
            self.assertEqual(codes[:2], [403, 403])
            self.assertEqual(codes[2:], [429, 429])

    def test_voice_and_google_webhooks_use_the_webhook_scope(self):
        from core.throttles import WebhookRateThrottle
        from integrations.views import GoogleCalendarWebhookView, SlackWebhookView, TwilioWebhookView
        from realtime.views import VoiceRecordingCallbackView, VoiceStatusCallbackView, VoiceTwiMLView
        for v in (GoogleCalendarWebhookView, SlackWebhookView, TwilioWebhookView, VoiceTwiMLView,
                  VoiceStatusCallbackView, VoiceRecordingCallbackView):
            self.assertEqual(v.throttle_classes, [WebhookRateThrottle], v.__name__)

    def test_login_and_oauth_callbacks_keep_the_anon_throttle(self):
        from integrations.views import GoogleOAuthCallbackView, SlackOAuthCallbackView
        for v in (GoogleOAuthCallbackView, SlackOAuthCallbackView):
            self.assertNotIn("WebhookRateThrottle", [t.__name__ for t in v.throttle_classes])
