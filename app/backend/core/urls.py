"""Root URL configuration for Agent PM."""

import os

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import FileResponse, HttpResponse, JsonResponse
from django.urls import include, path, re_path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from core import google_login
from core.auth_cookie import CookieTokenRefreshView, LogoutView, set_refresh_cookie
from rest_framework.permissions import IsAuthenticated
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView


def health(request):
    """Unauthenticated liveness probe for load balancers. Returns no data."""
    return HttpResponse(status=200)


def vapid_public_key(request):
    """Return the VAPID public key so the frontend can subscribe to push notifications."""
    return JsonResponse({"vapid_public_key": settings.VAPID_PUBLIC_KEY})


def oidc_status(request):
    """Return whether Okta OIDC is enabled so the frontend can show/hide the SSO button."""
    from core import google_login
    return JsonResponse({
        "okta_enabled": bool(settings.OIDC_RP_CLIENT_ID),
        "google_enabled": google_login.enabled(),
    })


def oidc_logout_fallback(request):
    """Flush session and redirect to /login when Okta is not configured."""
    request.session.flush()
    from django.shortcuts import redirect
    return redirect("/login")


class LoginRateThrottle(AnonRateThrottle):
    """Strict per-IP throttle for the JWT login endpoint to prevent brute-force."""
    scope = "login"


class ThrottledTokenObtainPairView(TokenObtainPairView):
    throttle_classes = [LoginRateThrottle]

    def post(self, request, *args, **kwargs):
        if getattr(settings, "AUTH_PASSWORD_LOGIN_DISABLED", False):
            return JsonResponse({"detail": "Password sign-in is disabled. Sign in with Google."}, status=403)
        response = super().post(request, *args, **kwargs)
        if response.status_code == 200:
            try:
                from django.contrib.auth import get_user_model
                from analytics_tracking import segment as seg
                User = get_user_model()
                username = request.data.get("username", "")
                user = User.objects.filter(username=username).first() or \
                       User.objects.filter(email=username).first()
                if user:
                    profile = getattr(user, "profile", None)
                    seg.identify(user.pk, {
                        "username": user.username,
                        "email": user.email,
                        "display_name": getattr(profile, "display_name", "") or user.get_full_name(),
                        "title": getattr(profile, "title", ""),
                        "role": getattr(profile, "role", ""),
                    })
                    seg.track(user.pk, "Signed In", {"method": "password"})
            except Exception:
                import logging
                logging.getLogger(__name__).debug("Segment identify on login failed", exc_info=True)
            try:
                set_refresh_cookie(response, response.data["refresh"])
            except Exception:  # noqa: BLE001 — body still carries the token; cookie is additive
                pass
        return response


urlpatterns = [
    # Liveness probes (no auth, no data) — exempt from the HTTPS redirect.
    path("health/", health, name="health"),
    path("api/v1/health/", health, name="api-health"),

    # Django Admin (superadmins only — team data management, user assignment, health)
    # Mounted only in DEBUG unless DJANGO_ADMIN_ENABLED=True (its login form is not throttled and
    # bypasses the SSO-only policy). DJANGO_ADMIN_URL can move it off the guessable path.
    *([path(os.getenv("DJANGO_ADMIN_URL", "admin/"), admin.site.urls)]
      if os.getenv("DJANGO_ADMIN_ENABLED", "True" if settings.DEBUG else "False").strip().lower() in ("true", "1", "on", "yes")
      else []),

    # Okta OIDC — only mount mozilla_django_oidc routes when Okta is configured.
    # When Okta is absent, mount a lightweight logout fallback so the frontend's
    # window.location.href = "/oidc/logout/" doesn't 404.
    *([path("oidc/", include("mozilla_django_oidc.urls"))] if os.environ.get("OKTA_CLIENT_ID") else []),
    *([path("oidc/logout/", oidc_logout_fallback, name="oidc-logout-fallback")] if not os.environ.get("OKTA_CLIENT_ID") else []),
    path("api/v1/auth/oidc-status/", oidc_status, name="oidc-status"),
    path("api/v1/auth/google/start/", google_login.start, name="google-login-start"),
    path("api/v1/auth/google/callback/", google_login.callback, name="google-login-callback"),

    # OpenAPI schema + Swagger UI
    # Authenticated only: the schema enumerates every internal route and parameter.
    path("api/schema/", SpectacularAPIView.as_view(permission_classes=[IsAuthenticated]), name="schema"),
    path(
        "api/schema/swagger-ui/",
        SpectacularSwaggerView.as_view(url_name="schema", permission_classes=[IsAuthenticated]),
        name="swagger-ui",
    ),

    # Web Push VAPID public key (unauthenticated — needed before login to subscribe)
    path("api/v1/push/vapid-public-key/", vapid_public_key, name="vapid-public-key"),

    # JWT auth — token/obtain has a strict login-scoped throttle (5/min per IP)
    path("api/v1/auth/token/", ThrottledTokenObtainPairView.as_view(), name="token-obtain"),
    path("api/v1/auth/token/refresh/", CookieTokenRefreshView.as_view(), name="token-refresh"),
    path("api/v1/auth/logout/", LogoutView.as_view(), name="auth-logout"),

    # App routers
    path("api/v1/agents/", include("agents.urls")),
    path("api/v1/integrations/", include("integrations.urls")),
    path("api/v1/scheduler/", include("scheduler.urls")),
    path("api/v1/team/", include("team.urls")),
    path("api/v1/realtime/", include("realtime.urls")),
    path("api/v1/accounts/", include("accounts.urls")),
    path("api/v1/skills/", include("skills.urls")),
    path("api/v1/airtable/", include("airtable_sync.urls")),
    path("api/v1/salesforce/", include("salesforce_sync.urls")),
    path("api/v1/search/", include("search.urls")),
    path("api/v1/layouts/", include("layouts.urls")),
    path("api/v1/comments/", include("comments.urls")),
    path("api/v1/sensitive/", include("sensitive.urls")),
    path("api/v1/discover/", include("discover.urls")),
    path("api/v1/feedback/", include("feedback.urls")),
    path("api/v1/account-feed/", include("account_feed.urls")),
    path("api/v1/sync-review/", include("sync_review.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
elif os.getenv("DJANGO_SERVE_MEDIA", "False") == "True":
    # Single-instance hosting without S3: serve uploads through Django so
    # MediaSecurityHeadersMiddleware (sandbox CSP + nosniff) still applies. Move to
    # object storage before running more than one instance.
    from django.views.static import serve as _serve_media

    urlpatterns += [
        re_path(
            r"^%s(?P<path>.*)$" % settings.MEDIA_URL.lstrip("/"),
            _serve_media,
            {"document_root": settings.MEDIA_ROOT},
        )
    ]

# Serve the React SPA for any URL not matched above.
# In production, WhiteNoise handles /static/; this view handles everything else
# (React Router paths like /accounts, /calendar, etc.)
_REACT_INDEX = settings.STATIC_ROOT / "frontend" / "index.html"

def _react_index(request):
    return FileResponse(open(_REACT_INDEX, "rb"), content_type="text/html")

if _REACT_INDEX.exists():
    urlpatterns += [re_path(r"^(?!api/|admin/|oidc/|ws/|health/).*$", _react_index)]
