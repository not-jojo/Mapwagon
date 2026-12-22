import logging

import requests
from django.conf import settings

log = logging.getLogger("planner")
session = requests.Session()


class ServiceError(Exception):
    """An outside map service failed. The message is safe to show to people."""

    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data if isinstance(data, dict) else {}


class NoRoad(ValueError):
    """The places are real but no road joins them."""


def request_json(method, url, *, timeout=20, **kwargs):
    headers = {"User-Agent": settings.HTTP_USER_AGENT, "Accept": "application/json"}
    try:
        reply = session.request(method, url, timeout=timeout, headers=headers, **kwargs)
        data = reply.json()
    except (requests.RequestException, ValueError) as error:
        log.warning("%s failed: %s", url.split("?")[0], type(error).__name__)
        raise ServiceError("A map service did not answer. Try again in a minute.") from error
    if not reply.ok:
        log.warning("%s answered %s: %s", url.split("?")[0], reply.status_code, str(data)[:200])
        raise ServiceError("A map service could not complete the request.", data)
    return data
