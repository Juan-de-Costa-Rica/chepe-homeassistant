"""The integration's allow list and the seven operations, with no Home Assistant in it.

The box sends `call` lines (`LINK.md` §3a). This module decides, by code, what the
client's Home Assistant (HA) may do for them, and does it through a small `Env`
that the glue in `__init__.py` fills from HA. Nothing here trusts the box:

- every `entity_id` must be a lock the client ticked;
- a service call runs only in that lock's own integration domain (its entity
  registry `platform`), and only for a service whose name contains `code`, so
  `lock.unlock` and every other device stay out of reach;
- the service data is built here from named arguments, never passed through;
- `config` answers the time zone only, and `battery` the percent of the ticked
  lock's own battery sensor only. No templates, no other reads.

Example::

    handler = Handler(env, ticked=lambda: {"lock.front_door"})
    await handler({"op": "state", "entity_id": "lock.front_door"})
    # -> {"entity_id": "lock.front_door", "state": "locked", ...}
    await handler({"op": "add_code", "integration": "schlage", "service": "unlock", ...})
    # -> raises CallError("not allowed")

>>> import asyncio
>>> class E:
...     time_zone = "America/Costa_Rica"
>>> asyncio.run(Handler(E(), lambda: set())({"op": "config"}))
{'time_zone': 'America/Costa_Rica'}
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Callable, Iterable, Protocol

try:  # loaded as part of the package inside HA
    from .link import CallError
except ImportError:  # loaded on its own by the tests, beside link.py
    from link import CallError  # type: ignore[no-redef]

_ENTITY_RE = re.compile(r"^lock\.[a-z0-9_]{1,64}$")
_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")


class Env(Protocol):
    """What the handler needs from HA. The glue implements it; tests fake it."""

    time_zone: str

    def platform(self, entity_id: str) -> str | None:
        """The entity registry `platform` (the integration domain), or None."""

    def device_id(self, entity_id: str) -> str | None:
        """The HA device id of the entity, or None."""

    def state(self, entity_id: str) -> dict | None:
        """`{entity_id, state, attributes, last_changed, last_updated}` as JSON-safe values, or None."""

    def battery(self, entity_id: str) -> float | None:
        """The percent of the battery sensor on the lock's own device, or None when it has none or it reads no number."""

    async def call_service(self, domain: str, service: str, data: dict, return_response: bool) -> Any:
        """Run a service and wait for it; with `return_response`, return its answer."""


class Handler:
    """Answers `call` messages: the allow list, then the operation.

    Inputs: `env` (see `Env`) and `ticked`, a function that returns the entity ids
    the client has ticked right now, read on every call so a change in HA's
    Configure holds at once.

    Calling the handler with a `call` message returns the `result`, or raises
    `CallError` with one plain line (`not allowed`, `unknown lock`, `offline`).
    Any other error HA raises passes on with HA's own message.
    """

    #: Every op this build serves, sent in `hello` (`LINK.md` §3). A new op is added
    #: here and in `__call__` together; the box asks a house only for listed ops.
    OPS = ("config", "entities", "device_id", "state", "battery", "get_codes", "add_code", "delete_code")

    def __init__(self, env: Env, ticked: Callable[[], Iterable[str]]) -> None:
        self._env = env
        self._ticked = ticked

    async def __call__(self, msg: dict) -> Any:
        op = msg.get("op")
        if op == "config":
            return {"time_zone": self._env.time_zone}
        if op == "entities":
            integration = _name(msg.get("integration"))
            return [e for e in sorted(self._ticked()) if self._env.platform(e) == integration]
        entity = self._lock(msg.get("entity_id"))
        if op == "device_id":
            return self._env.device_id(entity) or ""
        if op == "state":
            return self._env.state(entity)
        if op == "battery":
            return {"percent": self._env.battery(entity)}
        if op == "get_codes":
            data = {"entity_id": entity}
            return await self._service(msg, entity, data, True)
        if op == "add_code":
            name, code = _text(msg.get("name")), _text(msg.get("code"))
            data = {
                "entity_id": entity,
                "name": name,
                "code": code,
                "start_datetime": _when(msg.get("start")),
                "end_datetime": _when(msg.get("end")),
            }
            return await self._service(msg, entity, data, False)
        if op == "delete_code":
            data = {"entity_id": entity, "name": _text(msg.get("name"))}
            return await self._service(msg, entity, data, False)
        raise CallError("not allowed")

    def _lock(self, entity: Any) -> str:
        """The entity id when it is a ticked lock HA knows; else the plain refusal."""
        if not isinstance(entity, str) or not _ENTITY_RE.match(entity) or entity not in set(self._ticked()):
            raise CallError("not allowed")
        if self._env.platform(entity) is None:
            raise CallError("unknown lock")
        return entity

    async def _service(self, msg: dict, entity: str, data: dict, want_answer: bool) -> Any:
        domain, service = _name(msg.get("integration")), _name(msg.get("service"))
        if domain != self._env.platform(entity) or "code" not in service:
            raise CallError("not allowed")
        state = self._env.state(entity)
        if state is None or state.get("state") == "unavailable":
            raise CallError("offline")
        return await self._env.call_service(domain, service, data, want_answer)


def _name(value: Any) -> str:
    """A domain or service name, or the plain refusal."""
    if not isinstance(value, str) or not _NAME_RE.match(value):
        raise CallError("not allowed")
    return value


def _text(value: Any) -> str:
    """A non empty string argument, or the plain refusal."""
    if not isinstance(value, str) or not value or len(value) > 256:
        raise CallError("not allowed")
    return value


def _when(value: Any) -> str:
    """An RFC 3339 time with an offset, kept as the box wrote it; else the refusal."""
    try:
        parsed = datetime.fromisoformat(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise CallError("not allowed") from None
    if parsed.tzinfo is None:
        raise CallError("not allowed")
    return value
