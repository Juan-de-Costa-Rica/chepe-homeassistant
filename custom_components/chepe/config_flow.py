"""Setup, options and reauth screens for the Chepe integration.

The client pastes the pairing code the Desk showed, then ticks the locks the box
may reach. The options flow changes the ticks later. When the box answers 401, HA
starts reauth and the client pastes a fresh code. The code is checked by its shape
only: the box is not asked until the integration loads, because the code works
once and the connect is what spends it.

Status: written against HA's documented APIs; never run in a real HA.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

from .const import CONF_ADDRESS, CONF_CODE, CONF_KEY, CONF_LOCKS, CONF_SECRET, DOMAIN
from .link import Pairing, parse_pairing_code


def _lock_picker() -> EntitySelector:
    return EntitySelector(EntitySelectorConfig(domain="lock", multiple=True))


class ChepeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add the integration: pairing code, then the locks to tick."""

    VERSION = 1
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
                return self.async_create_entry(
                    title="Chepe",
                    data={CONF_ADDRESS: self._pairing.address, CONF_SECRET: self._pairing.secret, CONF_KEY: ""},
                    options={CONF_LOCKS: user_input[CONF_LOCKS]},
                )
        return self.async_show_form(
            step_id="locks", data_schema=vol.Schema({vol.Required(CONF_LOCKS): _lock_picker()}), errors=errors
        )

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
    """Change which locks the box may reach (HA's Configure button)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input[CONF_LOCKS]:
                errors[CONF_LOCKS] = "no_locks"
            else:
                return self.async_create_entry(data={CONF_LOCKS: user_input[CONF_LOCKS]})
        current = self.config_entry.options.get(CONF_LOCKS, [])
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required(CONF_LOCKS, default=current): _lock_picker()}),
            errors=errors,
        )
