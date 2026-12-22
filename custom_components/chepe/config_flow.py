"""Setup, options and reauth screens for the Chepe integration.

The client pastes the pairing code the Desk showed, then ticks the locks the box
may reach and, if they like, picks the devices the box may read but not change.
A device shares its one main entity (`share.py`); after Submit the client reads
what Chepe reads, in the setup's last screen and in an HA notification. The
options flow changes both lists later. When the box answers 401, HA starts
reauth and the client pastes a fresh code. The code is checked by its shape only:
the box is not asked until the integration loads, because the code works once
and the connect is what spends it.

Status: run against HA 2026.12.2's own flow manager in `tests/test_ha.py`; never
run in a real HA's screens.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    DeviceSelector,
    DeviceSelectorConfig,
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
)

from .const import CONF_ADDRESS, CONF_CODE, CONF_DEVICES, CONF_KEY, CONF_LOCKS, CONF_READS, CONF_SECRET, DOMAIN
from .link import Pairing, parse_pairing_code
from .registry import device_of, share, tell
from .share import READ_KINDS, migrate


def _lock_picker() -> EntitySelector:
    return EntitySelector(EntitySelectorConfig(domain="lock", multiple=True))


def _device_picker() -> DeviceSelector:
    # Only devices with an entity of a kind the box reads are offered, so a
    # sensor alone or a bridge never shows.
    return DeviceSelector(
        DeviceSelectorConfig(multiple=True, entity=EntityFilterSelectorConfig(domain=list(READ_KINDS)))
    )


def _ticks_schema() -> vol.Schema:
    """The two lists: locks (at least one) and devices to read (may be empty)."""
    return vol.Schema({vol.Required(CONF_LOCKS): _lock_picker(), vol.Optional(CONF_DEVICES): _device_picker()})


def _options(hass: HomeAssistant, user_input: dict[str, Any], kept: list[str]) -> tuple[dict[str, Any], str]:
    """The entry options for what the client picked, and the words that tell them what Chepe reads."""
    locks, devices = list(user_input[CONF_LOCKS]), list(user_input.get(CONF_DEVICES) or [])
    shared = share(hass, devices, kept)
    words = tell(hass, shared, devices, locks, kept)
    return {CONF_LOCKS: locks, CONF_DEVICES: devices, CONF_READS: shared.reads}, words


class ChepeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add the integration: pairing code, then the locks to tick."""

    VERSION = 1
    #: 2 from 0.5.0: options hold the picked devices; `async_migrate_entry` moves a 1.1 entry.
    MINOR_VERSION = 2
    _pairing: Pairing | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                pairing = parse_pairing_code(user_input[CONF_CODE])
            except ValueError:
                errors[CONF_CODE] = "invalid_code"
            else:
                await self.async_set_unique_id(pairing.address)
                self._abort_if_unique_id_configured()
                self._pairing = pairing
                return await self.async_step_locks()
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required(CONF_CODE): str}), errors=errors
        )

    async def async_step_locks(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._pairing is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input[CONF_LOCKS]:
                errors[CONF_LOCKS] = "no_locks"
            else:
                options, words = _options(self.hass, user_input, [])
                return self.async_create_entry(
                    title="Chepe",
                    data={CONF_ADDRESS: self._pairing.address, CONF_SECRET: self._pairing.secret, CONF_KEY: ""},
                    options=options,
                    description="shared",
                    description_placeholders={"summary": words},
                )
        return self.async_show_form(step_id="locks", data_schema=_ticks_schema(), errors=errors)

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                pairing = parse_pairing_code(user_input[CONF_CODE])
            except ValueError:
                errors[CONF_CODE] = "invalid_code"
            else:
                entry = self._get_reauth_entry()
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, CONF_ADDRESS: pairing.address, CONF_SECRET: pairing.secret, CONF_KEY: ""},
                )
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=vol.Schema({vol.Required(CONF_CODE): str}), errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ChepeOptionsFlow()


class ChepeOptionsFlow(OptionsFlow):
    """Change which locks the box may reach and which devices it may read (HA's Configure button).

    A device the client keeps picked keeps the entity it shared before, so the
    box's rows and the owner's rules stay on it.
    """

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input[CONF_LOCKS]:
                errors[CONF_LOCKS] = "no_locks"
            else:
                # HA's options dialog shows its own "saved" line and no text of ours, so the
                # notification `registry.tell` writes is what tells the client.
                options, _ = _options(self.hass, user_input, list(self.config_entry.options.get(CONF_READS, [])))
                return self.async_create_entry(data=options)
        opts = self.config_entry.options
        devices = opts.get(CONF_DEVICES)
        if devices is None:
            # Options a 0.4.0 Configure saved over a 0.5.0 entry (a downgrade and back) hold no
            # devices; the read ids give them, or a Submit would share nothing.
            devices, _ = migrate(opts.get(CONF_READS, []), lambda e: device_of(self.hass, e))
        # Suggested, not default: a default comes back when the client empties a list.
        schema = self.add_suggested_values_to_schema(
            _ticks_schema(), {CONF_LOCKS: opts.get(CONF_LOCKS, []), CONF_DEVICES: devices}
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
