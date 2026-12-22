"""The integration's allow list and its operations, with no Home Assistant in it.

The box sends `call` lines (`LINK.md` §3a). This module decides, by code, what the
client's Home Assistant (HA) may do for them, and does it through a small `Env`
that the glue in `__init__.py` fills from HA. Nothing here trusts the box:

- every `entity_id` must be a lock the client ticked, except that `state` also
  answers for a device the client ticked to be read, and `readable` lists those;
- a service call runs only in that lock's own integration domain (its entity
  registry `platform`), and only for a service whose name contains `code`, so
  `lock.unlock` and every other device stay out of reach, and a device ticked to
  be read is never changed;
- the service data is built here from named arguments, never passed through;
- `config` answers the time zone only, and `battery` the percent of the ticked
  lock's own battery sensor only. No templates, no other reads;
- `readable` and each `state` carry the device's name (the owner's own first),
  whether the owner gave it, and its area's name.

Example::

    handler = Handler(env, ticked=lambda: {"lock.front_door"}, reads=lambda: {"climate.living_room"})
    await handler({"op": "state", "entity_id": "lock.front_door"})
    # -> {"entity_id": "lock.front_door", "state": "locked", ...}
    await handler({"op": "readable"})
    # -> [{"entity_id": "climate.living_room", "name": "Living room AC", "owner_named": False,
    #      "area": "Living room", "domain": "climate", ...}]
    await handler({"op": "add_code", "integration": "schlage", "service": "unlock", ...})
    # -> raises CallError("not allowed")

>>> import asyncio
>>> class E:
...     time_zone = "America/Costa_Rica"
>>> asyncio.run(Handler(E(), lambda: set())({"op": "config"}))
{'time_zone': 'America/Costa_Rica'}
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Callable, Iterable, Protocol

try:  # loaded as part of the package inside HA
    from .link import CallError
except ImportError:  # loaded on its own by the tests, beside link.py
    from link import CallError  # type: ignore[no-redef]

_ENTITY_RE = re.compile(r"^lock\.[a-z0-9_]{1,64}$")
_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_ANY_ENTITY_RE = re.compile(r"^[a-z0-9_]{1,64}\.[a-z0-9_]{1,255}$")
# Attributes that carry a token to fetch a picture or a stream from HA: a device
# ticked to be read gives its state, not a way into HA.
_HIDDEN_ATTRS = frozenset({"access_token", "entity_picture", "entity_picture_local"})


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

    def about(self, entity_id: str) -> dict | None:
        """`{name, owner_named, area}` of the entity, by `share.display_name` and its area's name ("" for none); None when HA does not know it."""

    async def call_service(self, domain: str, service: str, data: dict, return_response: bool) -> Any:
        """Run a service and wait for it; with `return_response`, return its answer."""


class Handler:
    """Answers `call` messages: the allow list, then the operation.

    Inputs: `env` (see `Env`); `ticked`, a function that returns the lock entity
    ids the client has ticked right now; and `reads`, the same for the devices of
    any kind ticked to be read and never changed. Both are read on every call, so
    a change in HA's Configure holds at once.

    Calling the handler with a `call` message returns the `result`, or raises
    `CallError` with one plain line (`not allowed`, `unknown lock`, `unknown
    device`, `offline`).
    Any other error HA raises passes on with HA's own message.
    """

    #: Every op this build serves, sent in `hello` (`LINK.md` §3). A new op is added
    #: here and in `__call__` together; the box asks a house only for listed ops.
    OPS = ("config", "entities", "device_id", "state", "battery", "get_codes", "add_code", "delete_code", "readable")

    #: The lines this build sends on its own, listed in `hello` as `pushes`: `state`
    #: when a shared entity changes (see `pushed`). A box that sees it stops polling.
    PUSHES = ("state",)

    def __init__(
        self, env: Env, ticked: Callable[[], Iterable[str]], reads: Callable[[], Iterable[str]] = lambda: ()
    ) -> None:
        self._env = env
        self._ticked = ticked
        self._reads = reads

    async def __call__(self, msg: dict) -> Any:
        op = msg.get("op")
        if op == "config":
            return {"time_zone": self._env.time_zone}
        if op == "entities":
            integration = _name(msg.get("integration"))
            return [e for e in sorted(self._ticked()) if self._env.platform(e) == integration]
        if op == "readable":
            return self._readable()
        if op == "state" and self._is_read(msg.get("entity_id")):
            return self._read_state(msg["entity_id"])
        entity = self._lock(msg.get("entity_id"))
        if op == "device_id":
            return self._env.device_id(entity) or ""
        if op == "state":
            return self._named(entity, self._env.state(entity))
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

    def pushed(self, entity: Any) -> dict | None:
        """The body of the `state` line to push when `entity` changed, or None to push nothing.

        It is what the `state` op answers for that entity, under the same allow
        rule: a ticked lock, or a device ticked to be read (its picture and stream
        tokens left out). Any other entity, or one HA no longer knows, gives None.

        >>> class E:
        ...     def state(self, e): return {"entity_id": e, "state": "off", "attributes": {}}
        ...     def about(self, e): return None
        >>> Handler(E(), lambda: set(), lambda: {"climate.ac"}).pushed("climate.ac")["state"]
        'off'
        >>> Handler(E(), lambda: set(), lambda: set()).pushed("climate.ac") is None
        True
        """
        if self._is_read(entity):
            try:
                return self._read_state(entity)
            except CallError:
                return None
        if isinstance(entity, str) and _ENTITY_RE.match(entity) and entity in set(self._ticked()):
            return self._named(entity, self._env.state(entity))
        return None

    def _named(self, entity: str, st: dict | None) -> dict | None:
        """The state body with the device's `name`, `owner_named` and `area` beside HA's fields (0.5.0 on)."""
        if st is None:
            return None
        return {**st, **_names(self._env.about(entity), entity)}

    def _is_read(self, entity: Any) -> bool:
        """True for a device ticked to be read that is not also a ticked lock."""
        return (
            isinstance(entity, str)
            and bool(_ANY_ENTITY_RE.match(entity))
            and entity not in set(self._ticked())
            and entity in set(self._reads())
        )

    def _read_state(self, entity: str) -> dict:
        """The state of a device ticked to be read, without its picture or stream token."""
        st = self._env.state(entity)
        if st is None:
            raise CallError("unknown device")
        attrs = {str(k): _plain(v) for k, v in (st.get("attributes") or {}).items() if k not in _HIDDEN_ATTRS}
        return self._named(entity, {**st, "attributes": attrs})

    def _readable(self) -> list[dict]:
        """Each device ticked to be read that HA still knows, with its name, device and state word."""
        out = []
        for entity in sorted(set(self._reads())):
            if not _ANY_ENTITY_RE.match(entity):
                continue
            st = self._env.state(entity)
            if st is None and self._env.platform(entity) is None:
                continue
            about = self._env.about(entity)
            if about is None:
                friendly = ((st or {}).get("attributes") or {}).get("friendly_name")
                about = {"name": friendly}
            out.append(
                {
                    "entity_id": entity,
                    **_names(about, entity),
                    "domain": entity.split(".", 1)[0],
                    "device_id": self._env.device_id(entity) or "",
                    "state": st.get("state") if st else "unavailable",
                }
            )
        return out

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


def _names(about: dict | None, entity: str) -> dict:
    """`name`, `owner_named` and `area` from an `Env.about` answer, each of a safe type."""
    about = about or {}
    name, area = about.get("name"), about.get("area")
    return {
        "name": name.strip() if isinstance(name, str) and name.strip() else entity,
        "owner_named": about.get("owner_named") is True,
        "area": area.strip() if isinstance(area, str) else "",
    }


def _plain(value: Any) -> Any:
    """A value the box's JSON reader takes: NaN and infinity become None, keys strings.

    Any device's attributes may hold them; one bare NaN on the line would make the
    box drop the whole reply. Other odd values go out as text (`link.py` `default=str`).
    """
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(v) for v in value]
    return value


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
