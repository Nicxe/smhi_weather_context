"""Calendar and elapsed-day comparisons through real Home Assistant entities."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, UnitOfSpeed
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
import pytest
from test_pthbv import complete_pthbv

from custom_components.smhi_weather_context import coordinator as coordinator_module
from custom_components.smhi_weather_context.api import SmhiApiUnavailableError
from custom_components.smhi_weather_context.const import (
    CONF_COMPARISON_YEARS,
    CONF_ENABLE_PRECIPITATION,
    CONF_LOCATION_ID,
    DOMAIN,
)
from custom_components.smhi_weather_context.metobs import MetObsClient
from custom_components.smhi_weather_context.models import Observation
from custom_components.smhi_weather_context.pthbv import PthbvClient
from custom_components.smhi_weather_context.storage import CacheRecord, SourceCache

STOCKHOLM = ZoneInfo("Europe/Stockholm")


def _archive(midnight: datetime) -> str:
    """Include both local days, with distinct values for each hour."""
    rows = ["Datum;Tid (UTC);Varde;Kvalitet"]
    for offset in range(10, 0, -1):
        start = midnight.replace(year=midnight.year - offset).astimezone(UTC)
        for hour in range(-24, 24):
            stamp = start + timedelta(hours=hour)
            # Distinct previous years catch an off-by-one on December 31.
            value = hour if hour >= 0 else 24 + hour + offset
            rows.append(f"{stamp:%Y-%m-%d;%H:%M:%S};{value};G")
    return "\n".join(rows)


@pytest.mark.asyncio
@pytest.mark.usefixtures("no_smhi_network")
@pytest.mark.parametrize("month", [1, 7])
async def test_midnight_and_first_hours_in_home_assistant(
    hass: HomeAssistant,
    smhi_config_entry,
    month: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Climate changes at midnight, while elapsed means need a completed hour."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_COMPARISON_YEARS: [1, 3, 10],
            CONF_ENABLE_PRECIPITATION: True,
        },
    )
    midnight = datetime(2026, month, 1, tzinfo=STOCKHOLM)
    archive = _archive(midnight)

    async def climate(_location, start, end, **kwargs):
        series = complete_pthbv(start, end)
        series["point_values"][0]["t"] = [
            7.0 if d.endswith(f"-{month:02d}-01") else 1.0 for d in series["dates"]
        ]
        return series

    async def current(_parameter, _station):
        now = clock.now.return_value.replace(minute=0)
        return [Observation(now - timedelta(hours=h), 10.0) for h in range(24)], {}

    registry = er.async_get(hass)

    def state(key: str) -> str | float:
        uid = f"{entry.data[CONF_LOCATION_ID]}_{key}"
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, uid)
        assert entity_id is not None
        sensor = hass.states.get(entity_id)
        assert sensor is not None
        if sensor.state == STATE_UNAVAILABLE:
            return sensor.state
        if (
            sensor.attributes.get("unit_of_measurement")
            == UnitOfSpeed.KILOMETERS_PER_HOUR
        ):
            return round(float(sensor.state) / 3.6, 2)
        return float(sensor.state)

    with (
        patch.object(coordinator_module, "datetime", wraps=datetime) as clock,
        patch.object(MetObsClient, "async_latest_day", side_effect=current),
        patch.object(MetObsClient, "async_corrected_archive", return_value=archive),
        patch.object(PthbvClient, "async_daily", side_effect=climate),
    ):
        clock.now.return_value = midnight.astimezone(UTC) - timedelta(minutes=30)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        coordinator = entry.runtime_data.coordinator
        try:
            assert state("temperature_climate_normal") == 1
            assert state("temperature_today_mean") == 10
            clock.now.return_value += timedelta(hours=1)
            await coordinator.async_refresh()
            assert state("temperature_climate_normal") == 7
            assert state("temperature_now") == 10
            assert state("temperature_climate_anomaly") == STATE_UNAVAILABLE
            assert len(coordinator.data.values) == 35
            assert sum(v is None for v in coordinator.data.values.values()) == 17
            assert coordinator.data.values["smhi_data_fresh"]
            for kind in ("temperature", "wind"):
                assert state(f"{kind}_same_hour_1_year") == 24
                for suffix in (
                    "today_mean",
                    "today_mean_1_year",
                    "10_year_mean",
                    "deviation_10_year",
                ):
                    assert state(f"{kind}_{suffix}") == STATE_UNAVAILABLE

            for hour in range(23):
                clock.now.return_value += timedelta(hours=1)
                await coordinator.async_refresh()
                for kind in ("temperature", "wind"):
                    assert state(f"{kind}_same_hour_1_year") == hour
                    assert state(f"{kind}_today_mean_1_year") == hour / 2
                    assert state(f"{kind}_10_year_mean") == hour / 2
                    assert state(f"{kind}_deviation_10_year") == 10 - hour / 2
                assert state("temperature_climate_anomaly") == 3
        finally:
            assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("no_smhi_network")
@pytest.mark.parametrize("wind_outage", [False, True])
async def test_slow_archive_rollover_events(
    hass, smhi_config_entry, clock, tmp_path, monkeypatch, wind_outage
):
    """Track every HA transition from yesterday's 23:00 to today's 00:00."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    midnight = datetime(2026, 12, 27, tzinfo=STOCKHOLM)
    clock.now.return_value = midnight.astimezone(UTC) + timedelta(minutes=5)
    # A missing 23:00 sample two years ago must not be filled from another year.
    archive = "\n".join(
        row
        for row in _archive(midnight).splitlines()
        if not row.startswith("2024-12-26;22:00:00;")
    )
    record = CacheRecord(archive, clock.now.return_value, {})
    registry = er.async_get(hass)

    def enable(domain, key):
        return registry.async_get_or_create(
            domain, DOMAIN, f"{entry.data[CONF_LOCATION_ID]}_{key}", config_entry=entry
        ).entity_id

    comparisons = {
        enable("sensor", f"{kind}_same_hour_{offset}_year"): (kind, offset)
        for kind in ("temperature", "wind")
        for offset in (1, 3, 10)
    }
    fresh = enable("binary_sensor", "smhi_data_fresh")
    changes = {entity_id: [] for entity_id in (*comparisons, fresh)}
    temperature_ready = asyncio.Event()

    @callback
    def track(event):
        entity_id = event.data["entity_id"]
        state = event.data["new_state"]
        changes[entity_id].append(state.state)
        if (
            entity_id in comparisons
            and comparisons[entity_id][0] == "temperature"
            and state.attributes.get("comparison_time") == midnight
        ):
            temperature_ready.set()

    async def current(_parameter, _station):
        return [Observation(clock.now.return_value.replace(minute=0), 8.0)], {}

    async def cached(key):
        return record if "_archive_" in key else None

    async def slow_cache(key):
        if key.startswith("temperature_"):
            await asyncio.sleep(1.1)  # Exceed the partial update deadline.
        elif wind_outage:
            return None
        else:
            await temperature_ready.wait()
        return record

    async def offline(_parameter, _station):
        # A slow download must not hold back a healthy station.
        await temperature_ready.wait()
        raise SmhiApiUnavailableError("HTTP 503", http_status=503)

    with (
        patch.object(MetObsClient, "async_latest_day", side_effect=current),
        patch.object(
            MetObsClient,
            "async_corrected_archive",
            side_effect=offline,
        ) as download,
        patch.object(PthbvClient, "async_daily", return_value=complete_pthbv()),
        patch.object(SourceCache, "async_get", side_effect=cached) as read,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        coordinator = entry.runtime_data.coordinator
        unsubscribe = async_track_state_change_event(hass, changes.keys(), track)
        try:
            assert hass.states.get(fresh).state == STATE_ON
            assert coordinator.data.values["temperature_same_hour_2_year"] is None
            previous = midnight - timedelta(hours=1)
            for entity_id, (_, offset) in comparisons.items():
                state = hass.states.get(entity_id)
                unit = state.attributes["unit_of_measurement"]
                factor = 3.6 if unit == UnitOfSpeed.KILOMETERS_PER_HOUR else 1
                assert float(state.state) == pytest.approx((23 + offset) * factor)
                assert state.attributes["comparison_time"] == previous

            read.side_effect = slow_cache
            clock.now.return_value += timedelta(hours=1)
            async with asyncio.timeout(4):
                await coordinator.async_refresh()
            await hass.async_block_till_done()
            assert coordinator.data.values["temperature_same_hour_2_year"] == 0
            assert changes[fresh] == ([STATE_OFF] if wind_outage else [])
            for entity_id, (kind, offset) in comparisons.items():
                if wind_outage and kind == "wind":
                    assert changes[entity_id] == [STATE_UNAVAILABLE]
                    continue
                state = hass.states.get(entity_id)
                assert changes[entity_id] == [state.state]
                assert float(state.state) == 0
                assert state.attributes["comparison_time"] == midnight
                assert state.attributes["observation_time"] == midnight.replace(
                    year=midnight.year - offset
                )
                assert state.attributes["last_source_update"] == record.stored_at

            if wind_outage:
                download.assert_awaited_once()
                assert coordinator.source_status["wind_history"].http_status == 503
                read.side_effect = cached
                clock.now.return_value += timedelta(minutes=30)
                await coordinator.async_refresh()
                await hass.async_block_till_done()
                assert changes[fresh] == [STATE_OFF, STATE_ON]
                for entity_id in comparisons:
                    assert float(hass.states.get(entity_id).state) == 0
            else:
                download.assert_not_awaited()
        finally:
            unsubscribe()
            assert await hass.config_entries.async_unload(entry.entry_id)
