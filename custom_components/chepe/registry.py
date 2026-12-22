"""HA's entity, device and area registries, read for `share.py`.

`share.py` holds the rules (which entity of a device the box reads, the name it
shows, the words after Submit) and knows no Home Assistant (HA). This file reads
HA's registries into its plain records, for the setup and Configure screens
(`config_flow.py`), the entry migration and the `about` read (`__init__.py`). It
only reads; nothing here changes a device or a registry.
"""

from __future__ import annotations

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import MAX_READS
from .share import Entity, Shared, display_name, resolve, summary

#: The id of the one notification that says what Chepe reads; a new one replaces it.
NOTIFICATION_ID = "chepe_shared"


def device_entities(hass: HomeAssistant, device_id: str) -> list[Entity] | None:
    """The entities of a device as `share.Entity` records, disabled ones included; None when HA does not know the device."""
    if dr.async_get(hass).async_get(device_id) is None:
        return None
    return [
        Entity(
            entity_id=e.entity_id,
            device_id=e.device_id,
            category=e.entity_category is not None,
            hidden=e.hidden_by is not None,
            disabled=e.disabled_by is not None,
            main=bool(e.has_entity_name) and e.original_name is None,
        )
        for e in er.async_entries_for_device(er.async_get(hass), device_id, include_disabled_entities=True)
    ]


def device_of(hass: HomeAssistant, entity_id: str) -> str | None:
    """The device id of an entity, or None when it has none or HA does not know it."""
    entry = er.async_get(hass).async_get(entity_id)
    return entry.device_id if entry and entry.device_id else None


def device_name(hass: HomeAssistant, device_id: str) -> str:
    """The name the owner sees for a device in HA: their own, else HA's, else its id."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return device_id
    return (device.name_by_user or device.name or device_id).strip() or device_id


def about(hass: HomeAssistant, entity_id: str) -> dict | None:
    """`{name, owner_named, area}` for one entity, by `share.display_name`; None when HA does not know it.

    The area is the entity's own when it has one, else its device's; "" for none.
    """
    entry = er.async_get(hass).async_get(entity_id)
    state = hass.states.get(entity_id)
    if entry is None and state is None:
        return None
    device = dr.async_get(hass).async_get(entry.device_id) if entry and entry.device_id else None
    friendly = state.attributes.get("friendly_name") if state else None
    name, own = display_name(
        device.name_by_user if device else None,
        entry.name if entry else None,
        friendly if isinstance(friendly, str) else None,
        device.name if device else None,
        entity_id,
    )
    area_id = (entry.area_id if entry else None) or (device.area_id if device else None)
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    return {"name": name, "owner_named": own, "area": area.name if area else ""}


def share(hass: HomeAssistant, devices: list[str], kept: list[str]) -> Shared:
    """The entities the picked devices share, keeping those in `kept`, by `share.resolve`."""
    return resolve(devices, kept, lambda d: device_entities(hass, d))


def tell(hass: HomeAssistant, shared: Shared, devices: list[str], locks: list[str], kept: list[str] = ()) -> str:
    """Write what Chepe reads in one HA notification, replacing the last one, and return the words.

    `devices` are the picked device ids, `locks` the ticked lock entity ids, and
    `kept` the entity ids shared before: one with no device that is no longer
    shared is named, since the device list never showed it. A picked device HA no
    longer has is counted, not named: HA keeps no name for it. A picked device
    that holds a ticked lock is left out of the count, since the lock is named.
    """
    known = dr.async_get(hass)
    gone = [d for d in devices if known.async_get(d) is None]
    lock_devices = {device_of(hass, e) for e in locks}
    names = [device_name(hass, d) for d in devices if d not in shared.skipped and d not in lock_devices]
    lock_names = [(about(hass, e) or {}).get("name") or e for e in locks]
    entities = er.async_get(hass)
    # An entity of a removed device is gone from the registry too: the gone count covers it, not "part of no device".
    dropped = [
        (about(hass, e) or {}).get("name") or e
        for e in kept
        if e not in shared.reads and device_of(hass, e) is None and (entities.async_get(e) or hass.states.get(e))
    ]
    skipped = [device_name(hass, d) for d in shared.skipped if d not in gone]
    words = summary(names, skipped, lock_names, dropped, gone=len(gone), cap=MAX_READS if len(shared.reads) > MAX_READS else 0)
    persistent_notification.async_create(hass, words, title="Chepe", notification_id=NOTIFICATION_ID)
    return words
