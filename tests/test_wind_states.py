"""Verify wind observations and partial outages on Home Assistant's entity platform."""

from datetime import timedelta
import logging
from unittest.mock import patch

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
import pytest
from test_history_recovery import DAY_A, _archive_payload
from test_pthbv import complete_pthbv

from custom_components.smhi_weather_context.api import SmhiApiUnavailableError
from custom_components.smhi_weather_context.const import (
    CONF_LOCATION_ID,
    DOMAIN,
    PARAM_TEMPERATURE,
    PARAM_WIND_DIRECTION,
    PARAM_WIND_GUST,
    PARAM_WIND_SPEED,
)
from custom_components.smhi_weather_context.metobs import MetObsClient
from custom_components.smhi_weather_context.models import Observation
from custom_components.smhi_weather_context.pthbv import PthbvClient


@pytest.mark.usefixtures("no_smhi_network", "clock")
async def test_direction_states_during_speed_outage(
    hass, smhi_config_entry, tmp_path, monkeypatch, caplog
):
    """Keep good sources live through calm, variable wind, north and recovery."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    readings = {
        PARAM_TEMPERATURE: 8.0,
        PARAM_WIND_SPEED: 0.0,
        PARAM_WIND_DIRECTION: 0.0,
        PARAM_WIND_GUST: 2.0,
    }

    def state(key):
        uid = f"{entry.data[CONF_LOCATION_ID]}_{key}"
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, uid)
        assert entity_id
        result = hass.states.get(entity_id)
        assert result
        return result

    async def latest(parameter, station):
        value = readings[parameter]
        if value is None:
            raise SmhiApiUnavailableError("HTTP 503", http_status=503)
        return [Observation(DAY_A - timedelta(hours=i), value) for i in range(13)], {}

    with (
        patch.object(MetObsClient, "async_latest_day", side_effect=latest),
        patch.object(
            MetObsClient, "async_corrected_archive", return_value=_archive_payload()
        ) as archive,
        patch.object(PthbvClient, "async_daily", return_value=complete_pthbv()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        try:
            await hass.async_block_till_done(wait_background_tasks=True)
            coordinator = entry.runtime_data.coordinator
            assert coordinator.data.values["smhi_data_fresh"]
            assert float(state("wind_speed_now").state) == 0
            assert state("wind_direction").state == "calm_or_variable"
            bearing = state("wind_direction_degrees")
            assert bearing.state == STATE_UNAVAILABLE
            history = state("wind_same_hour_1_year")
            assert float(history.state) > 0

            readings[PARAM_WIND_SPEED] = 3.0
            await coordinator.async_refresh()
            assert float(state("wind_speed_now").state) > 0
            assert state("wind_direction").state == "calm_or_variable"
            assert state("wind_direction_degrees").state == STATE_UNAVAILABLE

            readings.update(
                {
                    PARAM_TEMPERATURE: 9.0,
                    PARAM_WIND_SPEED: None,
                    PARAM_WIND_DIRECTION: 360.0,
                    PARAM_WIND_GUST: 6.0,
                }
            )
            previous_gust = float(state("wind_gust").state)
            await coordinator.async_refresh()
            assert coordinator.last_update_success
            assert not coordinator.data.values["smhi_data_fresh"]
            assert state("wind_speed_now").state == STATE_UNAVAILABLE
            assert state("wind_direction").state == "N"
            recovered = state("wind_direction_degrees")
            assert recovered.entity_id == bearing.entity_id
            assert float(recovered.state) == 360
            assert float(state("wind_gust").state) > previous_gust
            assert float(state("temperature_now").state) == 9
            assert state("wind_same_hour_1_year").state == history.state
            assert not ir.async_get(hass).async_get_issue(
                DOMAIN, f"{entry.entry_id}_wind_station"
            )

            readings[PARAM_WIND_SPEED] = 5.0
            await coordinator.async_refresh()
            assert coordinator.data.values["smhi_data_fresh"]
            assert float(state("wind_speed_now").state) > 0
            assert archive.await_count == 2
            assert not [
                record
                for record in caplog.records
                if record.levelno >= logging.WARNING
                and record.name.startswith(
                    (f"custom_components.{DOMAIN}", "homeassistant.components.sensor")
                )
            ]
        finally:
            assert await hass.config_entries.async_unload(entry.entry_id)
