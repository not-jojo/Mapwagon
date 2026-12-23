"""Rate limits, visitor identity and a login form that slows down password guessing."""

import functools
import hashlib
import secrets
import time

from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.core.exceptions import ValidationError
from django.db import connection
from django.http import JsonResponse

from .models import Hits

OWNER_COOKIE = "rq_owner"
OWNER_AGE = 60 * 60 * 24 * 365
UNITS_COOKIE = "rq_units"  # set by the switch at the top of every page


def client_ip(request):
    # Vercel sets this header itself and drops any value a visitor sends.
    if settings.ON_VERCEL:
        return request.headers.get("x-real-ip", "unknown")
    return request.META.get("REMOTE_ADDR", "unknown")


def _bucket(name, who, window):
    digest = hashlib.sha256(who.encode()).hexdigest()[:24]
    return f"{name}:{digest}:{int(time.time() // window)}"


def hit(name, who, limit, window):
    """Count one use. True while still within the limit."""
    now = int(time.time())
    with connection.cursor() as cursor:
        # One statement, so requests at the same moment are all counted.
        cursor.execute(
            "INSERT INTO planner_hits (bucket, uses, ends) VALUES (%s, 1, %s) "
            "ON CONFLICT (bucket) DO UPDATE SET uses = planner_hits.uses + 1 RETURNING uses",
            [_bucket(name, who, window), now + window],
        )
        uses = cursor.fetchone()[0]
    if uses == 1 and secrets.randbelow(50) == 0:
        Hits.objects.filter(ends__lt=now).delete()
    return uses <= limit


def used_up(name, who, limit, window):
    return Hits.objects.filter(bucket=_bucket(name, who, window), uses__gte=limit).exists()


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
        if any(used_up(kind, who, limit, self.WINDOW) for kind, who, limit in checks):
            raise ValidationError("Too many failed logins. Try again in 15 minutes.", code="locked")
        try:
            return super().clean()
        except ValidationError:
            for kind, who, limit in checks:
                hit(kind, who, limit, self.WINDOW)
            raise
