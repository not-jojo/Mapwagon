"""The site moved to a new address. A browser keeps cookies per address, so the old one hands over who someone is."""

from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.views.decorators.http import require_GET

from .models import Trip
from .security import OWNER_AGE, UNITS_COOKIE, owner_of, remember_owner

SALT = "moving"
SECONDS = 60  # the pass sits in an address, so it must not work for long


class OldAddress:
    """Sends visitors of an old address to the same page at the new one."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Tabs that were open before the move still talk to /api/ here. Their next page load brings them over.
        if request.get_host() not in settings.OLD_HOSTS or request.method not in ("GET", "HEAD") or request.path.startswith("/api/"):
            return self.get_response(request)
        path = request.get_full_path()
        if owner := owner_of(request):
            cargo = {"owner": owner, "units": request.COOKIES.get(UNITS_COOKIE, ""), "path": path}
            path = f"{reverse('moving')}?{urlencode({'pass': signing.dumps(cargo, salt=SALT)})}"
        return _go(path, settings.SITE_HOST)


@require_GET
def arrive(request):
    try:
        cargo = signing.loads(request.GET.get("pass", ""), salt=SALT, max_age=SECONDS)
    except signing.BadSignature:
        return _go(reverse("home"), request.get_host(), request.scheme)
    response = _go(cargo["path"], request.get_host(), request.scheme)
    # Someone who already saved trips here keeps that identity, and the old trips join them.
    owner = owner_of(request) or cargo["owner"]
    if owner != cargo["owner"]:
        Trip.objects.filter(owner=cargo["owner"]).update(owner=owner)
    if cargo["units"] in ("km", "mi") and UNITS_COOKIE not in request.COOKIES:
        response.set_cookie(UNITS_COOKIE, cargo["units"], max_age=OWNER_AGE, samesite="Lax", secure=not settings.DEBUG)
    return remember_owner(request, response, owner)


def _go(path, host, scheme="https"):
    # Always with the host in front: a path like //elsewhere.com would lead away from the site.
    response = HttpResponseRedirect(f"{scheme}://{host}{path}")
    response["Cache-Control"] = "no-store"
    return response
