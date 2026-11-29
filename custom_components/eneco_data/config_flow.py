"""Config flow for Eneco Data."""

from __future__ import annotations

from datetime import date
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    EnecoAccountError,
    EnecoApiError,
    EnecoApiKeyError,
    EnecoAuthError,
    EnecoClient,
)
from .const import (
    CONF_ACCOUNT_ID,
    CONF_API_KEY,
    CONF_CUSTOMER_ID,
    CONF_HEAT_PRICE,
    CONF_PASSWORD,
    CONF_SESSION_TOKEN,
    CONF_USERNAME,
    DEFAULT_ACCOUNT_ID,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
_EMAIL_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CUSTOMER_ID): str,
        vol.Required(CONF_ACCOUNT_ID, default=DEFAULT_ACCOUNT_ID): str,
        vol.Required(CONF_API_KEY): str,
        vol.Optional(CONF_USERNAME): _EMAIL_SELECTOR,
        vol.Optional(CONF_PASSWORD): _PASSWORD_SELECTOR,
        vol.Optional(CONF_SESSION_TOKEN): str,
    }
)

STEP_REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): str,
        vol.Optional(CONF_USERNAME): _EMAIL_SELECTOR,
        vol.Optional(CONF_PASSWORD): _PASSWORD_SELECTOR,
        vol.Optional(CONF_SESSION_TOKEN): str,
    }
)


def _auth_input(user_input: dict[str, Any]) -> dict[str, str]:
    """Normalise the auth fields; empty strings become absent."""
    return {
        key: str(user_input[key]).strip()
        for key in (CONF_USERNAME, CONF_PASSWORD, CONF_SESSION_TOKEN)
        if str(user_input.get(key) or "").strip()
    }


def account_id(entry: ConfigEntry) -> str:
    """Account number: options win over the original setup data."""
    return str(
        entry.options.get(
            CONF_ACCOUNT_ID, entry.data.get(CONF_ACCOUNT_ID, DEFAULT_ACCOUNT_ID)
        )
    )


async def _validate(
    hass, customer_id: str, api_key: str, account: str, auth: dict[str, str]
) -> tuple[dict[str, str], str | None]:
    """Try one fetch. Returns (errors, session token to store)."""
    has_login = CONF_USERNAME in auth and CONF_PASSWORD in auth
    if not has_login and CONF_SESSION_TOKEN not in auth:
        return {"base": "missing_auth"}, None
    client = EnecoClient(
        customer_id,
        api_key,
        auth.get(CONF_SESSION_TOKEN),
        account,
        auth.get(CONF_USERNAME),
        auth.get(CONF_PASSWORD),
    )
    try:
        _, token = await hass.async_add_executor_job(
            client.fetch_daily_usage, date.today().replace(day=1)
        )
    except EnecoApiKeyError:
        return {"base": "invalid_api_key"}, None
    except EnecoAuthError as err:
        _LOGGER.warning("Eneco login failed: %s", err)
        return {"base": "invalid_login" if has_login else "invalid_auth"}, None
    except EnecoAccountError:
        return {"base": "invalid_account"}, None
    except EnecoApiError:
        return {"base": "cannot_connect"}, None
    return {}, token


class EnecoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Eneco Data."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> EnecoOptionsFlow:
        return EnecoOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_CUSTOMER_ID])
            self._abort_if_unique_id_configured()

            auth = _auth_input(user_input)
            errors, token = await _validate(
                self.hass,
                user_input[CONF_CUSTOMER_ID],
                user_input[CONF_API_KEY],
                user_input[CONF_ACCOUNT_ID],
                auth,
            )
            if not errors:
                data = {
                    CONF_CUSTOMER_ID: user_input[CONF_CUSTOMER_ID],
                    CONF_ACCOUNT_ID: user_input[CONF_ACCOUNT_ID],
                    CONF_API_KEY: user_input[CONF_API_KEY],
                    **auth,
                }
                if token:
                    data[CONF_SESSION_TOKEN] = token
                return self.async_create_entry(title="Eneco Data", data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for login details (or a fresh session token) and the apikey."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            auth = _auth_input(user_input)
            errors, token = await _validate(
                self.hass,
                reauth_entry.data[CONF_CUSTOMER_ID],
                user_input[CONF_API_KEY],
                account_id(reauth_entry),
                auth,
            )
            if not errors:
                data = {
                    key: value
                    for key, value in reauth_entry.data.items()
                    if key not in (CONF_USERNAME, CONF_PASSWORD, CONF_SESSION_TOKEN)
                }
                data.update({CONF_API_KEY: user_input[CONF_API_KEY], **auth})
                if token:
                    data[CONF_SESSION_TOKEN] = token
                return self.async_update_reload_and_abort(reauth_entry, data=data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                STEP_REAUTH_SCHEMA,
                {
                    CONF_API_KEY: reauth_entry.data[CONF_API_KEY],
                    CONF_USERNAME: reauth_entry.data.get(CONF_USERNAME, ""),
                    **{
                        k: v
                        for k, v in (user_input or {}).items()
                        if k != CONF_PASSWORD
                    },
                },
            ),
            errors=errors,
        )


class EnecoOptionsFlow(OptionsFlowWithReload):
    """Account number and the optional price used for the cost statistic."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_ACCOUNT_ID] = str(user_input[CONF_ACCOUNT_ID]).strip()
            return self.async_create_entry(data=user_input)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ACCOUNT_ID, default=account_id(self.config_entry)
                ): str,
                vol.Required(
                    CONF_HEAT_PRICE,
                    default=self.config_entry.options.get(CONF_HEAT_PRICE, 0.0),
                ): vol.All(vol.Coerce(float), vol.Range(min=0)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
