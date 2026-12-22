"""The glue against Home Assistant's own code: the setup and Configure screens, the 0.4.0 entry move, names and areas.

These tests start a real Home Assistant core (no screens, no network) with real
registries and the real flow manager, with this integration and a tiny fake hub
as custom components. They skip where `homeassistant` is not installed, so the
plain run (`python3 -m unittest` in `integration/`) passes without it. To run them,
use a Python that has Home Assistant, for example a venv made with
`uv venv --python 3.14 V && uv pip install --python V/bin/python homeassistant==2026.12.2`,
then `V/bin/python -m unittest tests.test_ha` in `integration/`.
"""

import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest

try:
    from homeassistant import bootstrap, loader
    from homeassistant.config_entries import ConfigEntries, ConfigEntry, ConfigEntryState
    from homeassistant.core import HomeAssistant
    from homeassistant.data_entry_flow import FlowResultType
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import config_validation as cv
    from homeassistant.setup import async_setup_component
    import probatio
except ImportError:  # the plain run has no Home Assistant
    HomeAssistant = None

from share import READ_KINDS

HERE = os.path.dirname(os.path.abspath(__file__))
COMPONENT = os.path.join(HERE, "..", "custom_components", "chepe")
CODE = "chepe1:https://127.0.0.1:9/h/AB#" + "A" * 32

# A hub integration that only owns the test's devices.
FAKE_HUB = {
    "manifest.json": json.dumps(
        {"domain": "fakehub", "name": "Fake hub", "codeowners": [], "documentation": "https://example.com",
         "iot_class": "local_polling", "version": "1.0.0", "requirements": [], "dependencies": [], "config_flow": True}
    ),
    "config_flow.py": "from homeassistant.config_entries import ConfigFlow\n\n\n"
    "class Flow(ConfigFlow, domain='fakehub'):\n    VERSION = 1\n",
    "__init__.py": "async def async_setup_entry(hass, entry):\n    return True\n\n"
    "async def async_unload_entry(hass, entry):\n    return True\n",
}


@unittest.skipIf(HomeAssistant is None, "Home Assistant is not installed here")
class HATest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # HA finds custom integrations as the Python package `custom_components`,
        # first on sys.path; the repo's own folder would hide the fake hub.
        cls.root = tempfile.mkdtemp(prefix="chepe-ha-")
        comps = os.path.join(cls.root, "custom_components")
        shutil.copytree(COMPONENT, os.path.join(comps, "chepe"), ignore=shutil.ignore_patterns("__pycache__"))
        os.makedirs(os.path.join(comps, "fakehub"))
        for name, body in FAKE_HUB.items():
            with open(os.path.join(comps, "fakehub", name), "w") as f:
                f.write(body)
        for name in [m for m in sys.modules if m == "custom_components" or m.startswith("custom_components.")]:
            del sys.modules[name]
        sys.path.insert(0, cls.root)

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(cls.root)
        shutil.rmtree(cls.root, ignore_errors=True)

    async def asyncSetUp(self):
        logging.getLogger("homeassistant").setLevel(logging.ERROR)
        logging.getLogger("custom_components.chepe.link").setLevel(logging.CRITICAL)
        self.dir = tempfile.mkdtemp(prefix="chepe-ha-config-")
        hass = self.hass = HomeAssistant(self.dir)
        await hass.config.async_set_time_zone("America/Costa_Rica")
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        self.assertTrue(await bootstrap.async_load_base_functionality(hass))
        self.assertTrue(await async_setup_component(hass, "persistent_notification", {}))
        await hass.async_start()
        await self.house()

    async def asyncTearDown(self):
        for e in self.hass.config_entries.async_entries():
            if e.state is ConfigEntryState.LOADED:
                await self.hass.config_entries.async_unload(e.entry_id)
        await self.hass.async_stop(force=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    async def house(self):
        """A house: a lock, an AC, three bulbs, two TVs with a remote each, a sensor alone; areas; one owner's name."""
        hass = self.hass
        hub = ConfigEntry(domain="fakehub", title="hub", data={}, options={}, source="user", version=1,
                          minor_version=1, unique_id="hub", discovery_keys={}, subentries_data=None)
        await hass.config_entries.async_add(hub)
        areas = ar.async_get(hass)
        living, bedroom = areas.async_create("Living room"), areas.async_create("Bedroom")
        devs, ents = dr.async_get(hass), er.async_get(hass)
        self.dev = {}

        def device(key, name, area=None, by_user=None):
            d = devs.async_get_or_create(config_entry_id=hub.entry_id, identifiers={("fakehub", key)}, name=name)
            if area or by_user:
                d = devs.async_update_device(d.id, area_id=area, name_by_user=by_user)
            self.dev[key] = d.id
            return d.id

        def ent(domain, key, dev, state, *, main=True, category=None, name=None, attrs=None):
            e = ents.async_get_or_create(domain, "fakehub", key, device_id=dev, has_entity_name=True,
                                         original_name=None if main else key, entity_category=category,
                                         config_entry=hub)
            if name:
                e = ents.async_update_entity(e.entity_id, name=name)
            hass.states.async_set(e.entity_id, state, attrs or {})
            return e.entity_id

        self.lock = ent("lock", "front", device("lock", "Front door", living.id), "locked")
        ac = device("ac", "AC", living.id)
        self.ac = ent("climate", "ac", ac, "cool", attrs={"friendly_name": "AC", "temperature": 24})
        ent("switch", "ac_display", ac, "on", main=False, category=er.EntityCategory.CONFIG)
        ent("sensor", "ac_temp", ac, "25", main=False)
        self.bulbs = [ent("light", f"bulb_{i}", device(f"bulb{i}", f"Bulb {i}", bedroom.id), "on",
                          attrs={"friendly_name": f"Bulb {i}"}) for i in (1, 2, 3)]
        self.tvs = []
        for i in (1, 2):
            tv = device(f"tv{i}", f"TV {i}", by_user="Bedroom TV" if i == 2 else None)
            self.tvs.append(ent("media_player", f"tv_{i}", tv, "off", attrs={"friendly_name": f"TV {i}"}))
            ent("remote", f"tv_{i}_remote", tv, "off", main=False)
        ent("sensor", "door_temp", device("sensor", "Door sensor"), "21")
        await hass.async_block_till_done()

    def notification(self):
        notes = self.hass.data.get("persistent_notification") or {}
        return (notes.get("chepe_shared") or {}).get("message")

    async def test_setup_picks_devices_and_tells_the_owner(self):
        flow = self.hass.config_entries.flow
        r = await flow.async_init("chepe", context={"source": "user"})
        r = await flow.async_configure(r["flow_id"], {"code": CODE})
        self.assertEqual((r["type"], r["step_id"]), (FlowResultType.FORM, "locks"))
        self.assertEqual([str(k) for k in r["data_schema"].schema], ["locks", "devices"])
        # What the screen gets, serialized as HA's flow view does it.
        fields = {f["name"]: f for f in probatio.to_field_list(r["data_schema"], custom_serializer=cv.custom_serializer)}
        self.assertEqual(fields["devices"]["selector"]["device"]["multiple"], True)
        self.assertEqual(fields["devices"]["selector"]["device"]["entity"][0]["domain"], list(READ_KINDS))
        self.assertEqual(fields["locks"]["selector"]["entity"]["domain"], ["lock"])
        picked = [self.dev[k] for k in ("ac", "bulb1", "tv1", "tv2", "sensor")]
        r = await flow.async_configure(r["flow_id"], {"locks": [self.lock], "devices": picked})
        self.assertEqual(r["type"], FlowResultType.CREATE_ENTRY)
        entry = r["result"]
        self.assertEqual(entry.minor_version, 2)
        self.assertEqual(entry.options["devices"], picked)
        self.assertEqual(entry.options["reads"], [self.ac, self.bulbs[0], *self.tvs])
        words = ("Chepe reads 4 devices: AC, Bulb 1, TV 1, Bedroom TV. It sets door codes on Front door. "
                 "It cannot read Door sensor: it has nothing Chepe can read.")
        self.assertEqual(r["description_placeholders"], {"summary": words})
        self.assertEqual(r["description"], "shared")
        self.assertEqual(self.notification(), words)

    async def test_configure_shows_the_devices_and_keeps_the_entities(self):
        entry = await self.entry_040()
        flow = self.hass.config_entries.options
        r = await flow.async_init(entry.entry_id)
        shown = self.shown(r)
        self.assertEqual(shown["devices"], [self.dev[k] for k in ("ac", "bulb1", "bulb2", "bulb3", "tv1", "tv2")])
        self.assertEqual(shown["locks"], [self.lock])
        r = await flow.async_configure(r["flow_id"], {"locks": [self.lock], "devices": shown["devices"][:-1]})
        self.assertEqual(r["type"], FlowResultType.CREATE_ENTRY)
        await self.hass.async_block_till_done()
        self.assertEqual(entry.options["reads"], [self.ac, *self.bulbs, self.tvs[0]])
        self.assertEqual(
            self.notification(),
            "Chepe reads 5 devices: AC, Bulb 1, Bulb 2, Bulb 3, TV 1. It sets door codes on Front door.",
        )

    @staticmethod
    def shown(result):
        """The lists a form shows filled in, by field."""
        return {str(k): (k.description or {}).get("suggested_value") for k in result["data_schema"].schema}

    async def test_the_owner_can_empty_the_device_list(self):
        entry = await self.entry_040()
        flow = self.hass.config_entries.options
        r = await flow.async_init(entry.entry_id)
        r = await flow.async_configure(r["flow_id"], {"locks": [self.lock]})
        self.assertEqual(r["type"], FlowResultType.CREATE_ENTRY)
        await self.hass.async_block_till_done()
        self.assertEqual((entry.options["devices"], entry.options["reads"]), ([], []))
        self.assertEqual(self.notification(), "Chepe reads no devices. It sets door codes on Front door.")

    async def test_a_downgrade_and_back_still_shows_the_devices(self):
        entry = await self.entry_040()
        # 0.4.0's Configure saved its options over the 1.2 entry: no devices.
        self.hass.config_entries.async_update_entry(entry, options={"locks": [self.lock], "reads": [self.ac, self.tvs[0]]})
        await self.hass.async_block_till_done()
        r = await self.hass.config_entries.options.async_init(entry.entry_id)
        self.assertEqual(self.shown(r)["devices"], [self.dev["ac"], self.dev["tv1"]])

    async def test_a_shared_entity_with_no_device_is_named_when_it_goes(self):
        self.hass.states.async_set("input_boolean.guest_home", "on", {"friendly_name": "Guest home"})
        entry = await self.entry_040(extra=["input_boolean.guest_home"])
        self.assertIn("input_boolean.guest_home", entry.options["reads"], "the move keeps it")
        flow = self.hass.config_entries.options
        r = await flow.async_init(entry.entry_id)
        r = await flow.async_configure(r["flow_id"], {"locks": [self.lock], "devices": self.shown(r)["devices"]})
        await self.hass.async_block_till_done()
        self.assertNotIn("input_boolean.guest_home", entry.options["reads"])
        self.assertTrue(self.notification().endswith("It no longer reads Guest home: it is part of no device."),
                        self.notification())

    async def test_a_removed_device_is_counted_and_a_picked_lock_is_not(self):
        entry = await self.entry_040()
        flow = self.hass.config_entries.options
        r = await flow.async_init(entry.entry_id)
        picked = [*self.shown(r)["devices"], self.dev["lock"]]
        dr.async_get(self.hass).async_remove_device(self.dev["tv2"])
        # HA's registry drops the device's entities (entity_registry.py, the device "remove" event), and their
        # platform then drops each state; this test house has no platform, so the test drops it.
        self.hass.states.async_remove(self.tvs[1])
        await self.hass.async_block_till_done()
        r = await flow.async_configure(r["flow_id"], {"locks": [self.lock], "devices": picked})
        await self.hass.async_block_till_done()
        self.assertEqual(
            self.notification(),
            "Chepe reads 5 devices: AC, Bulb 1, Bulb 2, Bulb 3, TV 1. It sets door codes on Front door. "
            "1 device you picked is no longer in Home Assistant.",
        )

    async def entry_040(self, extra=()):
        """A config entry as 0.4.0 saved it: version 1.1, read entity ids, no devices."""
        entry = ConfigEntry(
            domain="chepe", title="Chepe", source="user", version=1, minor_version=1, unique_id="https://127.0.0.1:9/h/AB",
            data={"address": "https://127.0.0.1:9/h/AB", "key": "k", "house": "h"},
            options={"locks": [self.lock], "reads": [self.ac, *self.bulbs, *self.tvs, *extra]},
            discovery_keys={}, subentries_data=None,
        )
        await self.hass.config_entries.async_add(entry)
        await self.hass.async_block_till_done()
        return entry

    async def test_a_040_entry_moves_to_devices_with_no_step(self):
        entry = await self.entry_040()
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(entry.minor_version, 2)
        self.assertEqual(entry.options["reads"], [self.ac, *self.bulbs, *self.tvs], "the same entities stay shared")
        self.assertEqual(entry.options["devices"], [self.dev[k] for k in ("ac", "bulb1", "bulb2", "bulb3", "tv1", "tv2")])
        self.assertIsNone(self.notification(), "a move tells nothing: the owner did nothing")

    async def test_readable_and_state_carry_the_owner_name_and_the_area(self):
        entry = await self.entry_040()
        handler = entry.runtime_data.link._handler
        got = {d["entity_id"]: d for d in await handler({"op": "readable"})}
        self.assertEqual(
            {k: got[self.ac][k] for k in ("name", "owner_named", "area", "domain", "state")},
            {"name": "AC", "owner_named": False, "area": "Living room", "domain": "climate", "state": "cool"},
        )
        self.assertEqual((got[self.tvs[1]]["name"], got[self.tvs[1]]["owner_named"], got[self.tvs[1]]["area"]),
                         ("Bedroom TV", True, ""))
        self.assertEqual(got[self.bulbs[2]]["area"], "Bedroom")
        st = await handler({"op": "state", "entity_id": self.tvs[1]})
        self.assertEqual((st["state"], st["name"], st["owner_named"]), ("off", "Bedroom TV", True))
        lock = await handler({"op": "state", "entity_id": self.lock})
        self.assertEqual((lock["state"], lock["area"]), ("locked", "Living room"))


if __name__ == "__main__":
    unittest.main()
