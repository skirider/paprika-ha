"""Read-only recipe library services. Each returns data and changes nothing."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
import homeassistant.helpers.config_validation as cv
import voluptuous as vol

from .const import DOMAIN
from .library import VALID_UID

if TYPE_CHECKING:
    from .library import RecipeLibrary

SERVICE_LIST_RECIPES = "list_recipes"
SERVICE_GET_RECIPE = "get_recipe"
SERVICE_LIST_CATEGORIES = "list_categories"

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
MAX_LIMIT = 200
MAX_QUERY = 100

_ENTRY = {vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}

LIST_RECIPES_SCHEMA = vol.Schema(
    {
        **_ENTRY,
        # Longer queries are cut, not refused, so a dashboard search box can't fail.
        vol.Optional("query"): vol.All(cv.string, lambda s: s.strip()[:MAX_QUERY]),
        vol.Optional("category"): vol.All(cv.string, vol.Length(max=MAX_QUERY)),
        vol.Optional("min_rating"): vol.All(vol.Coerce(int), vol.Range(min=0, max=5)),
        vol.Optional("limit", default=50): vol.All(
            vol.Coerce(int), vol.Clamp(min=1, max=MAX_LIMIT)
        ),
        vol.Optional("offset", default=0): vol.All(vol.Coerce(int), vol.Range(min=0)),
    }
)
GET_RECIPE_SCHEMA = vol.Schema({**_ENTRY, vol.Required("uid"): vol.Match(VALID_UID)})
LIST_CATEGORIES_SCHEMA = vol.Schema(_ENTRY)


def _library(hass: HomeAssistant, call: ServiceCall) -> RecipeLibrary:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
        entries = [e for e in entries if e.entry_id == entry_id]
    if not entries:
        raise ServiceValidationError("No Paprika account is loaded")
    if len(entries) > 1:
        raise ServiceValidationError("More than one Paprika account is loaded: set config_entry_id")
    library = entries[0].runtime_data.library
    if library is None:
        raise ServiceValidationError("The Paprika recipe library isn't ready yet")
    return library


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the recipe library services. Any Home Assistant user may call them."""

    async def list_recipes(call: ServiceCall) -> ServiceResponse:
        data = call.data
        return _library(hass, call).list_recipes(
            query=data.get("query") or None,
            category=data.get("category") or None,
            min_rating=data.get("min_rating"),
            limit=data["limit"],
            offset=data["offset"],
        )

    async def get_recipe(call: ServiceCall) -> ServiceResponse:
        library = _library(hass, call)
        recipe = library.get_recipe(call.data["uid"])
        if recipe is None:
            if library.syncing:
                raise ServiceValidationError(
                    "Recipe not found; the recipe library is still syncing"
                )
            raise ServiceValidationError("Recipe not found")
        return recipe

    async def list_categories(call: ServiceCall) -> ServiceResponse:
        # Service responses must be objects, so the list is wrapped.
        return {"categories": _library(hass, call).list_categories()}

    for name, handler, schema in (
        (SERVICE_LIST_RECIPES, list_recipes, LIST_RECIPES_SCHEMA),
        (SERVICE_GET_RECIPE, get_recipe, GET_RECIPE_SCHEMA),
        (SERVICE_LIST_CATEGORIES, list_categories, LIST_CATEGORIES_SCHEMA),
    ):
        hass.services.async_register(
            DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.ONLY
        )
