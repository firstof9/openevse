"""Test openevse setup process."""

import asyncio
import json
import logging
from unittest import mock
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed
from openevsehttp.exceptions import (
    AuthenticationError,
    EndpointNotFound,
    MissingSerial,
    UnsupportedFeature,
)
from openevsehttp.exceptions import (
    CommandFailedError as OpenevseHttpCommandFailedError,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.openevse import (
    CONFIG_SCHEMA,
    CommandFailedError,
    InvalidValueError,
    OpenEVSE,
    OpenEVSEFirmwareCheck,
    async_setup,
    get_firmware,
    send_command,
)
from custom_components.openevse.const import DOMAIN
from custom_components.openevse.entity import (
    OpenEVSENumberEntityDescription,
    OpenEVSESensorEntityDescription,
)
from custom_components.openevse.repairs import (
    async_create_fix_flow,
    async_process_notifications,
)

from .const import (
    CONFIG_DATA,
    CONFIG_DATA_GRID,
    CONFIG_DATA_SOLAR,
    OPTIONS_DATA_GRID,
    OPTIONS_DATA_SHAPER,
    OPTIONS_DATA_SOLAR,
)

pytestmark = pytest.mark.asyncio

CHARGER_NAME = "openevse"


async def test_setup_entry(hass, test_charger, mock_ws_start):
    """Test setup_entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 4
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 28
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 6
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1


async def test_setup_entry_bad_serial(hass, test_charger_bad_serial, mock_ws_start):
    """Test setup_entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 4
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 28
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 6
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1


async def test_setup_and_unload_entry(
    hass, test_charger, mock_ws_start, mock_ws_disconnect
):
    """Test unloading entities."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 4
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 28

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # manager.ws_disconnect should have been called
    mock_ws_disconnect.assert_awaited_once()

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_entry_state_change(hass, test_charger, mock_ws_start, caplog):
    """Test state change with grid sensor."""
    grid_entity = "sensor.grid_usage"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA_GRID,
        options=OPTIONS_DATA_GRID,
        version=2,
    )
    # set a fake sensor for grid usage
    hass.states.async_set(grid_entity, "4100")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 4
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 29
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 6
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    await hass.async_block_till_done()

    hass.states.async_set(grid_entity, "-200")
    await hass.async_block_till_done()

    assert "Sending sensor data to OpenEVSE: (grid: -200)" in caplog.text


async def test_setup_entry_state_change_unit_conversion(
    hass, test_charger, mock_ws_start, caplog
):
    """Test state change with grid sensor in kW converted to W."""
    grid_entity = "sensor.grid_usage"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA_GRID,
        options=OPTIONS_DATA_GRID,
        version=2,
    )
    # set a fake sensor for grid usage initially
    hass.states.async_set(grid_entity, "0", attributes={"unit_of_measurement": "W"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Change to a kW value to trigger state change listener
    hass.states.async_set(grid_entity, "4.1", attributes={"unit_of_measurement": "kW"})
    await hass.async_block_till_done()

    assert "Sending sensor data to OpenEVSE: (grid: 4100)" in caplog.text

    # Change value to another kW value
    hass.states.async_set(grid_entity, "-0.2", attributes={"unit_of_measurement": "kW"})
    await hass.async_block_till_done()

    assert "Sending sensor data to OpenEVSE: (grid: -200)" in caplog.text


async def test_setup_entry_state_change_timeout(
    hass, test_charger_bad_post, mock_ws_start, caplog
):
    """Test state change with grid sensor."""
    grid_entity = "sensor.grid_usage"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA_GRID,
        options=OPTIONS_DATA_GRID,
        version=2,
    )
    # set a fake sensor for grid usage
    hass.states.async_set(grid_entity, "4100")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 4
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 29
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 6
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    await hass.async_block_till_done()

    hass.states.async_set(grid_entity, "-200")
    await hass.async_block_till_done()

    assert "Error connecting to device:" in caplog.text


async def test_setup_entry_state_change_2(hass, test_charger, mock_ws_start, caplog):
    """Test state change with solar sensor."""
    solar_entity = "sensor.solar_production"
    voltage_entity = "sensor.grid_voltage"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA_SOLAR,
        options=OPTIONS_DATA_SOLAR,
        version=2,
    )
    # set a fake sensor for grid usage
    hass.states.async_set(solar_entity, "100")
    hass.states.async_set(voltage_entity, "110")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 4
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 30
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 6
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    await hass.async_block_till_done()

    hass.states.async_set(solar_entity, "2317")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (solar: 2317)" in caplog.text

    hass.states.async_set(voltage_entity, "113")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (voltage: 113)" in caplog.text


async def test_setup_entry_state_change_2_bad_post(
    hass, test_charger_bad_post, mock_ws_start, caplog
):
    """Test state change with solar sensor."""
    solar_entity = "sensor.solar_production"
    voltage_entity = "sensor.grid_voltage"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA_SOLAR,
        options=OPTIONS_DATA_SOLAR,
        version=2,
    )
    # set a fake sensor for grid usage
    hass.states.async_set(solar_entity, "100")
    hass.states.async_set(voltage_entity, "110")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 4
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 30
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 6
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    await hass.async_block_till_done()

    hass.states.async_set(solar_entity, "2317")
    await hass.async_block_till_done()
    assert "Error connecting to device:" in caplog.text

    hass.states.async_set(voltage_entity, "113")
    await hass.async_block_till_done()
    assert "Error connecting to device:" in caplog.text


@pytest.fixture
def mock_ws_start():
    """Mock ws_start."""

    def get_ws_state(self):
        """Dynamic ws_state property."""
        if hasattr(self, "websocket") and self.websocket:
            return self.websocket.state
        return "stopped"

    def side_effect(self, *args, **kwargs):
        self.websocket = mock.AsyncMock(state="connected")

    with (
        patch(
            "custom_components.openevse.OpenEVSE.ws_state",
            new=property(get_ws_state),
        ),
        patch(
            "custom_components.openevse.OpenEVSE.ws_start",
            autospec=True,
            side_effect=side_effect,
        ) as mock_ws,
    ):
        yield mock_ws


@pytest.fixture
def mock_ws_disconnect():
    """Mock ws_disconnect."""
    with patch(
        "custom_components.openevse.OpenEVSE.ws_disconnect", new_callable=mock.AsyncMock
    ) as mock_ws:
        yield mock_ws


async def test_setup_entry_v2(hass, test_charger_v2, mock_ws_start):
    """Test setup_entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids(BINARY_SENSOR_DOMAIN)) == 4
    assert len(hass.states.async_entity_ids(SENSOR_DOMAIN)) == 28
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 6
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1


async def test_setup_entry_old_firmware(hass, test_charger, mock_ws_start, caplog):
    """Test setup with older firmware where services are not registered."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )

    # Patch version_check to return False (simulating firmware < 4.1.0)
    # The integration uses the 'manager' object which is an instance of OpenEVSE
    with (
        patch("custom_components.openevse.OpenEVSE.version_check", return_value=False),
        caplog.at_level(logging.DEBUG),
    ):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Verify that a service specific to > 4.1.0 is NOT registered
        # 'set_override' is one of the services registered in services.py
        assert not hass.services.has_service(DOMAIN, "set_override")
        assert (
            "Skipping service registration: firmware version does not meet "
            "minimum requirement (4.1.0)" in caplog.text
        )


async def test_setup_entry_state_change_unavailable(
    hass, test_charger, mock_ws_start, caplog
):
    """Test state change with unavailable grid sensor."""
    grid_entity = "sensor.grid_usage"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA_GRID,
        options=OPTIONS_DATA_GRID,
        version=2,
    )
    # Set initial valid state
    hass.states.async_set(grid_entity, "4100")

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Change state to unavailable
    hass.states.async_set(grid_entity, "unavailable")
    await hass.async_block_till_done()

    # Verify that the integration handled it by sending None (logged as None)
    assert "Sending sensor data to OpenEVSE: (grid: None)" in caplog.text


async def test_coordinator_websocket_reconnect(hass, test_charger, mock_ws_start):
    """Test websocket reconnect logic in coordinator."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # Replace the manager's websocket object with a Mock.
    # This allows us to set the 'state' attribute freely without AttributeError.
    with patch.object(coordinator._manager, "ws_start") as mock_ws_connect:
        # Set the state on the mock websocket to 'disconnected'
        coordinator._manager.websocket.state = "disconnected"

        # 1. _ws_listening is True -> should NOT reconnect
        coordinator._manager._ws_listening = True
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert not mock_ws_connect.called

        # 2. _ws_listening is False -> SHOULD reconnect
        coordinator._manager._ws_listening = False
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert mock_ws_connect.called


async def test_send_command_utility(hass):
    """Test the send_command utility function directly."""
    mock_handler = mock.AsyncMock()

    # 1. Success case
    # Returns (command_sent, response)
    mock_handler.send_command.return_value = ("$CMD", "$OK")
    await send_command(mock_handler, "$CMD")

    # 2. Invalid Value case ($NK^21 response)
    mock_handler.send_command.return_value = ("$CMD", "$NK^21")
    with pytest.raises(InvalidValueError):
        await send_command(mock_handler, "$CMD")

    # 3. Command Failed case (Response command mismatch)
    mock_handler.send_command.return_value = ("$OTHER", "$OK")
    with pytest.raises(CommandFailedError):
        await send_command(mock_handler, "$CMD")


async def test_coordinator_update_errors(hass, test_charger, mock_ws_start):
    """Test error handling during coordinator updates."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # 1. RuntimeError during manager.update() should be swallowed (logged)
    with patch.object(
        coordinator._manager, "update", side_effect=RuntimeError("Ignored")
    ):
        await coordinator._async_update_data()

    with (
        patch.object(coordinator._manager, "update", side_effect=Exception("Critical")),
        pytest.raises(UpdateFailed),
    ):
        await coordinator._async_update_data()


async def test_coordinator_websocket_connect_errors(hass, test_charger, mock_ws_start):
    """Test error handling during websocket connection in coordinator."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # Force websocket state to disconnected to trigger connection logic
    with patch.object(coordinator._manager, "websocket") as mock_ws:
        mock_ws.state = "disconnected"

        # 1. RuntimeError during ws_start() should be swallowed
        with patch.object(
            coordinator._manager, "ws_start", side_effect=RuntimeError("Ignored")
        ):
            await coordinator._async_update_data()

        # 2. Generic Exception during ws_start() should raise UpdateFailed
        with (
            patch.object(
                coordinator._manager, "ws_start", side_effect=Exception("Critical")
            ),
            pytest.raises(UpdateFailed),
        ):
            await coordinator._async_update_data()


async def test_get_firmware_logic(hass):
    """Test get_firmware edge cases."""
    mock_manager = mock.AsyncMock()

    # 1. Update failed (caught CONNECTION_ERRORS)
    mock_manager.update.side_effect = asyncio.TimeoutError
    res = await get_firmware(mock_manager)
    assert res == ("", "")

    # 1a. Generic exception (now caught, should return safe defaults)
    mock_manager.update.side_effect = Exception("Critical Failure")
    res = await get_firmware(mock_manager)
    assert res == ("", "")

    # 1b. RuntimeError (now caught, should return safe defaults)
    mock_manager.update.side_effect = RuntimeError("Runtime Failure")
    res = await get_firmware(mock_manager)
    assert res == ("", "")

    # 1c. AuthenticationError (should raise ConfigEntryAuthFailed)
    mock_manager.update.side_effect = AuthenticationError("Invalid auth")
    with pytest.raises(ConfigEntryAuthFailed):
        await get_firmware(mock_manager)

    # 2. Missing Serial (should return fallback versions)
    mock_manager.update.side_effect = None  # Reset
    mock_manager.test_and_get.side_effect = MissingSerial
    mock_manager.wifi_firmware = "1.2.3"
    mock_manager.openevse_firmware = "4.5.6"

    res = await get_firmware(mock_manager)
    assert res == ("Wifi version 1.2.3", "4.5.6")


async def test_firmware_check_coordinator(hass):
    """Test the firmware check coordinator."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    mock_manager = mock.AsyncMock()
    mock_manager.firmware_check.return_value = {"latest": "1.0.0"}

    coordinator = OpenEVSEFirmwareCheck(hass, 3600, entry, mock_manager)

    data = await coordinator._async_update_data()
    assert data == {"latest": "1.0.0"}
    assert mock_manager.firmware_check.called


async def test_setup_entry_not_ready(hass, test_charger, mock_ws_start):
    """Test setup entry loads without blocking when initial background refresh fails."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA, version=2)

    # Mock OpenEVSE.update to raise exception (simulating connection failure)
    with patch(
        "custom_components.openevse.OpenEVSE.update",
        side_effect=Exception("Connection Error"),
    ):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state == ConfigEntryState.LOADED
        assert entry.runtime_data.coordinator.last_update_success is False


async def test_setup_entry_auth_failed(hass, test_charger, mock_ws_start):
    """Test setup entry handles AuthenticationError during background refresh."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA, version=2)

    with patch(
        "custom_components.openevse.OpenEVSE.update",
        side_effect=AuthenticationError("Authentication Error"),
    ):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state == ConfigEntryState.LOADED
        assert entry.runtime_data.coordinator.last_update_success is False
        assert isinstance(
            entry.runtime_data.coordinator.last_exception, ConfigEntryAuthFailed
        )


async def test_setup_entry_first_refresh_serial_connection_error(
    hass, test_charger, mock_ws_start
):
    """Test _async_first_refresh falls back to entry_id on test_and_get error."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA, version=2)

    with patch(
        "custom_components.openevse.OpenEVSE.test_and_get",
        side_effect=[{"model": "OpenEVSE", "serial": "1234"}, TimeoutError("Timeout")],
    ):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.state == ConfigEntryState.LOADED


async def test_coordinator_parse_errors(hass, test_charger, mock_ws_start, caplog):
    """Test parsing sensors handles missing attributes/errors without crashing."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA, version=2)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # 1. Test Sync Parse Error
    # Patch the property on the CLASS, not the instance, to avoid 'no setter' errors
    with patch(
        "custom_components.openevse.OpenEVSE.status", new_callable=mock.PropertyMock
    ) as mock_status:
        mock_status.side_effect = ValueError("Sync Parse Error")

        coordinator.parse_sensors()
        assert "Could not update status for status" in caplog.text

    # 2. Test Async Parse Error
    # Patch the method on the CLASS
    with patch(
        "custom_components.openevse.OpenEVSE.get_override_state",
        new_callable=mock.AsyncMock,
    ) as mock_async_method:
        mock_async_method.side_effect = ValueError("Async Parse Error")

        await coordinator.async_parse_sensors()
        assert "Could not update status for override_state" in caplog.text

    # 3. Test KeyError in websocket_update
    with (
        patch.object(entry, "runtime_data", None),
        patch.object(coordinator.logger, "error") as mock_log_error,
    ):
        await coordinator.websocket_update()
        assert mock_log_error.called
        assert "Error locating configuration" in mock_log_error.call_args[0][0]

    caplog.clear()
    # 4. Test exceptions in parse_sensors for binary sensors, numbers, etc.
    with (
        patch(
            "custom_components.openevse.OpenEVSE.ota_update",
            new_callable=mock.PropertyMock,
            side_effect=ValueError,
        ),
        patch(
            "custom_components.openevse.OpenEVSE.get_override_state",
            new_callable=mock.AsyncMock,
            side_effect=ValueError,
        ),
    ):
        coordinator.parse_sensors()
        await coordinator.async_parse_sensors()
        assert "Could not update status for ota_update" in caplog.text
        assert "Could not update status for override_state" in caplog.text

    # 5. Test Unexpected Exception in websocket_update parser block (WARNING path)
    with patch.object(
        coordinator, "parse_sensors", side_effect=RuntimeError("Unexpected Error")
    ):
        await coordinator.websocket_update()
        assert "Unexpected error parsing sensors" in caplog.text
        assert "RuntimeError" in caplog.text

    # 6. Test Known Exception in websocket_update parser block (DEBUG path)
    with (
        patch.object(
            coordinator, "parse_sensors", side_effect=ValueError("Known Error")
        ),
        caplog.at_level(logging.DEBUG),
    ):
        await coordinator.websocket_update()
        assert "Error parsing sensors [ValueError]: Known Error" in caplog.text


async def test_websocket_update_callback(hass, test_charger, mock_ws_start):
    """Test websocket callback triggers data update on coordinator."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA, version=2)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # Mock async_set_updated_data to verify it is called
    with patch.object(coordinator, "async_set_updated_data") as mock_update:
        await coordinator.websocket_update()
        assert mock_update.called


async def test_setup_entry_when_ha_running(hass, test_charger, mock_ws_start):
    """Test setup when HA is already running registers listeners immediately."""
    # Simulate HA being fully started
    hass.state = CoreState.running

    # Use config with grid/solar sensors to ensure listeners are registered
    entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG_DATA_GRID, options=OPTIONS_DATA_GRID, version=2
    )

    with patch(
        "custom_components.openevse.async_track_state_change_event"
    ) as mock_track:
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Verify listeners were tracked immediately
        assert mock_track.called


async def test_setup_entry_state_change_shaper(
    hass, test_charger, mock_ws_start, caplog
):
    """Test state change with shaper sensor."""
    shaper_entity = "sensor.shaper_power"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        options=OPTIONS_DATA_SHAPER,
        version=2,
    )
    # set a fake sensor for shaper power
    hass.states.async_set(shaper_entity, "2500")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    await hass.async_block_till_done()

    hass.states.async_set(shaper_entity, "3000")
    await hass.async_block_till_done()

    assert "Sending sensor data to OpenEVSE: (shaper: 3000)" in caplog.text


async def test_setup_entry_state_change_shaper_timeout(
    hass, test_charger, mock_ws_start, caplog
):
    """Test state change with shaper sensor timeout."""
    shaper_entity = "sensor.shaper_power"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        options=OPTIONS_DATA_SHAPER,
        version=2,
    )
    # set a fake sensor for shaper power
    hass.states.async_set(shaper_entity, "2500")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    await hass.async_block_till_done()

    with patch(
        "custom_components.openevse.OpenEVSE.set_shaper_live_pwr",
        side_effect=TimeoutError,
    ):
        hass.states.async_set(shaper_entity, "3000")
        await hass.async_block_till_done()

    assert "Error connecting to device:" in caplog.text


async def test_state_change_edge_cases(hass, test_charger, mock_ws_start, caplog):
    """Test state change edge cases for all sensor types."""
    grid_entity = "sensor.grid_usage"
    solar_entity = "sensor.solar_production"
    voltage_entity = "sensor.grid_voltage"
    shaper_entity = "sensor.shaper_power"

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        options={
            "grid": grid_entity,
            "solar": solar_entity,
            "voltage": voltage_entity,
            "shaper": shaper_entity,
        },
        version=2,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Trigger listeners with invalid states
    hass.states.async_set(grid_entity, "invalid")
    hass.states.async_set(solar_entity, "invalid")
    hass.states.async_set(voltage_entity, "invalid")
    hass.states.async_set(shaper_entity, "invalid")
    await hass.async_block_till_done()

    assert "Non-numeric state for grid sensor: invalid" in caplog.text
    assert "Non-numeric state for solar sensor: invalid" in caplog.text
    assert "Non-numeric state for voltage sensor: invalid" in caplog.text
    assert "Non-numeric state for shaper sensor: invalid" in caplog.text

    # 2. "unknown" or "unavailable" states (should send None)
    caplog.clear()
    hass.states.async_set(grid_entity, "unknown")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (grid: None)" in caplog.text

    caplog.clear()
    hass.states.async_set(solar_entity, "unavailable")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (solar: None)" in caplog.text

    caplog.clear()
    hass.states.async_set(voltage_entity, "unknown")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (voltage: None)" in caplog.text

    caplog.clear()
    hass.states.async_set(shaper_entity, "")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (shaper: None)" in caplog.text


async def test_setup_entry_ha_not_running(hass, test_charger, mock_ws_start):
    """Test setup when HA is not yet running defers listener registration."""
    # Simulate HA NOT being fully started
    hass.state = CoreState.starting

    # Use config with grid/solar sensors to ensure listeners are registered
    entry = MockConfigEntry(
        domain=DOMAIN, data=CONFIG_DATA_GRID, options=OPTIONS_DATA_GRID, version=2
    )

    with patch(
        "custom_components.openevse.async_track_state_change_event"
    ) as mock_track:
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Verify listeners were NOT tracked immediately
        assert not mock_track.called

        # Fire EVENT_HOMEASSISTANT_STARTED
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

        # Verify listeners were tracked after HA started
        assert mock_track.called


async def test_init_coordinator_and_parser_gaps(hass, test_charger, mock_ws_start):
    """Verify coordinator sensor parsing and error handling logic."""
    hass.state = CoreState.running
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    manager = entry.runtime_data.manager

    # helper for futures
    def get_future(val):
        future = asyncio.Future()
        future.set_result(val)
        return future

    # Case 1: Coroutine function sensor updates
    async def mock_coro():
        return "active"

    manager.get_override_state = mock_coro

    async def mock_number_coro():
        return 16

    manager.get_charge_current = mock_number_coro

    await coordinator.async_refresh()
    assert coordinator.data["override_state"] == "active"
    assert coordinator.data["max_current_soft"] == 16

    # Case 2: Non-coroutine awaitable sensor updates
    manager.get_override_state = get_future("auto")
    manager.get_charge_current = get_future(32)

    await coordinator.async_refresh()
    assert coordinator.data["override_state"] == "auto"
    assert coordinator.data["max_current_soft"] == 32

    # Case 3: Non-awaitable sensor updates (direct values)
    manager.get_override_state = "disabled"
    manager.get_charge_current = 24

    await coordinator.async_refresh()
    assert coordinator.data["override_state"] == "disabled"
    assert coordinator.data["max_current_soft"] == 24

    # Case 4: Regression protection
    # Ensure AttributeError (regressions) bubbles up to trigger UpdateFailed.
    with (
        patch.object(manager, "get_override_state", side_effect=AttributeError),
        patch.object(manager, "get_charge_current", side_effect=AttributeError),
        pytest.raises(UpdateFailed),
    ):
        await coordinator._async_update_data()


async def test_init_cleanup_coverage_gaps(hass, test_charger, mock_ws_start):
    """Verify final cleanup coverage gaps in __init__.py."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # Trigger exception path for select entity parsing
    # Now that AttributeError is unmasked, it bubbles out of parse_sensors
    with patch(
        "custom_components.openevse.OpenEVSE.divertmode", new_callable=mock.PropertyMock
    ) as mock_prop:
        mock_prop.side_effect = AttributeError
        with pytest.raises(AttributeError):
            coordinator.parse_sensors()

    # Trigger synchronous number parsing and asynchronous loop skipping logic
    mock_number_sync = OpenEVSENumberEntityDescription(
        key="sync_number",
        name="Sync Number",
        is_async_value=False,
    )
    mock_number_error = OpenEVSENumberEntityDescription(
        key="error_number",
        name="Error Number",
        is_async_value=False,
    )

    with (
        patch(
            "custom_components.openevse.NUMBER_TYPES",
            {"sync_number": mock_number_sync, "error_number": mock_number_error},
        ),
        patch.object(OpenEVSE, "__dir__", return_value=["sync_number", "error_number"]),
        patch.object(
            OpenEVSE, "sync_number", new_callable=mock.PropertyMock, create=True
        ) as mock_sync,
        patch.object(
            OpenEVSE,
            "error_number",
            new_callable=mock.PropertyMock,
            create=True,
            side_effect=ValueError,
        ) as mock_err,
    ):
        mock_sync.return_value = 10
        # Validate both try/except paths in synchronous parsing
        snapshot = coordinator.parse_sensors()
        assert mock_sync.call_count == 1
        assert mock_err.call_count == 1
        assert snapshot["sync_number"] == 10
        assert "error_number" not in snapshot

        # Validate skipping logic in asynchronous parsing
        async_snapshot = await coordinator.async_parse_sensors()
        # count should not increase as they are sync sensors
        assert mock_sync.call_count == 1
        assert mock_err.call_count == 1
        assert "sync_number" not in async_snapshot
        assert "error_number" not in async_snapshot

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_parse_sensors_missing_attribute(hass, test_charger, mock_ws_start):
    """Test parse_sensors with missing attributes and ValueErrors."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # Clear data to ensure we see the skip
    coordinator._data = {}

    # Test missing attributes across all entity groups (skipped via dir check)
    with patch.object(OpenEVSE, "__dir__", return_value=[]):
        snapshot = coordinator.parse_sensors()

    assert "status" not in snapshot
    assert "vehicle_connected" not in snapshot
    assert "divert_mode" not in snapshot
    assert "max_current_soft" not in snapshot

    # Ensure ValueErrors during attribute access are caught and the sensor is skipped
    with patch(
        "custom_components.openevse.OpenEVSE.divertmode",
        new_callable=mock.PropertyMock,
    ) as mock_prop:
        mock_prop.side_effect = ValueError
        snapshot = coordinator.parse_sensors()
    assert "divert_mode" not in snapshot

    # Test missing sync number by patching a mock entity into NUMBER_TYPES
    mock_num = OpenEVSENumberEntityDescription(
        key="sync_num",
        name="Sync Num",
        is_async_value=False,
    )
    with (
        patch("custom_components.openevse.NUMBER_TYPES", {"sync_num": mock_num}),
        patch.object(OpenEVSE, "__dir__", return_value=[]),
    ):
        snapshot = coordinator.parse_sensors()
    assert "sync_num" not in snapshot


@pytest.mark.asyncio
async def test_async_parse_sensors_missing_attribute(hass, test_charger, mock_ws_start):
    """Test async_parse_sensors with missing attributes and ValueErrors."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    manager = entry.runtime_data.manager

    # Clear data
    coordinator._data = {}

    # Verify attributes missing from dir are skipped in async parsing loop
    with patch.object(OpenEVSE, "__dir__", return_value=[]):
        snapshot = await coordinator.async_parse_sensors()
    assert "override_state" not in snapshot
    assert "usage_this_session" not in snapshot

    # Verify ValueErrors in async path are caught and sensors are skipped
    with patch.object(manager, "get_charge_current", side_effect=ValueError):
        snapshot = await coordinator.async_parse_sensors()
    assert "max_current_soft" not in snapshot


async def test_collect_async_values_seen_results(hass, test_charger, mock_ws_start):
    """Test _collect_async_values with duplicate value properties (seen_results)."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    mock_descriptors = {
        "sensor1": OpenEVSESensorEntityDescription(
            key="sensor1", name="Sensor 1", value="get_charge_time", is_async_value=True
        ),
        "sensor2": OpenEVSESensorEntityDescription(
            key="sensor2", name="Sensor 2", value="get_charge_time", is_async_value=True
        ),
    }

    with (
        patch.object(OpenEVSE, "__dir__", return_value=["get_charge_time"]),
        patch.object(
            OpenEVSE,
            "get_charge_time",
            new_callable=AsyncMock,
            return_value=123,
            create=True,
        ) as mock_get,
    ):
        # We need to use internal method directly
        data = await coordinator._collect_async_values(mock_descriptors, "test")

    assert data["sensor1"] == 123
    assert data["sensor2"] == 123
    # Ensure manager method was only called once due to optimization
    mock_get.assert_awaited_once()

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_websocket_connection_error(
    hass, test_charger, mock_ws_start, mock_aioclient, caplog
):
    """Test websocket update with connection error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # Mock _update_data_snapshot to raise TimeoutError
    with patch.object(
        coordinator, "_update_data_snapshot", side_effect=asyncio.TimeoutError
    ):
        caplog.clear()
        await coordinator.websocket_update()

    assert "Connection error updating data from websocket" in caplog.text
    # Verify no traceback (exc_info=True would log the traceback)
    assert "Traceback" not in caplog.text


async def test_websocket_unexpected_error(
    hass, test_charger, mock_ws_start, mock_aioclient, caplog
):
    """Test websocket update with unexpected error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    # Mock _update_data_snapshot to raise an unexpected Exception
    with patch.object(
        coordinator, "_update_data_snapshot", side_effect=Exception("Boom")
    ):
        caplog.clear()
        await coordinator.websocket_update()

    assert "Unexpected error parsing sensors" in caplog.text
    # Verify traceback IS present for unexpected exceptions
    assert "Traceback" in caplog.text


async def test_setup_entry_state_change_vehicle(
    hass, test_charger, mock_ws_start, caplog
):
    """Test state changes push vehicle SoC/range/ETA to the charger."""
    soc_entity = "sensor.vehicle_soc"
    range_entity = "sensor.vehicle_range"
    eta_entity = "sensor.vehicle_eta"

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        options={
            "vehicle_soc": soc_entity,
            "vehicle_range": range_entity,
            "vehicle_eta": eta_entity,
        },
        version=2,
    )
    # seed initial states before setup so listeners attach
    hass.states.async_set(soc_entity, "50")
    hass.states.async_set(range_entity, "200")
    hass.states.async_set(eta_entity, "3600")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    await hass.async_block_till_done()

    hass.states.async_set(soc_entity, "75")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (vehicle_soc: 75)" in caplog.text

    hass.states.async_set(range_entity, "240")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (vehicle_range: 240)" in caplog.text

    hass.states.async_set(eta_entity, "1800")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (vehicle_eta: 1800)" in caplog.text

    # non-numeric value -> warning logged and None sent
    caplog.clear()
    hass.states.async_set(soc_entity, "invalid")
    await hass.async_block_till_done()
    assert "Non-numeric state for vehicle SoC sensor: invalid" in caplog.text

    caplog.clear()
    hass.states.async_set(range_entity, "invalid")
    await hass.async_block_till_done()
    assert "Non-numeric state for vehicle range sensor: invalid" in caplog.text

    caplog.clear()
    hass.states.async_set(eta_entity, "invalid")
    await hass.async_block_till_done()
    assert "Non-numeric state for vehicle ETA sensor: invalid" in caplog.text

    # unavailable/unknown/empty states -> None sent (no warning)
    caplog.clear()
    hass.states.async_set(soc_entity, "unknown")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (vehicle_soc: None)" in caplog.text

    caplog.clear()
    hass.states.async_set(range_entity, "unavailable")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (vehicle_range: None)" in caplog.text

    caplog.clear()
    hass.states.async_set(eta_entity, "")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (vehicle_eta: None)" in caplog.text

    # firmware that doesn't support the push -> debug logged, no crash
    caplog.clear()
    with patch(
        "custom_components.openevse.OpenEVSE.soc",
        side_effect=UnsupportedFeature,
    ):
        hass.states.async_set(soc_entity, "55")
        hass.states.async_set(range_entity, "210")
        hass.states.async_set(eta_entity, "900")
        await hass.async_block_till_done()
    assert "Vehicle SoC push not supported by firmware." in caplog.text
    assert "Vehicle range push not supported by firmware." in caplog.text
    assert "Vehicle ETA push not supported by firmware." in caplog.text

    # connection error on push -> warning logged, no crash
    caplog.clear()
    with patch(
        "custom_components.openevse.OpenEVSE.soc",
        side_effect=TimeoutError,
    ):
        hass.states.async_set(soc_entity, "56")
        hass.states.async_set(range_entity, "211")
        hass.states.async_set(eta_entity, "901")
        await hass.async_block_till_done()
    assert "Error connecting to device:" in caplog.text


async def test_setup_entry_state_change_home_battery(
    hass, test_charger, mock_ws_start, caplog
):
    """Test state changes push home battery SoC/power to the charger."""
    soc_entity = "sensor.home_battery_soc"
    power_entity = "sensor.home_battery_power"

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        options={
            "home_battery_soc": soc_entity,
            "home_battery_power": power_entity,
        },
        version=2,
    )
    # seed initial states before setup so listeners attach
    hass.states.async_set(soc_entity, "60")
    hass.states.async_set(power_entity, "0")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    await hass.async_block_till_done()

    hass.states.async_set(soc_entity, "82")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (home_battery_soc: 82)" in caplog.text

    hass.states.async_set(power_entity, "-1500")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (home_battery_power: -1500)" in caplog.text

    # non-numeric value -> warning logged and None sent
    caplog.clear()
    hass.states.async_set(soc_entity, "invalid")
    await hass.async_block_till_done()
    assert "Non-numeric state for home battery SoC sensor: invalid" in caplog.text

    caplog.clear()
    hass.states.async_set(power_entity, "invalid")
    await hass.async_block_till_done()
    assert "Non-numeric state for home battery power sensor: invalid" in caplog.text

    # unavailable/empty states -> None sent (no warning)
    caplog.clear()
    hass.states.async_set(soc_entity, "unavailable")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (home_battery_soc: None)" in caplog.text

    caplog.clear()
    hass.states.async_set(power_entity, "unknown")
    await hass.async_block_till_done()
    assert "Sending sensor data to OpenEVSE: (home_battery_power: None)" in caplog.text

    # firmware that doesn't support the push -> debug logged, no crash
    caplog.clear()
    with patch(
        "custom_components.openevse.OpenEVSE.home_battery",
        side_effect=UnsupportedFeature,
    ):
        hass.states.async_set(soc_entity, "70")
        hass.states.async_set(power_entity, "-500")
        await hass.async_block_till_done()
    assert "Home battery push not supported by firmware." in caplog.text

    # connection error on push -> warning logged, no crash
    caplog.clear()
    with patch(
        "custom_components.openevse.OpenEVSE.home_battery",
        side_effect=TimeoutError,
    ):
        hass.states.async_set(soc_entity, "71")
        hass.states.async_set(power_entity, "-501")
        await hass.async_block_till_done()
    assert "Error connecting to device:" in caplog.text


async def test_async_update_cooldown(hass, test_charger, mock_ws_start):
    """Test async_update_cooldown property of OpenEVSEUpdateCoordinator."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    manager = coordinator._manager

    # Save original state to restore later
    orig_status = manager._status.copy()
    orig_config = manager._config.copy()

    try:
        # Case 1: using_ethernet is True
        manager._status["eth_connected"] = True
        assert coordinator.async_update_cooldown == 2.0

        # Case 2: using_ethernet is False, wifi_firmware is v4.1.2
        manager._status["eth_connected"] = False
        manager._config["version"] = "v4.1.2"
        assert coordinator.async_update_cooldown == 15.0

        # Case 3: using_ethernet is False, wifi_firmware is v5.1.5
        manager._status["eth_connected"] = False
        manager._config["version"] = "v5.1.5"
        assert coordinator.async_update_cooldown == 5.0

        # Case 4: wifi_firmware is invalid or None
        manager._status["eth_connected"] = False
        manager._config["version"] = None
        assert coordinator.async_update_cooldown == 15.0
    finally:
        manager._status = orig_status
        manager._config = orig_config


async def test_async_setup(hass):
    """Test async_setup disallows YAML configuration and returns True."""
    assert await async_setup(hass, {})
    assert CONFIG_SCHEMA is not None


async def test_repair_issues_sync(hass, test_charger, mock_ws_start, mock_aioclient):
    """Test advisory notifications create and clear repair issues."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    notif_data = {
        "count": 2,
        "max_severity": "critical",
        "notifications": [
            {
                "id": "safety.ground_check",
                "category": "safety",
                "severity": "critical",
                "sticky": False,
                "acked": False,
            },
            {
                "id": "wifi.weak_signal",
                "category": "connectivity",
                "severity": "warning",
                "sticky": False,
                "acked": False,
            },
        ],
    }
    notif_data_updated = {
        "count": 1,
        "max_severity": "warning",
        "notifications": [
            {
                "id": "safety.ground_check",
                "category": "safety",
                "severity": "critical",
                "sticky": False,
                "acked": True,
            },
            {
                "id": "wifi.weak_signal",
                "category": "connectivity",
                "severity": "warning",
                "sticky": False,
                "acked": False,
            },
        ],
    }
    responses = [
        json.dumps(notif_data),
        json.dumps(notif_data_updated),
    ]

    async def notif_response(method, url, data):
        text = responses.pop(0) if responses else "{}"
        return AiohttpClientMockResponse(
            method=method,
            url=url,
            status=200,
            text=text,
        )

    mock_aioclient.get(
        "http://openevse.test.tld/notifications",
        side_effect=notif_response,
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    issue_registry = ir.async_get(hass)
    issue_ground = issue_registry.async_get_issue(
        DOMAIN, f"advisory_{entry.entry_id}_safety.ground_check"
    )
    assert issue_ground is not None
    assert issue_ground.severity == ir.IssueSeverity.CRITICAL
    assert issue_ground.is_fixable is True

    issue_wifi = issue_registry.async_get_issue(
        DOMAIN, f"advisory_{entry.entry_id}_wifi.weak_signal"
    )
    assert issue_wifi is not None
    assert issue_wifi.severity == ir.IssueSeverity.WARNING

    # Next update: ground_check is resolved/acked
    await coordinator.async_check_repair_issues()
    await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"advisory_{entry.entry_id}_safety.ground_check"
        )
        is None
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"advisory_{entry.entry_id}_wifi.weak_signal"
        )
        is not None
    )


async def test_repair_fix_flow(hass, test_charger, mock_ws_start, mock_aioclient):
    """Test fixing an advisory repair issue acknowledges it on the charger."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    mock_aioclient.post(
        "http://openevse.test.tld/notifications/ack",
        status=200,
        text='{"msg": "OK"}',
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    issue_id = f"advisory_{entry.entry_id}_safety.ground_check"
    flow = await async_create_fix_flow(
        hass,
        issue_id,
        {"entry_id": entry.entry_id, "notification_id": "safety.ground_check"},
    )
    flow.hass = hass

    # Step init shows confirm form
    step_init = await flow.async_step_init()
    assert step_init["type"] == "form"
    assert step_init["step_id"] == "confirm"

    # Step confirm submits and creates entry
    result = await flow.async_step_confirm(user_input={})
    assert result["type"] == "create_entry"

    # Test fallback flow when no data is provided
    fallback_flow = await async_create_fix_flow(hass, "some_issue", None)
    assert fallback_flow is not None


async def test_repair_issues_cleared_on_unload(
    hass, test_charger, mock_ws_start, mock_aioclient
):
    """Test repair issues are cleaned up when the integration entry is unloaded."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    notif_data = {
        "count": 1,
        "max_severity": "warning",
        "notifications": [
            {
                "id": "safety.ground_check",
                "category": "safety",
                "severity": "warning",
                "sticky": False,
                "acked": False,
            }
        ],
    }
    mock_aioclient.get(
        "http://openevse.test.tld/notifications",
        status=200,
        text=json.dumps(notif_data),
    )

    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    await coordinator.async_check_repair_issues()
    await hass.async_block_till_done()

    issue_registry = ir.async_get(hass)
    issue_id = f"advisory_{entry.entry_id}_safety.ground_check"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # Unload entry
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_repair_fix_flow_error_handling(
    hass, test_charger, mock_ws_start, mock_aioclient, caplog
):
    """Test error handling in repair fix flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    manager = entry.runtime_data.manager
    manager.acknowledge_notification = AsyncMock(
        side_effect=OpenevseHttpCommandFailedError("Device failed to acknowledge")
    )

    issue_id = f"advisory_{entry.entry_id}_safety.ground_check"
    flow = await async_create_fix_flow(
        hass,
        issue_id,
        {"entry_id": entry.entry_id, "notification_id": "safety.ground_check"},
    )
    flow.hass = hass

    with caplog.at_level(logging.ERROR):
        result = await flow.async_step_confirm(user_input={})
        assert result["type"] == "create_entry"
        assert "Failed to acknowledge notification" in caplog.text


async def test_async_process_notifications_edge_cases(hass):
    """Test defensive guards and severity parsing in async_process_notifications."""
    # 1. Non-dict notifications_data
    assert async_process_notifications(hass, "test_entry", None) == set()
    assert async_process_notifications(hass, "test_entry", "not_a_dict") == set()

    # 2. Non-list notifications key
    assert (
        async_process_notifications(hass, "test_entry", {"notifications": "not_a_list"})
        == set()
    )

    # 3. Item is not a dict or missing id
    result = async_process_notifications(
        hass,
        "test_entry",
        {
            "notifications": [
                "not_a_dict",
                {"id": None},
                {"no_id": True},
                {"id": 12345},  # not a string
                {
                    "id": "safety.error_item",
                    "severity": "error",
                    "category": "safety",
                    "acked": False,
                },
            ]
        },
    )
    assert result == {"advisory_test_entry_safety.error_item"}

    issue_registry = ir.async_get(hass)
    issue = issue_registry.async_get_issue(
        DOMAIN, "advisory_test_entry_safety.error_item"
    )
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.ERROR


async def test_coordinator_repair_issues_exceptions(
    hass, test_charger, mock_ws_start, mock_aioclient, caplog
):
    """Test coordinator handles exceptions during async_check_repair_issues."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CHARGER_NAME,
        data=CONFIG_DATA,
        version=2,
    )
    mock_aioclient.get(
        "http://openevse.test.tld/notifications",
        status=200,
        text="{}",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator
    manager = entry.runtime_data.manager

    # Connection error
    with (
        patch.object(manager, "get_notifications", side_effect=asyncio.TimeoutError),
        caplog.at_level(logging.DEBUG),
    ):
        await coordinator.async_check_repair_issues()
        assert "Connection error retrieving notifications" in caplog.text

    # CommandFailedError from the library, not the integration's own class
    with (
        patch.object(
            manager,
            "get_notifications",
            side_effect=OpenevseHttpCommandFailedError("Command failed"),
        ),
        caplog.at_level(logging.DEBUG),
    ):
        await coordinator.async_check_repair_issues()
        assert "Error checking notifications" in caplog.text

    # EndpointNotFound stops further checks until the entry is reloaded
    with (
        patch.object(
            manager,
            "get_notifications",
            side_effect=EndpointNotFound("Endpoint not found"),
        ) as mock_get_endpoint,
        caplog.at_level(logging.DEBUG),
    ):
        await coordinator.async_check_repair_issues()
        assert "Notifications not supported, not checking again" in caplog.text
        assert coordinator._notifications_supported is False
        await coordinator.async_check_repair_issues()
        assert mock_get_endpoint.call_count == 1

    # Re-enable notifications to test unexpected exception
    coordinator._notifications_supported = True

    # Unexpected Exception
    with (
        patch.object(
            manager,
            "get_notifications",
            side_effect=RuntimeError("Unexpected error"),
        ),
        caplog.at_level(logging.WARNING),
    ):
        await coordinator.async_check_repair_issues()
        assert "Unexpected error checking notifications" in caplog.text

    # UnsupportedFeature stops further checks until the entry is reloaded
    with (
        patch.object(
            manager,
            "get_notifications",
            side_effect=UnsupportedFeature("Not supported"),
        ) as mock_get,
        caplog.at_level(logging.DEBUG),
    ):
        await coordinator.async_check_repair_issues()
        assert "Notifications not supported, not checking again" in caplog.text
        assert coordinator._notifications_supported is False
        await coordinator.async_check_repair_issues()
        assert mock_get.call_count == 1
