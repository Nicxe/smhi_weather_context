"""Use the test helpers matching the installed Home Assistant Core."""

from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
import pytest

if (MAJOR_VERSION, MINOR_VERSION) < (2026, 11):
    from pytest_homeassistant_custom_component.common import MockConfigEntry
else:
    from pytest_homeassistant.common import MockConfigEntry

if (MAJOR_VERSION, MINOR_VERSION) >= (2026, 12):
    import meteorjson
    import orjson

    if orjson is not meteorjson:
        raise pytest.UsageError(
            "Unsafe JSON backend. Rebuild the test environment from requirements-test.txt."
        )

__all__ = ["MockConfigEntry"]
