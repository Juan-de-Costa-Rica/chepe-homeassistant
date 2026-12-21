"""The Chepe integration: lets a client's box set door codes and read shared devices through this Home Assistant.

The box cannot reach a client's Home Assistant (HA) from outside, so this
integration dials out to the box and keeps one connection open (`link.py`). The
box then asks it, over that connection, for the operations of
`modules/device-homeassistant/LINK.md` §3a. `allow.py` decides what is allowed:
only the locks the client ticked, only their own integration's code services, and
the state of the devices the client ticked to be read.
This file is the thin glue that gives those two modules HA's entity registry,
states and services, and wires the entry's life to the link's.

Status: written against HA's documented APIs and never run in a real HA. The wire
and the allow list are tested without HA (`integration/tests`); this file and
`config_flow.py` are not.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from .allow import Handler
from .const import CONF_ADDRESS, CONF_HOUSE, CONF_KEY, CONF_LOCKS, CONF_READS, CONF_SECRET, VERSION
from .link import Link, make_ssl_context



@dataclass
class Runtime:
    """What a loaded entry keeps: its link, the ticks last seen, and the state listener."""

    link: Link
    ticks: frozenset[str] = frozenset()
    unsub: Callable[[], None] | None = field(default=None)


type ChepeConfigEntry = ConfigEntry[Runtime]


class HassEnv:
    """`allow.Env` over a real HA: the time zone, the entity registry, states, services."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass

    @property
    def time_zone(self) -> str:
        return self._hass.config.time_zone

    def platform(self, entity_id: str) -> str | None:
        entry = er.async_get(self._hass).async_get(entity_id)
        return entry.platform if entry else None

    def device_id(self, entity_id: str) -> str | None:
        entry = er.async_get(self._hass).async_get(entity_id)
        return entry.device_id if entry else None

    def state(self, entity_id: str) -> dict | None:
        st = self._hass.states.get(entity_id)
        if st is None:
            return None
        return {
            "entity_id": st.entity_id,
            "state": st.state,
            "attributes": dict(st.attributes),
            "last_changed": st.last_changed.isoformat(),
            "last_updated": st.last_updated.isoformat(),
        }

    def battery(self, entity_id: str) -> float | None:
        registry = er.async_get(self._hass)
        entry = registry.async_get(entity_id)
        if entry is None or not entry.device_id:
            return None
        for other in er.async_entries_for_device(registry, entry.device_id):
            if other.domain != "sensor" or (other.device_class or other.original_device_class) != "battery":
                continue
            st = self._hass.states.get(other.entity_id)
            try:
                pct = float(st.state) if st else None
            except ValueError:
                return None
            # NaN or infinity would not survive the JSON line to the box.
            return pct if pct is not None and math.isfinite(pct) else None
        return None

    async def call_service(self, domain: str, service: str, data: dict, return_response: bool) -> Any:
        return await self._hass.services.async_call(
            domain, service, data, blocking=True, return_response=return_response
        )


def _locks(hass: HomeAssistant, ticked: frozenset[str]) -> list[dict]:
    """The `locks` list of `hello`: each ticked lock HA still knows, with its state."""
    registry = er.async_get(hass)
    out = []
    for entity_id in sorted(ticked):
        reg = registry.async_get(entity_id)
        if reg is None:
            continue
        st = hass.states.get(entity_id)
        out.append(
            {
                "entity_id": entity_id,
                "name": (st.name if st else None) or reg.name or reg.original_name or entity_id,
                "platform": reg.platform,
                "device_id": reg.device_id or "",
                "state": st.state if st else "unavailable",
            }
        )
    return out


async def async_setup_entry(hass: HomeAssistant, entry: ChepeConfigEntry) -> bool:
    """Start the link for this entry. It returns at once; the link connects in the background."""

    def ticked() -> frozenset[str]:
        return frozenset(entry.options.get(CONF_LOCKS, []))

    def reads() -> frozenset[str]:
        # The box polls these with `state`; no state listener, so no line goes out on their change.
        return frozenset(entry.options.get(CONF_READS, []))

    def describe() -> dict:
        return {
            "ha_version": HA_VERSION,
            "version": VERSION,
            "ops": list(Handler.OPS),
            "time_zone": hass.config.time_zone,
            "locks": _locks(hass, ticked()),
        }

    @callback
    def on_paired(key: str, house: str) -> None:
        # The key must reach disk now: the box keeps only its hash, so a lost key
        # means a new pairing code.
        data = {k: v for k, v in entry.data.items() if k != CONF_SECRET}
        hass.config_entries.async_update_entry(entry, data={**data, CONF_KEY: key, CONF_HOUSE: house})

    @callback
    def on_unauthorized() -> None:
        entry.async_start_reauth(hass)

    link = Link(
        entry.data[CONF_ADDRESS],
        secret=entry.data.get(CONF_SECRET) or None,
        key=entry.data.get(CONF_KEY) or None,
        handler=Handler(HassEnv(hass), ticked, reads),
        describe=describe,
        on_paired=on_paired,
        on_unauthorized=on_unauthorized,
        # Loading the CA store blocks, so it is built off the loop.
        ssl_context=await hass.async_add_executor_job(make_ssl_context),
    )
    rt = Runtime(link=link, ticks=ticked())
    entry.runtime_data = rt

    @callback
    def on_state(event: Event[EventStateChangedData]) -> None:
        entry.async_create_background_task(hass, link.notify_locks(), "chepe notify locks")

    def retrack() -> None:
        if rt.unsub:
            rt.unsub()
            rt.unsub = None
        ids = sorted(rt.ticks)
        if ids:
            rt.unsub = async_track_state_change_event(hass, ids, on_state)

    async def options_changed(hass: HomeAssistant, entry: ChepeConfigEntry) -> None:
        # Any entry update lands here, the key save included; act only on new ticks.
        if ticked() != rt.ticks:
            rt.ticks = ticked()
            retrack()
            await link.notify_locks()

    async def stop() -> None:
        if rt.unsub:
            rt.unsub()
            rt.unsub = None
        await link.stop()

    retrack()
    entry.async_on_unload(entry.add_update_listener(options_changed))
    entry.async_on_unload(stop)
    link.start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ChepeConfigEntry) -> bool:
    """Stop the link. The `async_on_unload` callbacks above do the work."""
    return True
