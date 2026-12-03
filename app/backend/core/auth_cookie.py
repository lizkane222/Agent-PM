"""Refresh-token cookie support for the JWT endpoints.

The refresh token is delivered as an HttpOnly, SameSite=Lax cookie scoped to ``/api/v1/auth/`` so page
JavaScript (and so an XSS payload) can never read it; the short-lived access token lives only in the
browser's memory. Body-based refresh/logout and ``Authorization: Bearer`` keep working for API clients.

A cookie is sent automatically by the browser, so a request that relies on it (no refresh token in the
body) must prove it came from our own page: it needs the ``X-Requested-With: AgentPM`` header (a custom
header cannot be sent cross-site without a CORS preflight that we only grant to allowed origins) and, when
the browser sends an ``Origin``, that origin must be one we trust. SameSite=Lax alone is not relied on.
"""

from urllib.parse import urlsplit

from django.conf import settings
from django.http import JsonResponse
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

CSRF_HEADER_VALUE = "AgentPM"


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower() if parts.scheme and parts.netloc else ""


def allowed_origins(request) -> set:
    origins = {o.rstrip("/").lower() for o in getattr(settings, "CORS_ALLOWED_ORIGINS", [])}
    origins |= {o.rstrip("/").lower() for o in getattr(settings, "CSRF_TRUSTED_ORIGINS", [])}
    front = _origin_of(getattr(settings, "GOOGLE_LOGIN_FRONTEND_URL", "") or "")
    if front:
        origins.add(front)
    origins.add(f"{request.scheme}://{request.get_host()}".lower())  # same-origin deployments
    return origins


def cookie_request_allowed(request) -> bool:
    """True when a cookie-authenticated request carries our header and a trusted Origin (if any)."""
    if request.headers.get("X-Requested-With") != CSRF_HEADER_VALUE:
        return False
    origin = request.headers.get("Origin")
    if origin and origin.rstrip("/").lower() not in allowed_origins(request):
        return False
    return True


def set_refresh_cookie(response, refresh: str) -> None:
    response.set_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        refresh,
        max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
        path=settings.AUTH_REFRESH_COOKIE_PATH,
        secure=settings.AUTH_REFRESH_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )


def clear_refresh_cookie(response) -> None:
    response.delete_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        path=settings.AUTH_REFRESH_COOKIE_PATH,
        samesite="Lax",
    )


def _refusal():
    return JsonResponse({"detail": "Cross-site refresh refused."}, status=403)


class CookieTokenRefreshView(TokenRefreshView):
    """Refresh from the body (unchanged) or, failing that, the HttpOnly cookie; rotate and re-set it."""

    def post(self, request, *args, **kwargs):
        from_cookie = False
        if not request.data.get("refresh"):
            cookie = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
            if cookie:
                if not cookie_request_allowed(request):
                    return _refusal()
                from_cookie = True
                data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
                data["refresh"] = cookie
                serializer = self.get_serializer(data=data)
                try:
                    serializer.is_valid(raise_exception=True)
                except (TokenError, InvalidToken):
                    # A dead cookie is useless: clear it so the browser stops sending it.
                    response = Response({"detail": "Token is invalid or expired."}, status=401)
                    clear_refresh_cookie(response)
                    return response
                response = Response(serializer.validated_data, status=200)
            else:
                response = super().post(request, *args, **kwargs)
        else:
            response = super().post(request, *args, **kwargs)
        if response.status_code == 200 and response.data.get("refresh"):
            set_refresh_cookie(response, response.data["refresh"])
        elif from_cookie and response.status_code >= 400:
            clear_refresh_cookie(response)
        return response


class LogoutView(APIView):
    """Blacklist the refresh token (body or cookie) and clear the cookie. Always 204 when allowed."""

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def post(self, request):
        token = request.data.get("refresh") if hasattr(request.data, "get") else None
        if not token:
            token = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
            if token and not cookie_request_allowed(request):
                return _refusal()
        if token:
            try:
                RefreshToken(token).blacklist()
            except TokenError:
                pass  # already invalid/blacklisted: nothing left to revoke
        response = Response(status=204)
        clear_refresh_cookie(response)
        return response
