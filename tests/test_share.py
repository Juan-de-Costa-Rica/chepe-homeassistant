"""Devices the owner picks, the entity each one shares, and an entry saved by 0.4.0 moving to devices."""

import unittest

from share import Entity, display_name, main_entity, migrate, resolve, summary

# A house like a real one: an AC with a display switch and a temperature sensor,
# three bulbs (one with a disabled side light), two TVs each with a remote and a
# power switch, and a bridge with only sensors.
REGISTRY = {
    "dev-ac": [
        Entity("climate.living_room_ac", "dev-ac", main=True),
        Entity("switch.living_room_ac_display", "dev-ac", category=True),
        Entity("sensor.living_room_ac_temperature", "dev-ac"),
    ],
    "dev-bulb-1": [Entity("light.bulb_1", "dev-bulb-1", main=True), Entity("button.bulb_1_identify", "dev-bulb-1")],
    "dev-bulb-2": [
        Entity("light.bulb_2", "dev-bulb-2", main=True),
        Entity("light.bulb_2_night", "dev-bulb-2", disabled=True),
    ],
    "dev-bulb-3": [Entity("light.bulb_3", "dev-bulb-3", main=True)],
    "dev-tv-1": [
        Entity("remote.tv_1", "dev-tv-1"),
        Entity("media_player.tv_1", "dev-tv-1", main=True),
        Entity("switch.tv_1_power", "dev-tv-1"),
    ],
    "dev-tv-2": [Entity("media_player.tv_2", "dev-tv-2", main=True), Entity("remote.tv_2", "dev-tv-2")],
    "dev-bridge": [Entity("sensor.bridge_signal", "dev-bridge", category=True)],
}
DEVICE_OF = {e.entity_id: d for d, ents in REGISTRY.items() for e in ents}

# The options a 0.4.0 entry saved, as the live one: a climate, three lights, two media players.
OPTIONS_040 = {
    "locks": ["lock.front_door"],
    "reads": [
        "climate.living_room_ac",
        "light.bulb_1",
        "light.bulb_2",
        "light.bulb_3",
        "media_player.tv_1",
        "media_player.tv_2",
    ],
}


class MainEntityTest(unittest.TestCase):
    def test_each_device_shares_its_one_main_entity(self):
        got = resolve(list(REGISTRY), (), REGISTRY.get)
        self.assertEqual(
            got.reads,
            ["climate.living_room_ac", "light.bulb_1", "light.bulb_2", "light.bulb_3", "media_player.tv_1",
             "media_player.tv_2"],
        )
        self.assertEqual(got.skipped, ["dev-bridge"])

    def test_the_best_kind_wins(self):
        self.assertEqual(main_entity([Entity("light.fan_light"), Entity("fan.ceiling")]), "fan.ceiling")
        self.assertEqual(main_entity([Entity("switch.ac_child_lock"), Entity("climate.ac")]), "climate.ac")

    def test_a_side_entity_loses_to_the_main_one(self):
        ents = [Entity("light.a_segment"), Entity("light.a_config", category=True, main=True),
                Entity("light.a", main=True), Entity("light.a_hidden", hidden=True, main=True)]
        self.assertEqual(main_entity(ents), "light.a")

    def test_disabled_and_other_kinds_never_count(self):
        self.assertIsNone(main_entity([Entity("light.off", disabled=True), Entity("sensor.t")]))

    def test_a_device_ha_forgot_is_skipped(self):
        got = resolve(["dev-gone", "dev-tv-2"], (), REGISTRY.get)
        self.assertEqual((got.reads, got.skipped), (["media_player.tv_2"], ["dev-gone"]))

    def test_an_entity_shared_before_stays_shared(self):
        # The owner once shared the TV's power switch: the box's rows are on it, so it stays.
        got = resolve(["dev-tv-1"], ["switch.tv_1_power"], REGISTRY.get)
        self.assertEqual(got.reads, ["switch.tv_1_power"])

    def test_an_untick_drops_the_device(self):
        got = resolve(["dev-ac"], OPTIONS_040["reads"], REGISTRY.get)
        self.assertEqual(got.reads, ["climate.living_room_ac"])


class MigrateTest(unittest.TestCase):
    def test_a_040_entry_moves_to_devices_and_shares_the_same_entities(self):
        devices, loose = migrate(OPTIONS_040["reads"], DEVICE_OF.get)
        self.assertEqual(devices, ["dev-ac", "dev-bulb-1", "dev-bulb-2", "dev-bulb-3", "dev-tv-1", "dev-tv-2"])
        self.assertEqual(loose, [])
        # Configure shows these devices; a Submit with no change shares the very same entities.
        again = resolve(devices, OPTIONS_040["reads"], REGISTRY.get)
        self.assertEqual(sorted(again.reads), sorted(OPTIONS_040["reads"]))
        self.assertEqual(again.skipped, [])

    def test_an_entity_with_no_device_stays_loose(self):
        devices, loose = migrate(["input_boolean.guest_home", "light.bulb_1", "light.bulb_1"], DEVICE_OF.get)
        self.assertEqual((devices, loose), (["dev-bulb-1"], ["input_boolean.guest_home"]))
        self.assertEqual(resolve(devices, ["light.bulb_1"], REGISTRY.get, loose).reads,
                         ["light.bulb_1", "input_boolean.guest_home"])


class WordsTest(unittest.TestCase):
    def test_the_owner_name_wins(self):
        self.assertEqual(display_name("Kitchen lamp", "Lamp", "Bulb 1", "Bulb", "light.b"), ("Kitchen lamp", True))
        self.assertEqual(display_name(None, " Lamp ", "Bulb 1", "Bulb", "light.b"), ("Lamp", True))
        self.assertEqual(display_name(None, "", "Bulb 1", "Bulb", "light.b"), ("Bulb 1", False))
        self.assertEqual(display_name(None, None, None, "Bulb", "light.b"), ("Bulb", False))
        self.assertEqual(display_name(None, None, " ", None, "light.b"), ("light.b", False))

    def test_summary(self):
        self.assertEqual(summary(["AC"], [], []), "Chepe reads 1 device: AC.")
        self.assertEqual(
            summary(["AC", "TV"], ["Bridge", "Hub"], ["Front door", "Back door"]),
            "Chepe reads 2 devices: AC, TV. It sets door codes on Front door, Back door. "
            "It cannot read Bridge, Hub: they have nothing Chepe can read.",
        )
        self.assertEqual(summary(["AC"], [], [], ["Guest home"]),
                         "Chepe reads 1 device: AC. It no longer reads Guest home: it is part of no device.")


if __name__ == "__main__":
    unittest.main()
