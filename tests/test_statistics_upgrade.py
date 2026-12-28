"""Upgrade an isolated Recorder database without touching user data."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from homeassistant.components.recorder import history, statistics
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.components.sensor.recorder import validate_statistics
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
import pytest

from custom_components.smhi_weather_context import sensor
from custom_components.smhi_weather_context.const import CONF_LOCATION_ID, DOMAIN
from custom_components.smhi_weather_context.coordinator import (
    SmhiWeatherContextCoordinator,
)
from custom_components.smhi_weather_context.models import WeatherContextData

if (MAJOR_VERSION, MINOR_VERSION) < (2026, 11):
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
        do_adhoc_statistics,
    )
else:
    from pytest_homeassistant.components.recorder.common import (
        async_wait_recording_done,
        do_adhoc_statistics,
    )

DELTA_KEYS = ("temperature_deviation_10_year", "temperature_climate_anomaly")
BEARING = "wind_direction_degrees"
REFERENCE = "temperature_10_year_mean"
START = datetime(2026, 9, 3, 10, 55, tzinfo=UTC)
NEXT = START + timedelta(hours=1)


@pytest.fixture(autouse=True)
def _enable_custom_integrations(recorder_db_url, enable_custom_integrations) -> None:
    """Set up the isolated SQLite URL before the shared fixture initializes HA."""


def _legacy(desc: sensor.SmhiSensorDescription) -> sensor.SmhiSensorDescription:
    """Recreate only the three sensor descriptions changed by the upgrade."""
    if desc.key in DELTA_KEYS:
        return replace(desc, device_class=SensorDeviceClass.TEMPERATURE)
    if desc.key == BEARING:
        return replace(
            desc, device_class=None, state_class=SensorStateClass.MEASUREMENT
        )
    return desc


async def _setup_previous_release(hass, entry) -> None:
    with (
        patch.object(
            sensor,
            "TEMPERATURE_DESCRIPTIONS",
            tuple(map(_legacy, sensor.TEMPERATURE_DESCRIPTIONS)),
        ),
        patch.object(
            sensor,
            "CLIMATE_ANOMALY_DESCRIPTION",
            _legacy(sensor.CLIMATE_ANOMALY_DESCRIPTION),
        ),
        patch.object(
            sensor, "WIND_DESCRIPTIONS", tuple(map(_legacy, sensor.WIND_DESCRIPTIONS))
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)


async def _compile(hass, freezer, start):
    """Use Core's actual five-minute and hourly statistics jobs."""
    freezer.move_to(start + timedelta(minutes=5))
    await async_wait_recording_done(hass)
    do_adhoc_statistics(hass, start=start)
    await async_wait_recording_done(hass)


async def _hourly(hass, ids, unit):
    return await hass.async_add_executor_job(
        statistics.statistics_during_period,
        hass,
        START.replace(minute=0),
        NEXT + timedelta(minutes=5),
        set(ids.values()),
        "hour",
        {"temperature": unit, "temperature_delta": unit},
        {"mean"},
    )


@pytest.mark.usefixtures("recorder_mock", "no_smhi_network")
@pytest.mark.parametrize(
    ("old_units", "display_unit", "legacy_wind"),
    [
        (METRIC_SYSTEM, "°C", True),
        (METRIC_SYSTEM, "°F", True),
        (US_CUSTOMARY_SYSTEM, "°F", False),
        (US_CUSTOMARY_SYSTEM, "°C", False),
    ],
    ids=[
        "keep-celsius",
        "celsius-to-fahrenheit",
        "keep-fahrenheit",
        "fahrenheit-to-celsius",
    ],
)
async def test_existing_statistics(
    hass, freezer, smhi_config_entry, old_units, display_unit, legacy_wind
) -> None:
    """Keep the original registry identities and historical values after reload."""
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    prefix = entry.data[CONF_LOCATION_ID] + "_"
    previous = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        prefix + REFERENCE,
        suggested_object_id="reference_for_automation",
        config_entry=entry,
        capabilities={"state_class": "measurement"},
    )
    stored_unit = old_units.temperature_unit
    old_value = 2.0 if stored_unit == "°C" else 35.6
    new_value = 2.0 if display_unit == "°C" else 3.6
    deltas = dict.fromkeys(DELTA_KEYS, 2.0)
    initial = {**deltas, REFERENCE: 4.0, BEARING: 350.0 if legacy_wind else None}
    mocked = AsyncMock(return_value=WeatherContextData(values=initial))
    with patch.object(SmhiWeatherContextCoordinator, "_async_update_data", mocked):
        freezer.move_to(START)
        hass.config.units = old_units
        await _setup_previous_release(hass, entry)
        try:
            ids = {
                key: registry.async_get_entity_id("sensor", DOMAIN, prefix + key)
                for key in (*DELTA_KEYS, BEARING, REFERENCE)
            }
            assert all(ids.values())
            assert ids[REFERENCE] == previous.entity_id
            await _compile(hass, freezer, START)
            old = await _hourly(hass, ids, stored_unit)
            for key in DELTA_KEYS:
                assert old[ids[key]][0]["mean"] == pytest.approx(old_value)

            # A user preference must survive an upgrade. Separate the timestamps
            # so Recorder can order the old and new states unambiguously.
            if display_unit != stored_unit:
                freezer.move_to(NEXT - timedelta(minutes=1))
                for key in DELTA_KEYS:
                    registry.async_update_entity_options(
                        ids[key], "sensor", {"unit_of_measurement": display_unit}
                    )
                await hass.async_block_till_done()
            freezer.move_to(NEXT - timedelta(seconds=30))
            current = {**deltas, REFERENCE: 5.0}
            mocked.return_value = WeatherContextData(values={**current, BEARING: 350.0})
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=True)
            for key, entity_id in ids.items():
                assert (
                    registry.async_get_entity_id("sensor", DOMAIN, prefix + key)
                    == entity_id
                )
            for key in DELTA_KEYS:
                state = hass.states.get(ids[key])
                assert state.attributes["unit_of_measurement"] == display_unit
                assert float(state.state) == pytest.approx(new_value)

            # The two measurements span equal halves of one five-minute period.
            freezer.move_to(NEXT + timedelta(seconds=150))
            entry.runtime_data.coordinator.async_set_updated_data(
                WeatherContextData(values={**current, BEARING: 10.0})
            )
            await _compile(hass, freezer, NEXT)
            updated = await _hourly(hass, ids, stored_unit)
            metadata = await hass.async_add_executor_job(statistics.get_metadata, hass)
            issues = await hass.async_add_executor_job(validate_statistics, hass, {})
            for key in DELTA_KEYS:
                assert ids[key] not in issues
                assert metadata[ids[key]][1]["unit_class"] == "temperature_delta"
                # Core converts new values without rewriting the legacy °F offset.
                assert [row["mean"] for row in updated[ids[key]]] == pytest.approx(
                    [old_value, 2.0 if stored_unit == "°C" else 3.6]
                )
            assert previous.entity_id not in issues
            assert [
                row["mean"] for row in updated[previous.entity_id]
            ] == pytest.approx([4.0, 5.0] if stored_unit == "°C" else [39.2, 41.0])
            wind = ids[BEARING]
            if legacy_wind:
                # Core keeps the old arithmetic series and refuses to mix means.
                assert [issue.type for issue in issues[wind]] == ["mean_type_changed"]
                assert updated[wind] == old[wind]
                raw = await hass.async_add_executor_job(
                    history.get_significant_states,
                    hass,
                    START - timedelta(minutes=1),
                    NEXT + timedelta(minutes=5),
                    [wind],
                )
                assert float(raw[wind][0].state) == 350.0
                assert float(raw[wind][-1].state) == 10.0
            else:
                assert wind not in issues
                assert abs(updated[wind][0]["mean"] - 180) == pytest.approx(180)
        finally:
            assert await hass.config_entries.async_unload(entry.entry_id)
