"""Provide tests for OpenEVSE light platform."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.light import ATTR_BRIGHTNESS
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.openevse.const import DOMAIN, LIGHT_TYPES
from custom_components.openevse.entity import OpenEVSELightEntityDescription
from custom_components.openevse.light import OpenEVSELight, async_setup_entry

from .conftest import TEST_URL_CONFIG
from .const import CONFIG_DATA

pytestmark = pytest.mark.asyncio

CHARGER_NAME = "openevse"


def _assert_config_post(mock_aioclient, payload):
    """Assert a POST request to /config with given payload was made."""
    assert any(
        call[0] == "POST" and call[1].path == "/config" and call[2] == payload
        for call in mock_aioclient.mock_calls
    )


async def test_light(
    hass,
    test_charger,
    mock_ws_start,
    mock_aioclient,
):
    """Test setup_entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(LIGHT_DOMAIN)) == 1
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1

    assert DOMAIN in hass.config.components

    entity_id = "light.openevse_led_brightness"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"
    assert state.attributes[ATTR_BRIGHTNESS] == 64

    mock_aioclient.post(
        TEST_URL_CONFIG,
        status=200,
        text='{"msg": "OK"}',
    )

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )

    _assert_config_post(mock_aioclient, {"led_brightness": 0})

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    _assert_config_post(mock_aioclient, {"led_brightness": 125})

    await hass.services.async_call(
        LIGHT_DOMAIN,
        "turn_on",
        {"entity_id": entity_id, "brightness": 26},
        blocking=True,
    )

    _assert_config_post(mock_aioclient, {"led_brightness": 26})


async def test_light_v2(
    hass,
    test_charger_v2,
    mock_ws_start,
    mock_aioclient,
):
    """Test setup_entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(LIGHT_DOMAIN)) == 0
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1

    assert DOMAIN in hass.config.components


async def test_light_coverage_gaps(hass, test_charger, mock_ws_start):
    """Test light coverage gaps."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    manager = entry.runtime_data.manager

    # Case: coordinator.data is empty during init
    coordinator.data = {}
    light = OpenEVSELight(
        entry,
        coordinator,
        next(desc for desc in LIGHT_TYPES if desc.key == "led_brightness"),
        manager,
    )
    assert light._attr_brightness is None

    # Verify _handle_coordinator_update with missing data
    coordinator.data = {"other_key": 1}
    light.hass = hass
    with patch.object(light, "async_write_ha_state"):
        light._handle_coordinator_update()
    assert light._attr_brightness is None

    # Case: description has NO value_fn, but key is present during init
    desc_no_val_fn = OpenEVSELightEntityDescription(
        key="led_brightness",
        name="LED Brightness No Value FN",
        value_fn=None,
    )
    coordinator.data = {"led_brightness": 120}
    light_no_val_fn = OpenEVSELight(entry, coordinator, desc_no_val_fn, manager)
    assert light_no_val_fn._attr_brightness == 120

    # Case: description has NO value_fn, and we update coordinator.data
    coordinator.data = {"led_brightness": 80}
    with patch.object(light_no_val_fn, "async_write_ha_state"):
        light_no_val_fn._handle_coordinator_update()
    assert light_no_val_fn._attr_brightness == 80


async def test_light_connection_error(
    hass,
    test_charger,
    mock_ws_start,
    mock_aioclient,
    caplog,
):
    """Test light platform with connection error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    manager = entry.runtime_data.manager
    manager.set_led_brightness = AsyncMock(side_effect=TimeoutError)

    entity_id = "light.openevse_led_brightness"

    # Test turn_on error
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            "turn_on",
            {"entity_id": entity_id},
            blocking=True,
        )
    assert "Error connecting to device" in caplog.text

    # Test turn_off error
    caplog.clear()
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            "turn_off",
            {"entity_id": entity_id},
            blocking=True,
        )
    assert "Error connecting to device" in caplog.text


async def test_light_available_version_check(hass, test_charger, mock_ws_start):
    """Test light availability version checks."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    manager = entry.runtime_data.manager
    entity_id = "light.openevse_led_brightness"

    # With version_check returning True, the entity should be available
    with patch.object(manager, "version_check", return_value=True):
        coordinator.async_update_listeners()
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state.state != "unavailable"

    # With version_check returning False, the entity should be unavailable
    with patch.object(manager, "version_check", return_value=False):
        coordinator.async_update_listeners()
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state.state == "unavailable"


async def test_light_setup_no_data(hass, test_charger, mock_ws_start):
    """Test light platform setup when coordinator.data is None."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entry.runtime_data.coordinator.data = None
    added_entities = []

    await async_setup_entry(hass, entry, added_entities.extend)
    assert added_entities == []


async def test_light_added_after_deferred_refresh(hass, test_charger, mock_ws_start):
    """Test the light is added once data arrives after platform setup."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    entity_id = "light.openevse_led_brightness"

    # Hold back the initial refresh so the platforms are set up without data
    with patch("custom_components.openevse._async_first_refresh", AsyncMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id) is None

    coordinator = entry.runtime_data.coordinator
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"
    assert state.attributes[ATTR_BRIGHTNESS] == 64

    # Later updates must not add the entity again
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids(LIGHT_DOMAIN)) == 1
