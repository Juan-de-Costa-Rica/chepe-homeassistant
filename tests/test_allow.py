"""The allow list: what the box may ask of a client's Home Assistant, and what it may not."""

import unittest

import allow
import link


class FakeEnv:
    """A tiny Home Assistant: two locks of one brand, one of another, an AC, a bulb and a TV."""

    time_zone = "America/Costa_Rica"

    def __init__(self):
        self.platforms = {
            "lock.front": "schlage",
            "lock.back": "schlage",  # not ticked
            "lock.zw": "zwave_js",
        }
        self.states = {e: {"entity_id": e, "state": "locked", "attributes": {}, "last_changed": "x"} for e in self.platforms}
        self.platforms.update({"climate.living_room": "demo", "light.bulb": "demo", "media_player.tv": "demo"})
        self.states["climate.living_room"] = {"entity_id": "climate.living_room", "state": "cool",
                                              "attributes": {"friendly_name": "Living room AC", "temperature": 24},
                                              "last_changed": "x"}
        # light.bulb has a registry entry and no state: HA knows it and has not loaded it.
        self.states["media_player.tv"] = {"entity_id": "media_player.tv", "state": "off",
                                          "attributes": {"friendly_name": "TV", "entity_picture": "/api/x?token=t",
                                                         "entity_picture_local": "/api/y?token=t",
                                                         "access_token": "t", "volume": float("nan"),
                                                         "sources": {("a", 1): float("inf")}}, "last_changed": "x"}
        self.calls = []

    def platform(self, entity_id):
        return self.platforms.get(entity_id)

    def device_id(self, entity_id):
        return "dev-" + entity_id if entity_id in self.platforms else None

    def state(self, entity_id):
        return self.states.get(entity_id)

    def about(self, entity_id):
        # The AC carries the owner's own name; the TV has nothing to say, as an Env that knows no names.
        return {
            "lock.front": {"name": "Front door", "owner_named": False, "area": "Entry"},
            "lock.back": {"name": "Back door", "owner_named": False, "area": ""},
            "climate.living_room": {"name": "Big AC", "owner_named": True, "area": "Living room"},
            "light.bulb": {"name": " Bulb ", "area": None},
        }.get(entity_id)

    def battery(self, entity_id):
        return 62.0 if entity_id == "lock.front" else None

    async def call_service(self, domain, service, data, return_response):
        self.calls.append((domain, service, data, return_response))
        return {"codes": []} if return_response else None


WINDOW = {"start": "2026-12-01T15:00:00-06:00", "end": "2026-12-05T11:00:00-06:00"}


class HandlerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = FakeEnv()
        self.ticked = {"lock.front", "lock.zw"}
        self.reads = set()
        self.h = allow.Handler(self.env, lambda: self.ticked, lambda: self.reads)

    async def refused(self, msg, why="not allowed"):
        with self.assertRaises(link.CallError) as cm:
            await self.h(msg)
        self.assertEqual(str(cm.exception), why)
        self.assertEqual(self.env.calls, [], "no service may run on a refusal")

    async def test_reads(self):
        self.assertEqual(await self.h({"op": "config"}), {"time_zone": "America/Costa_Rica"})
        self.assertEqual(await self.h({"op": "entities", "integration": "schlage"}), ["lock.front"])
        self.assertEqual(await self.h({"op": "device_id", "entity_id": "lock.front"}), "dev-lock.front")
        st = await self.h({"op": "state", "entity_id": "lock.front"})
        self.assertEqual(st["state"], "locked")
        self.assertEqual(await self.h({"op": "battery", "entity_id": "lock.front"}), {"percent": 62.0})
        self.assertEqual(await self.h({"op": "battery", "entity_id": "lock.zw"}), {"percent": None})

    async def test_battery_of_a_lock_not_ticked_is_refused(self):
        await self.refused({"op": "battery", "entity_id": "lock.back"})
        await self.refused({"op": "battery", "entity_id": "sensor.front_battery"})

    async def test_add_code_builds_its_own_data(self):
        out = await self.h(
            {"op": "add_code", "integration": "schlage", "service": "add_code", "entity_id": "lock.front",
             "name": "g1", "code": "1234", "evil": "ignored", **WINDOW}
        )
        self.assertIsNone(out)
        self.assertEqual(
            self.env.calls,
            [("schlage", "add_code", {"entity_id": "lock.front", "name": "g1", "code": "1234",
                                      "start_datetime": WINDOW["start"], "end_datetime": WINDOW["end"]}, False)],
        )

    async def test_get_and_delete(self):
        got = await self.h({"op": "get_codes", "integration": "schlage", "service": "get_codes", "entity_id": "lock.front"})
        self.assertEqual(got, {"codes": []})
        await self.h({"op": "delete_code", "integration": "schlage", "service": "delete_code", "entity_id": "lock.front", "name": "g1"})
        self.assertEqual(self.env.calls[0], ("schlage", "get_codes", {"entity_id": "lock.front"}, True))
        self.assertEqual(self.env.calls[1], ("schlage", "delete_code", {"entity_id": "lock.front", "name": "g1"}, False))

    async def test_other_entity_refused(self):
        base = {"op": "add_code", "integration": "schlage", "service": "add_code", "name": "g", "code": "1", **WINDOW}
        await self.refused({**base, "entity_id": "lock.back"})  # a lock, not ticked
        await self.refused({**base, "entity_id": "switch.heater"})
        await self.refused({**base, "entity_id": "lock.front; drop"})
        await self.refused({**base, "entity_id": None})
        await self.refused({"op": "state", "entity_id": "sensor.secret"})
        await self.refused({"op": "device_id", "entity_id": "lock.back"})

    async def test_unlock_and_codeless_services_refused(self):
        base = {"entity_id": "lock.front", "name": "g", "code": "1", **WINDOW}
        await self.refused({"op": "add_code", "integration": "lock", "service": "unlock", **base})
        await self.refused({"op": "add_code", "integration": "lock", "service": "add_code", **base})  # wrong domain
        await self.refused({"op": "add_code", "integration": "schlage", "service": "unlock", **base})
        await self.refused({"op": "delete_code", "integration": "schlage", "service": "open", **base})
        await self.refused({"op": "get_codes", "integration": "homeassistant", "service": "code", **base})

    async def test_domain_must_be_the_locks_own(self):
        base = {"entity_id": "lock.front", "name": "g", "code": "1", **WINDOW}
        await self.refused({"op": "add_code", "integration": "zwave_js", "service": "set_lock_usercode", **base})
        # The ticked zwave lock may use its own domain's code service.
        await self.h({"op": "add_code", "integration": "zwave_js", "service": "set_lock_usercode", **{**base, "entity_id": "lock.zw"}})
        self.assertEqual(self.env.calls[0][:2], ("zwave_js", "set_lock_usercode"))

    async def test_bad_arguments_refused(self):
        base = {"op": "add_code", "integration": "schlage", "service": "add_code", "entity_id": "lock.front", "name": "g", "code": "1"}
        await self.refused({**base, "start": "2026-12-01T15:00:00", "end": WINDOW["end"]})  # no offset
        await self.refused({**base, "start": "soon", "end": WINDOW["end"]})
        await self.refused({**base, **WINDOW, "name": ""})
        await self.refused({**base, **WINDOW, "code": 1234})

    async def test_unknown_op_and_unknown_lock_and_offline(self):
        await self.refused({"op": "template", "template": "{{ 1 }}"})
        await self.refused({"op": "services"})
        self.ticked.add("lock.ghost")
        await self.refused({"op": "state", "entity_id": "lock.ghost"}, "unknown lock")
        self.env.states["lock.front"]["state"] = "unavailable"
        await self.refused(
            {"op": "add_code", "integration": "schlage", "service": "add_code", "entity_id": "lock.front", "name": "g", "code": "1", **WINDOW},
            "offline",
        )

    async def test_readable_lists_the_read_ticks_ha_knows(self):
        self.reads.update({"climate.living_room", "light.bulb", "media_player.tv", "sensor.gone", "Bad Id"})
        got = await self.h({"op": "readable"})
        self.assertEqual(
            got,
            [
                {"entity_id": "climate.living_room", "name": "Big AC", "owner_named": True, "area": "Living room",
                 "domain": "climate", "device_id": "dev-climate.living_room", "state": "cool"},
                {"entity_id": "light.bulb", "name": "Bulb", "owner_named": False, "area": "", "domain": "light",
                 "device_id": "dev-light.bulb", "state": "unavailable"},
                {"entity_id": "media_player.tv", "name": "TV", "owner_named": False, "area": "",
                 "domain": "media_player", "device_id": "dev-media_player.tv", "state": "off"},
            ],
        )
        self.reads.clear()
        self.assertEqual(await self.h({"op": "readable"}), [])

    async def test_state_of_a_read_tick_has_no_picture_token(self):
        self.reads.update({"climate.living_room", "media_player.tv", "sensor.gone"})
        st = await self.h({"op": "state", "entity_id": "climate.living_room"})
        self.assertEqual((st["state"], st["attributes"]["temperature"]), ("cool", 24))
        tv = await self.h({"op": "state", "entity_id": "media_player.tv"})
        self.assertEqual(tv["attributes"], {"friendly_name": "TV", "volume": None, "sources": {"('a', 1)": None}})
        self.assertIn("access_token", self.env.states["media_player.tv"]["attributes"], "the read must not change HA's state")
        await self.refused({"op": "state", "entity_id": "sensor.gone"}, "unknown device")

    async def test_a_state_carries_the_name_and_the_area(self):
        self.reads.update({"climate.living_room", "media_player.tv"})
        st = await self.h({"op": "state", "entity_id": "climate.living_room"})
        self.assertEqual((st["name"], st["owner_named"], st["area"]), ("Big AC", True, "Living room"))
        lock = await self.h({"op": "state", "entity_id": "lock.front"})
        self.assertEqual((lock["name"], lock["owner_named"], lock["area"], lock["state"]), ("Front door", False, "Entry", "locked"))
        tv = await self.h({"op": "state", "entity_id": "media_player.tv"})
        self.assertEqual((tv["name"], tv["owner_named"], tv["area"]), ("media_player.tv", False, ""))
        self.assertNotIn("name", self.env.states["lock.front"], "the read must not change HA's state")

    async def test_a_read_tick_is_only_read(self):
        self.reads.update({"climate.living_room", "lock.back"})
        await self.refused({"op": "state", "entity_id": "light.bulb"})  # not ticked at all
        await self.refused({"op": "device_id", "entity_id": "climate.living_room"})
        await self.refused({"op": "battery", "entity_id": "lock.back"})
        base = {"name": "g", "code": "1", **WINDOW}
        await self.refused({"op": "add_code", "integration": "schlage", "service": "add_code", "entity_id": "lock.back", **base})
        await self.refused({"op": "get_codes", "integration": "demo", "service": "get_codes", "entity_id": "climate.living_room"})
        # A lock ticked only to be read gives its state word, as any read tick does.
        st = await self.h({"op": "state", "entity_id": "lock.back"})
        self.assertEqual(st["state"], "locked")

    async def test_ops_lists_readable(self):
        self.assertIn("readable", allow.Handler.OPS)

    async def test_a_push_is_what_the_state_op_answers_for_a_ticked_entity_only(self):
        self.reads.update({"climate.living_room", "media_player.tv", "sensor.gone"})
        for entity in ("lock.front", "climate.living_room", "media_player.tv"):
            self.assertEqual(self.h.pushed(entity), await self.h({"op": "state", "entity_id": entity}), entity)
        self.assertNotIn("access_token", self.h.pushed("media_player.tv")["attributes"])
        # Neither ticked nor a read tick, a read tick HA no longer knows, or no entity id: nothing goes out.
        for entity in ("lock.back", "light.bulb", "sensor.gone", "Bad Id", None, 7):
            self.assertIsNone(self.h.pushed(entity), entity)
        self.reads.discard("climate.living_room")
        self.assertIsNone(self.h.pushed("climate.living_room"), "an untick holds for pushes at once")
        self.assertEqual(allow.Handler.PUSHES, ("state",))

    async def test_untick_takes_effect_at_once(self):
        self.ticked.discard("lock.front")
        await self.refused({"op": "state", "entity_id": "lock.front"})


if __name__ == "__main__":
    unittest.main()
