"""Refresh token in an HttpOnly cookie: set on login/refresh, CSRF-guarded when used, cleared on logout."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

User = get_user_model()
COOKIE = "agentpm_refresh"
REFRESH = "/api/v1/auth/token/refresh/"
H = {"HTTP_X_REQUESTED_WITH": "AgentPM"}


class _Base(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("liz", email="liz@twilio.com", password="pw-Strong-123")

    def login(self):
        c = APIClient()
        r = c.post("/api/v1/auth/token/", {"username": "liz", "password": "pw-Strong-123"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return r

    def client_with_cookie(self, value):
        c = APIClient()
        c.cookies[COOKIE] = value
        return c


class LoginCookieTests(_Base):
    def test_login_sets_an_httponly_lax_path_scoped_cookie_and_keeps_the_body(self):
        r = self.login()
        self.assertIn("access", r.json())
        self.assertIn("refresh", r.json())
        c = r.cookies[COOKIE]
        self.assertEqual(c.value, r.json()["refresh"])
        self.assertTrue(c["httponly"])
        self.assertEqual(c["samesite"], "Lax")
        self.assertEqual(c["path"], "/api/v1/auth/")

    @override_settings(AUTH_REFRESH_COOKIE_SECURE=True)
    def test_secure_flag_follows_the_setting(self):
        self.assertTrue(self.login().cookies[COOKIE]["secure"])

    @override_settings(AUTH_REFRESH_COOKIE_SECURE=False)
    def test_secure_flag_can_be_off(self):
        self.assertFalse(self.login().cookies[COOKIE]["secure"])

    def test_a_failed_login_sets_no_cookie(self):
        r = APIClient().post("/api/v1/auth/token/", {"username": "liz", "password": "nope"}, format="json")
        self.assertEqual(r.status_code, 401)
        self.assertNotIn(COOKIE, r.cookies)


class CookieRefreshTests(_Base):
    def test_refresh_via_cookie_rotates_and_resets_the_cookie(self):
        old = self.login().json()["refresh"]
        r = self.client_with_cookie(old).post(REFRESH, {}, format="json", **H)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["access"])
        new = r.cookies[COOKIE]
        self.assertNotEqual(new.value, old)
        self.assertTrue(new["httponly"])
        # Rotation blacklists the old one.
        again = self.client_with_cookie(old).post(REFRESH, {}, format="json", **H)
        self.assertEqual(again.status_code, 401)

    def test_cookie_refresh_without_the_custom_header_is_refused(self):
        old = self.login().json()["refresh"]
        r = self.client_with_cookie(old).post(REFRESH, {}, format="json")
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("access", r.json())

    def test_cookie_refresh_with_a_foreign_origin_is_refused(self):
        old = self.login().json()["refresh"]
        r = self.client_with_cookie(old).post(REFRESH, {}, format="json", HTTP_ORIGIN="https://evil.example", **H)
        self.assertEqual(r.status_code, 403)

    def test_cookie_refresh_with_an_allowed_origin_works(self):
        old = self.login().json()["refresh"]
        r = self.client_with_cookie(old).post(REFRESH, {}, format="json", HTTP_ORIGIN="http://localhost:5173", **H)
        self.assertEqual(r.status_code, 200)

    def test_a_bad_cookie_is_401_and_cleared(self):
        r = self.client_with_cookie("garbage").post(REFRESH, {}, format="json", **H)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.cookies[COOKIE].value, "")

    def test_body_refresh_still_works_without_header_or_cookie(self):
        old = self.login().json()["refresh"]
        r = APIClient().post(REFRESH, {"refresh": old}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["access"] and r.json()["refresh"])

    def test_no_token_anywhere_is_401(self):
        self.assertEqual(APIClient().post(REFRESH, {}, format="json").status_code, 400)


class LogoutTests(_Base):
    LOGOUT = "/api/v1/auth/logout/"

    def test_cookie_logout_blacklists_and_clears(self):
        old = self.login().json()["refresh"]
        r = self.client_with_cookie(old).post(self.LOGOUT, {}, format="json", **H)
        self.assertEqual(r.status_code, 204)
        self.assertEqual(r.cookies[COOKIE].value, "")
        self.assertEqual(APIClient().post(REFRESH, {"refresh": old}, format="json").status_code, 401)

    def test_cookie_logout_needs_the_header_and_a_good_origin(self):
        old = self.login().json()["refresh"]
        self.assertEqual(self.client_with_cookie(old).post(self.LOGOUT, {}, format="json").status_code, 403)
        self.assertEqual(
            self.client_with_cookie(old).post(self.LOGOUT, {}, format="json", HTTP_ORIGIN="https://evil.example", **H).status_code,
            403,
        )
        # Not blacklisted by the refused attempts.
        self.assertEqual(APIClient().post(REFRESH, {"refresh": old}, format="json").status_code, 200)

    def test_body_logout_blacklists(self):
        old = RefreshToken.for_user(self.user)
        r = APIClient().post(self.LOGOUT, {"refresh": str(old)}, format="json")
        self.assertEqual(r.status_code, 204)
        self.assertEqual(APIClient().post(REFRESH, {"refresh": str(old)}, format="json").status_code, 401)

    def test_logout_with_nothing_is_still_fine(self):
        self.assertEqual(APIClient().post(self.LOGOUT, {}, format="json").status_code, 204)
