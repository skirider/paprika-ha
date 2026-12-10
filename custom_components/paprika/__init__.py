"""The Paprika integration."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .api import PaprikaApi
from .const import DOMAIN
from .coordinator import PaprikaCoordinator
from .data import PaprikaConfigEntry, PaprikaRuntimeData
from .library import PaprikaPhotoView, RecipeLibrary
from .services import async_setup_services

_PLATFORMS: list[Platform] = [Platform.CALENDAR, Platform.TODO]


LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the recipe library services and photo view, once for all accounts."""
    async_setup_services(hass)
    hass.http.register_view(PaprikaPhotoView())
    return True


async def async_setup_entry(hass: HomeAssistant, entry: PaprikaConfigEntry) -> bool:
    """Set up Paprika from a config entry."""

    coordinator = PaprikaCoordinator(
        hass=hass,
        logger=LOGGER,
        name=DOMAIN,
        update_interval=timedelta(minutes=15),
    )

    token = entry.data["token"]
    client = PaprikaApi(token)
    entry.runtime_data = PaprikaRuntimeData(client=client, coordinator=coordinator)

    # https://developers.home-assistant.io/docs/integration_fetching_data#coordinated-single-api-poll-for-data-for-all-entities
    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)

    # The recipe library syncs in the background, so it never holds up setup.
    library = RecipeLibrary(hass, entry, client)
    await library.async_load()
    entry.runtime_data.library = library
    entry.async_on_unload(coordinator.async_add_listener(library.async_request_sync))
    library.async_request_sync()

    return True


async def async_unload_entry(hass: HomeAssistant, entry: PaprikaConfigEntry) -> bool:
    """Unload a config entry."""
    await entry.runtime_data.client.async_close()
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: PaprikaConfigEntry) -> None:
    """Delete the saved recipe library when the account is removed."""
    await RecipeLibrary(hass, entry, None).async_remove()  # type: ignore[arg-type]
