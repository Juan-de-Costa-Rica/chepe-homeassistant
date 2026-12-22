"""What the owner shares to be read, as devices, with no Home Assistant in it.

The owner picks devices in setup and in Configure; the box reads entities. This
module turns one into the other: for each picked device it shares the one main
entity of a kind the box judges (`READ_KINDS`), keeps an entity shared before so
the box's rows stay on the same entity, and moves an entry saved by 0.4.0 (entity
ids only) to devices. It also writes the name the box shows for a device and the
plain words the owner reads after Submit. The glue in `__init__.py` and
`config_flow.py` feeds it HA's entity and device registries as plain `Entity`
records; the rule is `modules/device-homeassistant/LINK.md` §4a.

Example::

    ents = {"dev-ac": [Entity("climate.ac", "dev-ac"), Entity("switch.ac_display", "dev-ac", category=True)]}
    resolve(["dev-ac"], (), ents.get).reads        # -> ["climate.ac"]

>>> main_entity([Entity("switch.tv_power", "d"), Entity("media_player.tv", "d")])
'media_player.tv'
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable

#: The kinds of entity the box reads, best first: a device's main entity is its
#: entity of the first kind here it has. A ceiling fan with a light is a fan, an
#: AC with a display switch is a climate, a TV with a power switch is a media player.
READ_KINDS = ("lock", "climate", "water_heater", "fan", "cover", "media_player", "light", "switch")


@dataclass(frozen=True)
class Entity:
    """One entity of a device, as the entity registry has it.

    `category` is true for a config or diagnostic entity, `hidden` when someone hid
    it, `disabled` when it is off in HA (then it has no state). `main` is true when
    the integration names it as the device's main feature (HA's
    `has_entity_name` with no `original_name`).
    """

    entity_id: str
    device_id: str | None = None
    category: bool = False
    hidden: bool = False
    disabled: bool = False
    main: bool = False

    @property
    def domain(self) -> str:
        """The part of the entity id before the dot."""
        return self.entity_id.split(".", 1)[0]


@dataclass
class Shared:
    """What a list of picked devices shares: the entity ids, and the devices with nothing to read."""

    reads: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def main_entity(entities: Iterable[Entity]) -> str | None:
    """The one entity of a device the box reads, or None when it has none of `READ_KINDS`.

    Disabled entities never count. Among the rest: the best kind first, then a
    primary entity over a config or diagnostic one, a shown one over a hidden one,
    the device's main feature over a side one, then the entity id, so the pick is
    the same on every run.
    """
    ranked = sorted(
        (
            (READ_KINDS.index(e.domain), e.category, e.hidden, not e.main, e.entity_id)
            for e in entities
            if not e.disabled and e.domain in READ_KINDS
        )
    )
    return ranked[0][-1] if ranked else None


def resolve(
    devices: Iterable[str],
    kept: Iterable[str],
    entities_of: Callable[[str], list[Entity] | None],
    loose: Iterable[str] = (),
) -> Shared:
    """The entities shared for the picked devices.

    `kept` are the entity ids shared before. A device that still has one of them
    (enabled) keeps it, whatever its kind, so an entity the box already writes rows
    for stays the same; else the device gives its `main_entity`. A device that has
    none, or HA no longer knows, is named in `skipped`. `loose` are entity ids with
    no device, shared by an older version, that stay shared as they are.

    >>> ents = {"d1": [Entity("light.a", "d1"), Entity("light.b", "d1", main=True)], "d2": [Entity("sensor.t", "d2")]}
    >>> resolve(["d1", "d2"], (), ents.get)
    Shared(reads=['light.b'], skipped=['d2'])
    >>> resolve(["d1"], ["light.a"], ents.get).reads
    ['light.a']
    """
    kept = set(kept)
    out = Shared()
    for device in dict.fromkeys(devices):
        ents = [e for e in entities_of(device) or [] if not e.disabled]
        here = sorted(e.entity_id for e in ents if e.entity_id in kept)
        if not here and (main := main_entity(ents)):
            here = [main]
        if here:
            out.reads.extend(e for e in here if e not in out.reads)
        else:
            out.skipped.append(device)
    out.reads.extend(e for e in dict.fromkeys(loose) if e not in out.reads)
    return out


def migrate(reads: Iterable[str], device_of: Callable[[str], str | None]) -> tuple[list[str], list[str]]:
    """Turn 0.4.0's read entity ids into (devices, loose entities).

    Each entity's device is picked; an entity with no device, or one HA no longer
    knows, stays as a loose entity. The entities shared stay the same: `resolve`
    with these devices, the old reads as `kept` and the loose ones gives them back.

    >>> migrate(["climate.ac", "light.a", "light.b", "input_boolean.x"], {"climate.ac": "d1", "light.a": "d2", "light.b": "d2"}.get)
    (['d1', 'd2'], ['input_boolean.x'])
    """
    devices: list[str] = []
    loose: list[str] = []
    for entity in reads:
        device = device_of(entity)
        if device:
            if device not in devices:
                devices.append(device)
        elif entity not in loose:
            loose.append(entity)
    return devices, loose


def display_name(
    device_by_user: str | None,
    entity_by_user: str | None,
    friendly: str | None,
    device_name: str | None,
    entity_id: str,
) -> tuple[str, bool]:
    """The name the box shows for a shared device, and whether the owner gave it.

    The owner's own name wins: the device's `name_by_user`, then the entity's own
    name set in HA. Else HA's: the entity's friendly name, the device's name, the
    entity id.

    >>> display_name(None, None, "Bulb 1", "Bulb", "light.bulb_1")
    ('Bulb 1', False)
    >>> display_name("Kitchen lamp", None, "Bulb 1", "Bulb", "light.bulb_1")
    ('Kitchen lamp', True)
    """
    for name, own in ((device_by_user, True), (entity_by_user, True), (friendly, False), (device_name, False)):
        if isinstance(name, str) and name.strip():
            return name.strip(), own
    return entity_id, False


def summary(
    devices: list[str], skipped: list[str], locks: list[str], dropped: list[str] = (), gone: int = 0, cap: int = 0
) -> str:
    """The words the owner reads after Submit: what Chepe reads and where it sets codes.

    `dropped` names what an older version shared that is part of no device, which
    the device list cannot show, so it is shared no more. `gone` counts picked
    devices Home Assistant no longer has. `cap`, when set, is how many devices the
    box reads at most: the caller sets it only when more are shared.

    >>> summary(["Living room AC", "TV"], [], ["Front door"])
    'Chepe reads 2 devices: Living room AC, TV. It sets door codes on Front door.'
    >>> summary([], ["Hall sensor"], [])
    'Chepe reads no devices. It cannot read Hall sensor: it has nothing Chepe can read.'
    """
    if devices:
        n = len(devices)
        words = [f"Chepe reads {n} device{'' if n == 1 else 's'}: {', '.join(devices)}."]
    else:
        words = ["Chepe reads no devices."]
    if locks:
        words.append(f"It sets door codes on {', '.join(locks)}.")
    if skipped:
        words.append(f"It cannot read {', '.join(skipped)}: {'it has' if len(skipped) == 1 else 'they have'} nothing Chepe can read.")
    if dropped:
        words.append(f"It no longer reads {', '.join(dropped)}: {'it is' if len(dropped) == 1 else 'they are'} part of no device.")
    if gone:
        words.append(f"{gone} device{' you picked is' if gone == 1 else 's you picked are'} no longer in Home Assistant.")
    if cap:
        words.append(f"The box reads the first {cap} of them.")
    return " ".join(words)
