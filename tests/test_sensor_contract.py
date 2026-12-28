"""Real Home Assistant sensor conversions and compatibility across reloads."""

from datetime import timedelta
from unittest.mock import patch

from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
import pytest
from test_coordinator_coverage import _coordinator, _options, _target
from test_history_recovery import DAY_A, _archive_payload
from test_pthbv import complete_pthbv

from custom_components.smhi_weather_context.const import CONF_LOCATION_ID, DOMAIN
from custom_components.smhi_weather_context.metobs import MetObsClient
from custom_components.smhi_weather_context.models import (
    Observation,
    SourceStatus,
    WeatherContextData,
)
from custom_components.smhi_weather_context.pthbv import PthbvClient


@pytest.mark.usefixtures("no_smhi_network", "clock")
@pytest.mark.parametrize(
    ("units", "unit", "factor"),
    [(METRIC_SYSTEM, "°C", 1), (US_CUSTOMARY_SYSTEM, "°F", 1.8)],
)
async def test_real_states_and_existing_series(
    hass, smhi_config_entry, tmp_path, monkeypatch, units, unit, factor
):
    """Check physical units and preserve a user's historical entity and its statistics."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    monkeypatch.setattr(hass.config, "units", units)
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    prefix = entry.data[CONF_LOCATION_ID] + "_"
    previous = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        prefix + "temperature_10_year_mean",
        suggested_object_id="my_reference",
        config_entry=entry,
        capabilities={"state_class": "measurement"},
    )
    registry.async_update_entity(previous.entity_id, name="Reference for automation")

    def state(key):
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, prefix + key)
        assert entity_id
        return hass.states.get(entity_id)

    samples = [Observation(DAY_A - timedelta(hours=i), 8) for i in range(13)]
    with (
        patch.object(
            MetObsClient, "async_corrected_archive", return_value=_archive_payload()
        ),
        patch.object(MetObsClient, "async_latest_day", return_value=(samples, {})),
        patch.object(PthbvClient, "async_daily", return_value=complete_pthbv()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        try:
            await hass.async_block_till_done(wait_background_tasks=True)
            coordinator = entry.runtime_data.coordinator
            deviation = state("temperature_deviation_10_year")
            assert float(deviation.state) == pytest.approx(2 * factor)
            assert deviation.attributes["unit_of_measurement"] == unit
            assert deviation.attributes["sample_count"] == 10
            assert deviation.attributes["current_sample_count"] == 12
            assert (
                state("temperature_historical_percentile").attributes["sample_count"]
                == 10
            )
            assert (
                state("temperature_today_mean_1_year").attributes["sample_count"] == 10
            )
            assert float(state("temperature_now").state) == pytest.approx(
                8 * factor + (32 if factor != 1 else 0)
            )
            angle = state("wind_direction_degrees")
            assert angle.attributes["device_class"] == "wind_direction"
            assert angle.attributes["state_class"] == "measurement_angle"
            assert "calm_or_variable" in state("wind_direction").attributes["options"]
            for value in (2, -2, 0):
                for key in (
                    "temperature_deviation_10_year",
                    "temperature_climate_anomaly",
                ):
                    coordinator.data.values[key] = value
                    coordinator.async_set_updated_data(coordinator.data)
                    result = state(key)
                    assert result.attributes["device_class"] == "temperature_delta"
                    assert result.attributes["unit_of_measurement"] == unit
                    assert float(result.state) == pytest.approx(value * factor)

            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=True)
            legacy = state("temperature_10_year_mean")
            assert legacy.entity_id == previous.entity_id
            assert legacy.attributes["state_class"] == "measurement"
            assert (
                registry.async_get(previous.entity_id).name
                == "Reference for automation"
            )
            for key in (
                "wind_10_year_mean",
                "temperature_same_hour_1_year",
                "temperature_climate_normal",
            ):
                assert "state_class" not in state(key).attributes
        finally:
            assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("kind", ["temperature", "wind"])
@pytest.mark.parametrize("stale", ["current", "history", None])
async def test_provenance_matches_hours_and_actual_sample_years(kind, stale):
    """Extra comparison years are single samples, never a continuous 30-year period."""
    coordinator, *_ = _coordinator(
        options=_options(wind=True, climate=True, comparison_years=(1, 20, 30))
    )
    target = _target(hour=7)
    now = target + timedelta(hours=1, minutes=5)
    downloaded = now - timedelta(days=4)
    current = [
        Observation(target.replace(hour=i), 8)
        for i in range(6 if stale == "current" else 8)
    ]
    years = [target.year - i for i in (*range(1, 11), 20)]
    archive = [
        Observation(target.replace(year=year, hour=i), year - 2000)
        for year in years
        for i in range(8)
    ]
    coordinator._history_status[kind] = SourceStatus(
        available=True, stale=stale == "history", last_update=downloaded
    )
    data = WeatherContextData()
    if kind == "temperature":
        coordinator._temperature_history = archive
        coordinator._populate_temperature(data, current, target, now)
        coordinator._climate_values = dict.fromkeys(range(1991, 2021), 5.0)
        coordinator._history_status["climate"] = coordinator._history_status[kind]
        coordinator._populate_climate(data, target)
        for extreme in ("min", "max"):
            attrs = data.attributes[f"temperature_historical_{extreme}"]
            assert attrs["sample_count"] == 11
            assert attrs["sample_years"] == sorted(years)
            assert attrs["data_quality"] == ("stale" if stale == "history" else "good")
        anomaly = data.attributes["temperature_climate_anomaly"]
        assert anomaly["station_id"] == 71420
        assert anomaly["sample_count"] == 30
        assert anomaly["current_sample_count"] == len(current)
        assert anomaly["current_observation_time"] == current[-1].time
        assert anomaly["data_quality"] == ("stale" if stale else "good")
    else:
        coordinator._wind_history = archive
        coordinator._populate_wind(data, current, [], [], target, now)
    for name in ("historical_percentile", "deviation_10_year"):
        attrs = data.attributes[f"{kind}_{name}"]
        used = years if name == "historical_percentile" else years[:10]
        assert attrs["sample_years"] == sorted(used)
        assert attrs["sample_count"] == len(used)
        assert attrs["observation_time"] == target
        assert attrs["last_source_update"] == downloaded
        assert attrs["current_sample_count"] == len(current)
        assert attrs["current_observation_time"] == current[-1].time
        assert attrs["data_quality"] == ("stale" if stale else "good")
    for metric, count in (("same_hour", 1), ("today_mean", 8)):
        attrs = data.attributes[f"{kind}_{metric}_1_year"]
        assert attrs["observation_time"] == target.replace(year=target.year - 1)
        assert attrs["comparison_time"] == target
        assert attrs["sample_count"] == count
        assert attrs["last_source_update"] == downloaded
    assert data.attributes[f"{kind}_today_mean_30_year"]["sample_count"] == 0


@pytest.mark.usefixtures("no_smhi_network", "clock")
async def test_existing_automation_still_triggers_after_reload(
    hass, smhi_config_entry, tmp_path, monkeypatch
):
    """Use a real Core numeric-state trigger pointing at a custom entity ID."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    key = "temperature_deviation_10_year"
    previous = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{entry.data[CONF_LOCATION_ID]}_{key}",
        suggested_object_id="garden_deviation",
        config_entry=entry,
        capabilities={"state_class": "measurement"},
        original_device_class="temperature",
    )
    trigger = {"trigger": "numeric_state", "entity_id": previous.entity_id, "above": 5}
    rule = {
        "alias": "Warm garden",
        "triggers": [trigger],
        "actions": [{"event": "smhi_warm_garden"}],
    }
    samples = [Observation(DAY_A - timedelta(hours=i), 8) for i in range(13)]
    events = []
    unsubscribe = hass.bus.async_listen("smhi_warm_garden", events.append)
    with (
        patch.object(
            MetObsClient, "async_corrected_archive", return_value=_archive_payload()
        ),
        patch.object(MetObsClient, "async_latest_day", return_value=(samples, {})),
        patch.object(PthbvClient, "async_daily", return_value=complete_pthbv()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        try:
            await hass.async_block_till_done(wait_background_tasks=True)
            assert await async_setup_component(
                hass, "automation", {"automation": [rule]}
            )
            await hass.async_block_till_done()
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert not events
            state = hass.states.get(previous.entity_id)
            assert state.attributes["device_class"] == "temperature_delta"
            assert float(state.state) == 2
            coordinator = entry.runtime_data.coordinator
            coordinator.data.values[key] = 6
            coordinator.async_set_updated_data(coordinator.data)
            await hass.async_block_till_done()
            assert len(events) == 1
        finally:
            unsubscribe()
            assert await hass.config_entries.async_unload(entry.entry_id)


async def test_missing_precipitation_is_not_marked_as_good():
    """A missing climate series has no source time and cannot have good quality."""
    coordinator, *_ = _coordinator(options=_options(climate=True, precipitation=True))
    data = WeatherContextData()
    coordinator._populate_climate(data, _target())
    for key in (
        "precipitation_climate_normal",
        "precipitation_10_year_mean",
        "precipitation_historical_max",
    ):
        assert data.values[key] is None
        assert data.attributes[key]["data_quality"] == "unavailable"
        assert "last_source_update" not in data.attributes[key]
