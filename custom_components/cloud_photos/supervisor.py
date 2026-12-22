"""Find the Cloud Photos add-on via Supervisor.

HA 2026.x removed `async_get_addons_info` / `async_get_addon_info` from
`homeassistant.components.hassio`; the supported path is the aiohasupervisor
client returned by `get_supervisor_client(hass)`.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.hassio import get_supervisor_client
from homeassistant.core import HomeAssistant

from .const import ADDON_SLUG

_LOGGER = logging.getLogger(__name__)


def _matches(slug: str) -> bool:
    # Local add-ons get a "local_" prefix; repo-installed ones a hash prefix.
    return slug == ADDON_SLUG or slug.endswith(f"_{ADDON_SLUG}")


def _state(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


async def async_find_addon(hass: HomeAssistant) -> dict | None:
    """Return {"slug", "state", "version", "hostname"} for the add-on, or None.

    If several copies are installed (e.g. local + repo during a migration),
    prefer the one that is running.
    """
    client = get_supervisor_client(hass)
    try:
        addons = await client.addons.list()
    except Exception as err:  # noqa: BLE001
        _LOGGER.error("Could not query Supervisor for add-ons: %s", err)
        return None

    candidates = [a for a in addons if _matches(a.slug)]
    if not candidates:
        return None
    candidates.sort(key=lambda a: _state(a.state) != "started")
    addon = candidates[0]

    result = {
        "slug": addon.slug,
        "state": _state(addon.state),
        "version": getattr(addon, "version", None),
        "hostname": None,
    }
    try:
        detail = await client.addons.addon_info(addon.slug)
        result["hostname"] = getattr(detail, "hostname", None)
        result["version"] = getattr(detail, "version", None) or result["version"]
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Found add-on %s but couldn't fetch details: %s", addon.slug, err)
    return result
