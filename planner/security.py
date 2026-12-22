"""Rate limits, visitor identity and a login form that slows down password guessing."""

import functools
import hashlib
import secrets
import time

from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.http import JsonResponse

OWNER_COOKIE = "rq_owner"
OWNER_AGE = 60 * 60 * 24 * 365


def client_ip(request):
    # Vercel sets this header itself and drops any value a visitor sends.
    if settings.ON_VERCEL:
        return request.headers.get("x-real-ip", "unknown")
    return request.META.get("REMOTE_ADDR", "unknown")


def _bucket(name, who, window):
    digest = hashlib.sha256(who.encode()).hexdigest()[:24]
    return f"rate:{name}:{digest}:{int(time.time() // window)}"


def hit(name, who, limit, window):
    """Count one use. True while still within the limit."""
    key = _bucket(name, who, window)
    if cache.add(key, 1, window):
        return True
    try:
        return cache.incr(key) <= limit
    except ValueError:  # expired between the two calls
        return True


def rate_limited(name, limit, window):
    def wrap(view):
        @functools.wraps(view)
        def inner(request, *args, **kwargs):
            if not hit(name, client_ip(request), limit, window):
                return JsonResponse({"error": "Too many requests from this connection. Wait a few minutes."}, status=429)
            return view(request, *args, **kwargs)

        return inner

    return wrap


def owner_of(request):
    return request.get_signed_cookie(OWNER_COOKIE, default="", salt="owner", max_age=OWNER_AGE)


def remember_owner(request, response, owner):
    response.set_signed_cookie(
        OWNER_COOKIE, owner, salt="owner", max_age=OWNER_AGE, httponly=True, samesite="Lax", secure=not settings.DEBUG
    )
    return response


def new_owner():
    return secrets.token_urlsafe(24)


class CarefulLoginForm(AdminAuthenticationForm):
    """Locks a connection or an account name out for 15 minutes after repeated failures."""

    WINDOW = 15 * 60
    PER_ADDRESS = 10
    PER_NAME = 20

    def clean(self):
        name = (self.cleaned_data.get("username") or "").lower()
        checks = [("login-ip", client_ip(self.request), self.PER_ADDRESS), ("login-name", name, self.PER_NAME)]
        if any((cache.get(_bucket(kind, who, self.WINDOW)) or 0) >= limit for kind, who, limit in checks):
            raise ValidationError("Too many failed logins. Try again in 15 minutes.", code="locked")
        try:
            return super().clean()
        except ValidationError:
            for kind, who, limit in checks:
                hit(kind, who, limit, self.WINDOW)
            raise
