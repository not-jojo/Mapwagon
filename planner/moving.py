"""The site moved to a new address."""

from django.conf import settings
from django.http import HttpResponseRedirect


class OldAddress:
    """Sends visitors of an old address to the same page at the new one.

    Who someone is stays behind. A link that carried it along would work for anyone who opens
    it, so a stranger could make a visitor save trips under the stranger's name.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Tabs that were open before the move still talk to /api/ here. Their next page load brings them over.
        if request.get_host() not in settings.OLD_HOSTS or request.method not in ("GET", "HEAD") or request.path.startswith("/api/"):
            return self.get_response(request)
        # Always with the host in front: a path like //elsewhere.com would lead away from the site.
        response = HttpResponseRedirect(f"https://{settings.SITE_HOST}{request.get_full_path()}")
        response["Cache-Control"] = "no-store"
        return response
