"""Actionable repair issues for SMHI Weather Context."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .models import EntryOptions


def _issue_id(entry_id: str, kind: str) -> str:
    return f"{entry_id}_{kind}_station"


def async_create_station_issue(
    hass: HomeAssistant, entry_id: str, kind: str, station_id: int
) -> None:
    """Create a repair instead of silently replacing a station."""
    # Core 2026.9 has no config_entry_id argument. Keep the stable issue ID
    # on every version so the integration can also clean up unlinked issues.
    link: dict[str, Any] = (
        {"config_entry_id": entry_id}
        if hasattr(ir.IssueEntry, "config_entry_id")
        else {}
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(entry_id, kind),
        data={"station_id": station_id},
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=f"{kind}_station_unavailable",
        translation_placeholders={"station_id": str(station_id)},
        **link,
    )


def async_clear_station_issue(hass: HomeAssistant, entry_id: str, kind: str) -> None:
    """Remove a station issue after explicit configuration is valid again."""
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry_id, kind))


def async_prune_station_issues(
    hass: HomeAssistant, entry_id: str, options: EntryOptions | None = None
) -> None:
    """Retire only issues for removed, disabled or replaced stations."""
    registry = ir.async_get(hass)
    for kind, selected in (
        (
            "temperature",
            options.temperature_station_id
            if options and options.enable_temperature
            else None,
        ),
        ("wind", options.wind_station_id if options and options.enable_wind else None),
    ):
        issue = registry.async_get_issue(DOMAIN, _issue_id(entry_id, kind))
        if issue is None:
            continue
        # A temporary metadata failure must not clear a still-relevant issue.
        if selected is None or (
            issue.data and issue.data.get("station_id") != selected
        ):
            async_clear_station_issue(hass, entry_id, kind)
