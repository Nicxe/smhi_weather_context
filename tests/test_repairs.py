"""Offline repair-registry contract tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ha_compat import MockConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
import pytest
from test_history_recovery import DAY_A, _archive_payload

from custom_components.smhi_weather_context.api import SmhiApiConnectionError
from custom_components.smhi_weather_context.const import (
    CONF_COMPARISON_YEARS,
    CONF_ENABLE_CLIMATE,
    CONF_ENABLE_WIND,
    CONF_LOCATION_ID,
    CONF_WIND_STATION,
    DOMAIN,
    PARAM_WIND_DIRECTION,
)
from custom_components.smhi_weather_context.metobs import MetObsClient
from custom_components.smhi_weather_context.models import Observation
from custom_components.smhi_weather_context.repairs import (
    async_clear_station_issue,
    async_create_station_issue,
)


def test_create_station_issue_is_actionable_and_stable() -> None:
    """An invalid station creates one deterministic, translated error repair."""
    hass = SimpleNamespace()

    with patch.object(ir, "async_create_issue") as create_issue:
        async_create_station_issue(hass, "entry-repair-qa", "wind", 72420)

    create_issue.assert_called_once_with(
        hass,
        DOMAIN,
        "entry-repair-qa_wind_station",
        data={"station_id": 72420},
        **(
            {"config_entry_id": "entry-repair-qa"}
            if hasattr(ir.IssueEntry, "config_entry_id")
            else {}
        ),
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="wind_station_unavailable",
        translation_placeholders={"station_id": "72420"},
    )


def test_clear_station_issue_uses_same_identity() -> None:
    """Repair cleanup targets the exact issue created for that entry and source."""
    hass = SimpleNamespace()

    with patch.object(ir, "async_delete_issue") as delete_issue:
        async_clear_station_issue(hass, "entry-repair-qa", "temperature")

    delete_issue.assert_called_once_with(
        hass, DOMAIN, "entry-repair-qa_temperature_station"
    )


@pytest.mark.usefixtures("no_smhi_network", "clock")
async def test_repairs_follow_station_and_keep_entity_on_reenable(
    hass: HomeAssistant,
    smhi_config_entry: MockConfigEntry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only retire an issue if that station no longer applies or is validated."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ENABLE_CLIMATE: False}
    )
    issues = ir.async_get(hass)
    registry = er.async_get(hass)
    uid = f"{entry.data[CONF_LOCATION_ID]}_wind_speed_now"
    issue_id = f"{entry.entry_id}_wind_station"

    async def set_wind(enabled: bool) -> None:
        flow = hass.config_entries.options
        result = await flow.async_init(entry.entry_id)
        await flow.async_configure(
            result["flow_id"],
            {
                **entry.options,
                CONF_ENABLE_WIND: enabled,
                CONF_COMPARISON_YEARS: ["1", "3"],
            },
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.options[CONF_ENABLE_WIND] is enabled

    with (
        patch.object(
            MetObsClient,
            "async_validate_station",
            side_effect=lambda parameter, _station: parameter != PARAM_WIND_DIRECTION,
        ) as validate,
        patch.object(
            MetObsClient, "async_corrected_archive", return_value=_archive_payload()
        ),
        patch.object(
            MetObsClient, "async_latest_day", return_value=([Observation(DAY_A, 4)], {})
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        try:
            await hass.async_block_till_done(wait_background_tasks=True)
            issue = issues.async_get_issue(DOMAIN, issue_id)
            assert issue is not None
            if hasattr(ir.IssueEntry, "config_entry_id"):
                assert issue.config_entry_id == entry.entry_id
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, uid)
            assert entity_id
            original = registry.async_update_entity(entity_id, name="Wind at the pier")
            await set_wind(False)
            assert issues.async_get_issue(DOMAIN, issue_id) is None
            assert registry.async_get(entity_id).id == original.id
            await set_wind(True)
            assert issues.async_get_issue(DOMAIN, issue_id) is not None
            assert registry.async_get_entity_id("sensor", DOMAIN, uid) == entity_id
            assert registry.async_get(entity_id).name == "Wind at the pier"

            validate.side_effect = SmhiApiConnectionError()
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert issues.async_get_issue(DOMAIN, issue_id) is not None
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_WIND_STATION: 71420}
            )
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert issues.async_get_issue(DOMAIN, issue_id) is None
        finally:
            assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.usefixtures("no_smhi_network")
async def test_removal_clears_only_own_legacy_issues(
    hass: HomeAssistant,
    smhi_config_entry: MockConfigEntry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unlinked issues also need cleanup on older Core and after an upgrade."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    issues = ir.async_get(hass)
    for location in (entry.entry_id, "other"):
        for kind in ("wind", "temperature"):
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"{location}_{kind}_station",
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="station_unavailable",
            )
    await hass.config_entries.async_remove(entry.entry_id)
    for kind in ("wind", "temperature"):
        assert (
            issues.async_get_issue(DOMAIN, f"{entry.entry_id}_{kind}_station") is None
        )
        assert issues.async_get_issue(DOMAIN, f"other_{kind}_station") is not None
