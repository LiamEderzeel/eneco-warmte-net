"""Tests for the Eneco Data config flow."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.eneco_data.api import (
    EnecoAccountError,
    EnecoApiError,
    EnecoApiKeyError,
    EnecoAuthError,
)
from custom_components.eneco_data.const import (
    CONF_ACCOUNT_ID,
    CONF_API_KEY,
    CONF_CUSTOMER_ID,
    CONF_PASSWORD,
    CONF_SESSION_TOKEN,
    CONF_USERNAME,
    DOMAIN,
)


USER_INPUT = {
    CONF_CUSTOMER_ID: "12345678",
    CONF_ACCOUNT_ID: "1",
    CONF_API_KEY: "test-api-key",
    CONF_SESSION_TOKEN: "test-session-token",
}

LOGIN_INPUT = {
    CONF_CUSTOMER_ID: "12345678",
    CONF_ACCOUNT_ID: "1",
    CONF_API_KEY: "test-api-key",
    CONF_USERNAME: "user@example.com",
    CONF_PASSWORD: "test-password",
}

FETCH_TARGET = "custom_components.eneco_data.config_flow.EnecoClient.fetch_daily_usage"


async def test_user_flow_success(recorder_mock, enable_custom_integrations, hass):
    with patch(FETCH_TARGET, return_value=({}, "renewed-token")):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Eneco Data"
    assert result["data"] == {**USER_INPUT, CONF_SESSION_TOKEN: "renewed-token"}


async def test_user_flow_invalid_auth(recorder_mock, enable_custom_integrations, hass):
    with patch(FETCH_TARGET, side_effect=EnecoAuthError("expired")):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_cannot_connect(recorder_mock, enable_custom_integrations, hass):
    with patch(FETCH_TARGET, side_effect=EnecoApiError("boom")):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth_flow_updates_token(
    recorder_mock, enable_custom_integrations, hass, mock_config_entry
):
    mock_config_entry.add_to_hass(hass)

    with patch(FETCH_TARGET, return_value=({}, "brand-new-token")):
        result = await mock_config_entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_API_KEY: "test-api-key", CONF_SESSION_TOKEN: "brand-new-token"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_SESSION_TOKEN] == "brand-new-token"


async def _submit_user(hass, side_effect):
    with patch(FETCH_TARGET, side_effect=side_effect):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )


async def test_user_flow_invalid_api_key(recorder_mock, enable_custom_integrations, hass):
    result = await _submit_user(hass, EnecoApiKeyError("401"))
    assert result["errors"] == {"base": "invalid_api_key"}


async def test_user_flow_invalid_account(recorder_mock, enable_custom_integrations, hass):
    result = await _submit_user(hass, EnecoAccountError("400", 400))
    assert result["errors"] == {"base": "invalid_account"}


async def test_reauth_flow_updates_api_key(
    recorder_mock, enable_custom_integrations, hass, mock_config_entry
):
    mock_config_entry.add_to_hass(hass)

    with patch(FETCH_TARGET, return_value=({}, "token")):
        result = await mock_config_entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_API_KEY: "new-api-key", CONF_SESSION_TOKEN: "token"},
        )

    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_API_KEY] == "new-api-key"


async def test_options_flow_sets_account_and_price(
    recorder_mock, enable_custom_integrations, hass, mock_config_entry
):
    mock_config_entry.add_to_hass(hass)

    with patch(
        "custom_components.eneco_data.coordinator.EnecoClient.fetch_daily_usage",
        return_value=({}, "token"),
    ):
        result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"account_id": " 2 ", "heat_price": 40.97}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {"account_id": "2", "heat_price": 40.97}


async def _submit(hass, user_input, **patch_kwargs):
    with patch(FETCH_TARGET, **patch_kwargs):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )


async def test_user_flow_with_login(recorder_mock, enable_custom_integrations, hass):
    result = await _submit(hass, LOGIN_INPUT, return_value=({}, "fresh-token"))

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**LOGIN_INPUT, CONF_SESSION_TOKEN: "fresh-token"}


async def test_user_flow_missing_auth(recorder_mock, enable_custom_integrations, hass):
    user_input = {
        k: v for k, v in LOGIN_INPUT.items() if k not in (CONF_USERNAME, CONF_PASSWORD)
    }
    result = await _submit(hass, user_input, return_value=({}, "token"))

    assert result["errors"] == {"base": "missing_auth"}


async def test_user_flow_invalid_login(recorder_mock, enable_custom_integrations, hass):
    result = await _submit(
        hass, LOGIN_INPUT, side_effect=EnecoAuthError("Eneco rejected the password")
    )

    assert result["errors"] == {"base": "invalid_login"}


async def test_reauth_flow_switches_to_login(
    recorder_mock, enable_custom_integrations, hass, mock_config_entry
):
    mock_config_entry.add_to_hass(hass)

    with patch(FETCH_TARGET, return_value=({}, "fresh-token")):
        result = await mock_config_entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_API_KEY: "test-api-key",
                CONF_USERNAME: "user@example.com",
                CONF_PASSWORD: "test-password",
            },
        )

    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_USERNAME] == "user@example.com"
    assert mock_config_entry.data[CONF_PASSWORD] == "test-password"
    assert mock_config_entry.data[CONF_SESSION_TOKEN] == "fresh-token"
