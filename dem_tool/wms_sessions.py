"""Request-scoped workspace bridge to owner-isolated WMS API sessions."""

from contextlib import contextmanager
from contextvars import ContextVar

from dem_bot import wms_sessions as bot_wms_sessions

request_owner = ContextVar("dem_tool_wms_request_owner", default=None)
# Only the compatibility entry point uses a process default. New HTTP handlers
# bind a controller per request, so multiple apps/tests cannot exchange owners.
_UNBOUND = object()
_request_controller = ContextVar("dem_tool_wms_controller", default=_UNBOUND)
_controller = None


def configure(controller):
    """Legacy setup hook; new application composition uses controller_scope."""
    global _controller
    _controller = controller


@contextmanager
def controller_scope(controller):
    """Bind one application's controller without changing another request."""
    token = _request_controller.set(controller)
    try:
        yield
    finally:
        _request_controller.reset(token)


def _owner():
    controller = _request_controller.get()
    if controller is _UNBOUND:
        controller = _controller
    if controller is None:
        raise ValueError("Phiên WMS desktop chưa sẵn sàng.")
    return controller.runtime.owner


@contextmanager
def _bot_owner():
    token = bot_wms_sessions.request_owner.set(_owner())
    try:
        yield
    finally:
        bot_wms_sessions.request_owner.reset(token)


def personal():
    return request_owner.get() is not None


def credentials(site):
    with _bot_owner():
        return bot_wms_sessions.credentials(site)


def desktop_opener(site):
    with _bot_owner():
        return bot_wms_sessions.desktop_opener(site)


def browser_headers(site):
    with _bot_owner():
        return bot_wms_sessions.browser_headers(site)


def status(_owner_name):
    return bot_wms_sessions.status(_owner())


def available(site, owner=None):
    """A shared verified session can switch before the server reads a warehouse."""
    state = status(owner).get(site, {})
    return bool(state.get("connected") or state.get("can_switch"))


@contextmanager
def warehouse_scope(site):
    with _bot_owner():
        with bot_wms_sessions.warehouse_scope(site):
            yield


def cache_identity(site):
    with _bot_owner():
        return bot_wms_sessions.cache_identity(site)
