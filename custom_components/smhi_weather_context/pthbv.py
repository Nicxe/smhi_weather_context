"""PTHBV gridded climate data client."""

from __future__ import annotations

import asyncio
from datetime import date
import math
from typing import Any

from .api import SmhiApiClient, SmhiApiResponseError, build_url
from .const import PTHBV_BASE_URL
from .models import Location


def _variables(precipitation: bool, precipitation_only: bool) -> list[str]:
    """Request and validate the same variables, including legacy combined data."""
    if precipitation_only:
        return ["p"]
    return ["t", "p"] if precipitation else ["t"]


class PthbvClient:
    """Client for SMHI's official PTHBV point-download service."""

    def __init__(self, client: SmhiApiClient) -> None:
        self._client = client

    async def async_daily(
        self,
        location: Location,
        start_year: int,
        end_year: int,
        *,
        precipitation: bool = False,
        precipitation_only: bool = False,
    ) -> dict[str, Any]:
        """Fetch daily temperature, precipitation, or both for one point."""
        base = (
            f"{PTHBV_BASE_URL}/from/{start_year}/to/{end_year}/period/daily/data.json"
        )
        url = build_url(
            base,
            {
                "epsg": 4326,
                "ll": f"{location.longitude:.4f},{location.latitude:.4f}",
                "var": _variables(precipitation, precipitation_only),
            },
        )
        data = await self._client.async_get_json(url)
        return await asyncio.to_thread(
            validate_daily_data,
            data,
            start_year,
            end_year,
            precipitation=precipitation,
            precipitation_only=precipitation_only,
        )


def validate_daily_data(
    data: dict[str, Any],
    start_year: int,
    end_year: int,
    *,
    precipitation: bool = False,
    precipitation_only: bool = False,
) -> dict[str, Any]:
    """Validate a complete daily response or decoded cache without modifying it."""
    if not isinstance(data, dict):
        raise SmhiApiResponseError("PTHBV response structure is invalid")
    dates = data.get("dates")
    points = data.get("point_values")
    if not isinstance(dates, list) or not isinstance(points, list) or len(points) != 1:
        raise SmhiApiResponseError("PTHBV response structure is invalid")
    point = points[0]
    if not isinstance(point, dict):
        raise SmhiApiResponseError("PTHBV point data is invalid")
    coordinate_system = data.get("coord_sys_info")
    if not isinstance(coordinate_system, dict) or coordinate_system.get("EPSG") != 4326:
        raise SmhiApiResponseError("PTHBV coordinate system is invalid")
    # Compare each date to its expected day. This checks both endpoints, gaps,
    # duplicates and ordering without copying or sorting decades of dates.
    first = date(start_year, 1, 1).toordinal()
    last = date(end_year, 12, 31).toordinal()
    if not dates or len(dates) != last - first + 1:
        raise SmhiApiResponseError("PTHBV period is incomplete or unordered")
    for expected, raw_date in enumerate(dates, first):
        try:
            actual = date.fromisoformat(raw_date).toordinal()
        except TypeError, ValueError:
            raise SmhiApiResponseError("PTHBV dates are invalid") from None
        if actual != expected:
            raise SmhiApiResponseError("PTHBV period is incomplete or unordered")
    for variable in _variables(precipitation, precipitation_only):
        values = point.get(variable)
        if not isinstance(values, list) or len(values) != len(dates):
            raise SmhiApiResponseError("PTHBV values do not match dates")
        for value in values:
            if value is None:
                continue
            if isinstance(value, bool):
                raise SmhiApiResponseError("PTHBV contains invalid values")
            try:
                finite = math.isfinite(float(value))
            except TypeError, ValueError, OverflowError:
                raise SmhiApiResponseError("PTHBV contains invalid values") from None
            if not finite:
                raise SmhiApiResponseError("PTHBV contains invalid values")
    return data


def values_for_calendar_date(
    data: dict[str, Any], month: int, day: int, variable: str
) -> dict[int, float]:
    """Extract one calendar date per available PTHBV year."""
    dates = data.get("dates", [])
    points = data.get("point_values", [])
    if not points or not isinstance(points[0], dict):
        return {}
    values = points[0].get(variable, [])
    result: dict[int, float] = {}
    for raw_date, raw_value in zip(dates, values, strict=False):
        try:
            parsed = date.fromisoformat(str(raw_date))
            value = float(raw_value)
        except TypeError, ValueError:
            continue
        if math.isfinite(value) and parsed.month == month and parsed.day == day:
            result[parsed.year] = value
    return result
