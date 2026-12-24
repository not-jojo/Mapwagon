import logging
import time

import requests
from django.conf import settings

log = logging.getLogger("planner")
session = requests.Session()
CONNECT_S = 5  # a server that is up accepts a connection well within this
IDLE_S = 30
BUSY = {429, 502, 503, 504}
_last_used = 0.0


class ServiceError(Exception):
    """An outside map service failed. The message is safe to show to people."""

    def __init__(self, message, data=None, busy=False):
        super().__init__(message)
        self.data = data if isinstance(data, dict) else {}
        self.busy = busy  # worth asking again in a moment


class NoRoad(ValueError):
    """The places are real but no road joins them."""


def _fresh_session():
    """Forget connections that sat idle: a paused serverless instance misses that the other side hung up."""
    global _last_used
    now = time.time()
    if now - _last_used > IDLE_S:
        session.close()
    _last_used = now
    return session


def _send(method, url, **kwargs):
    try:
        return _fresh_session().request(method, url, **kwargs)
    except requests.Timeout:
        raise
    except requests.ConnectionError:  # dropped before any answer, so ask once more on a new connection
        return session.request(method, url, **kwargs)


def request_json(method, url, *, timeout=20, missing_ok=False, **kwargs):
    """The JSON a service answers with. With `missing_ok`, a page that does not exist is None instead of an error."""
    headers = {"User-Agent": settings.HTTP_USER_AGENT, "Accept": "application/json"}
    name = url.split("?")[0]
    try:
        reply = _send(method, url, timeout=(CONNECT_S, timeout), headers=headers, **kwargs)
    except requests.RequestException as error:
        log.warning("%s failed: %s", name, type(error).__name__)
        raise ServiceError("A map service did not answer. Try again in a minute.") from error
    if missing_ok and reply.status_code == 404:
        return None
    busy = reply.status_code in BUSY
    try:
        data = reply.json()
    except ValueError as error:
        log.warning("%s answered %s without JSON", name, reply.status_code)
        raise ServiceError("A map service did not answer. Try again in a minute.", busy=busy) from error
    if not reply.ok:
        log.warning("%s answered %s: %s", name, reply.status_code, str(data)[:200])
        raise ServiceError("A map service could not complete the request.", data, busy)
    return data
