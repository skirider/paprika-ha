"""The recipe library: every recipe in the account, for the read-only library services.

Paprika serves recipes one request per recipe, so the library keeps every recipe it
has fetched (PaprikaApi's recipe cache) in a Store, and after a restart refetches only
recipes whose hash changed. It syncs in the background: once at setup, then whenever
a coordinator poll shows the `recipes` or `categories` counter moved.

Photos are downloaded once per photo hash into `<config>/paprika_photos/`, resized,
and served only through the authenticated PaprikaPhotoView.
"""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import io
import logging
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.http import KEY_HASS
from homeassistant.helpers.storage import Store
import homeassistant.util.dt as dt_util

from .const import DOMAIN
from .recipe_text import parse_directions, parse_ingredients, plain_text

if TYPE_CHECKING:
    from .api import Category, PaprikaApi, Recipe, RecipeID
    from .data import PaprikaConfigEntry

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
SAVE_DELAY = 30  # seconds; progress is saved during a long first sync

PHOTO_DIR = "paprika_photos"
PHOTO_PATH = "/api/paprika/photo/{uid}"
PHOTO_MAX_SIDE = 1024
PHOTO_MAX_BYTES = 20 * 1024 * 1024
PHOTO_SIGN_EXPIRY = timedelta(hours=24)
PHOTO_DOWNLOAD_CONCURRENCY = 4
PHOTO_TIMEOUT = 60  # seconds

# Recipe uids are Paprika's upper-case UUIDs; photo hashes are hex.
VALID_UID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_VALID_PHOTO_HASH = re.compile(r"^[A-Za-z0-9]{1,128}$")


def _photo_file(recipe: Recipe) -> str | None:
    """The local file name for a recipe's photo, or None if it has none."""
    photo_hash = recipe.get("photo_hash")
    if photo_hash and _VALID_PHOTO_HASH.match(photo_hash):
        return f"{photo_hash}.jpg"
    return None


def _resize_jpeg(data: bytes) -> bytes:
    """Shrink a photo to at most PHOTO_MAX_SIDE px and re-encode it as JPEG."""
    from PIL import Image, ImageOps  # noqa: PLC0415  # Pillow ships with Home Assistant

    with Image.open(io.BytesIO(data)) as image:
        rotated = ImageOps.exif_transpose(image)
        rgb = rotated.convert("RGB")
        rgb.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
        out = io.BytesIO()
        rgb.save(out, "JPEG", quality=85, optimize=True)
        return out.getvalue()


class PhotoTooLargeError(Exception):
    """A photo is over PHOTO_MAX_BYTES."""


async def read_limited(content: aiohttp.StreamReader, max_bytes: int) -> bytes:
    """Read a response body to the end, refusing one over `max_bytes`.

    StreamReader.read(n) returns as soon as any data arrives, so a single read of
    a large photo can return only its first chunk.
    """
    data = bytearray()
    while chunk := await content.read(64 * 1024):
        data += chunk
        if len(data) > max_bytes:
            raise PhotoTooLargeError
    return bytes(data)


class RecipeLibrary:
    """Every recipe and category in the account, kept in sync in the background."""

    def __init__(self, hass: HomeAssistant, entry: PaprikaConfigEntry, client: PaprikaApi):
        self.hass = hass
        self.entry = entry
        self.client = client
        self.categories: list[Category] = []
        self.syncing = False
        self.photo_dir = Path(hass.config.path(PHOTO_DIR))
        self._photos: set[str] = set()
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.library"
        )
        # The (recipes, categories) status counters the library last synced fully at.
        self._synced_at: tuple[int | None, int | None] | None = None
        self._task: asyncio.Task | None = None
        self._resync = False

    # Loading and syncing

    async def async_load(self) -> None:
        """Load the saved library, so a restart refetches only changed recipes."""
        if data := await self._store.async_load():
            self.client.seed_recipe_cache(data.get("recipes") or {}, data.get("missing"))
            self.categories = data.get("categories") or []
        self._photos = await self.hass.async_add_executor_job(self._list_photos)

    @callback
    def async_request_sync(self) -> None:
        """Start a background sync if the recipes or categories changed."""
        status = self.client.status or {}
        if (status.get("recipes"), status.get("categories")) == self._synced_at:
            return
        if self._task and not self._task.done():
            self._resync = True
            return
        self._task = self.entry.async_create_background_task(
            self.hass, self._async_sync(), f"{DOMAIN} recipe library sync"
        )

    async def _async_sync(self) -> None:
        self.syncing = True
        try:
            while True:
                self._resync = False
                await self._async_sync_once()
                if not self._resync:
                    break
        finally:
            self.syncing = False

    async def _async_sync_once(self) -> None:
        status = self.client.status or {}
        counters = (status.get("recipes"), status.get("categories"))
        try:
            self.categories = await self.client.get_categories()
            recipes, failed = await self.client.get_all_recipes(on_fetched=self._schedule_save)
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning("Could not sync the recipe library, will retry: %s", err)
            return
        photos_failed = await self._async_update_photos(recipes)
        await self._store.async_save(self._data_to_save())
        if failed:
            _LOGGER.warning("%s recipes could not be fetched, will retry on the next poll", failed)
        if failed or photos_failed:
            # Leave the library unsynced, so the next poll retries just what's missing.
            return
        self._synced_at = counters
        _LOGGER.debug("Recipe library synced: %s recipes", len(recipes))

    @callback
    def _schedule_save(self) -> None:
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

    @callback
    def _data_to_save(self) -> dict[str, Any]:
        return {
            "recipes": dict(self.client.recipe_cache),
            "missing": dict(self.client.missing_recipes),
            "categories": self.categories,
        }

    async def async_remove(self) -> None:
        await self._store.async_remove()

    # Photos

    def _list_photos(self) -> set[str]:
        if not self.photo_dir.is_dir():
            return set()
        return {p.name for p in self.photo_dir.glob("*.jpg")}

    async def _async_update_photos(self, recipes: dict[RecipeID, Recipe]) -> int:
        """Download photos new since the last sync, and drop ones no recipe uses.

        Returns how many photos couldn't be downloaded.
        """
        wanted: dict[str, Recipe] = {}
        for recipe in recipes.values():
            if not recipe.get("in_trash") and (name := _photo_file(recipe)):
                wanted[name] = recipe
        await self.hass.async_add_executor_job(self.photo_dir.mkdir, 0o700, True, True)
        on_disk = await self.hass.async_add_executor_job(self._list_photos)
        limit = asyncio.Semaphore(PHOTO_DOWNLOAD_CONCURRENCY)
        failures: dict[str, str] = {}

        async def download(name: str, recipe: Recipe) -> None:
            async with limit:
                if (error := await self._async_download_photo(name, recipe)) is None:
                    on_disk.add(name)
                else:
                    failures[recipe["uid"]] = error

        await asyncio.gather(
            *(
                download(name, recipe)
                for name, recipe in wanted.items()
                if name not in on_disk and recipe.get("photo_url")
            )
        )
        if failures:
            # One line per sync, not per photo: a library can have hundreds.
            _LOGGER.warning(
                "Could not download %s recipe photos, will retry on the next poll: %s",
                len(failures),
                ", ".join(f"{uid} ({error})" for uid, error in list(failures.items())[:5]),
            )
        unused = on_disk - set(wanted)
        await self.hass.async_add_executor_job(self._remove_photos, unused)
        self._photos = on_disk - unused
        return len(failures)

    async def _async_download_photo(self, name: str, recipe: Recipe) -> str | None:
        """Download, resize and save one photo. Returns None, or why it failed.

        photo_url is a signed S3 link that expires, so a saved one (or one fetched
        early in a long first sync) can be refused with 400 or 403. Then the recipe
        is fetched again for a fresh link, once. Seen on a live account on 2026-12-10:
        many links from a first sync of ~160 recipes were refused with 403 by the
        time the photos were downloaded.
        """
        try:
            try:
                data = await self._async_fetch_photo(recipe["photo_url"])
            except aiohttp.ClientResponseError as err:
                if err.status not in (400, 403):
                    raise
                # Many links can expire at once, so this backs off like a sync
                # (Paprika answers 429 to a burst: seen live 2026-12-14).
                fresh = await self.client.get_recipe_with_retry(recipe["uid"])
                if fresh.get("hash") == recipe.get("hash"):
                    self.client.recipe_cache[recipe["uid"]] = fresh
                if not fresh.get("photo_url") or _photo_file(fresh) != name:
                    return "no photo link"
                data = await self._async_fetch_photo(fresh["photo_url"])
            jpeg = await self.hass.async_add_executor_job(_resize_jpeg, data)
            await self.hass.async_add_executor_job(self._write_photo, name, jpeg)
        except aiohttp.ClientResponseError as err:
            return f"HTTP {err.status}"
        except Exception as err:  # one bad photo must not stop the sync
            # Never str(err): aiohttp errors include the signed URL.
            return type(err).__name__
        return None

    async def _async_fetch_photo(self, url: str) -> bytes:
        # The Paprika token is never sent with a photo link (HA's shared session,
        # not PaprikaApi's), and the link itself is never logged.
        session = async_get_clientsession(self.hass)
        async with asyncio.timeout(PHOTO_TIMEOUT):
            response = await session.get(url)
            response.raise_for_status()
            return await read_limited(response.content, PHOTO_MAX_BYTES)

    def _write_photo(self, name: str, jpeg: bytes) -> None:
        tmp = self.photo_dir / f"{name}.tmp"
        tmp.write_bytes(jpeg)
        tmp.replace(self.photo_dir / name)

    def _remove_photos(self, names: set[str]) -> None:
        for name in names:
            (self.photo_dir / name).unlink(missing_ok=True)

    def photo_path(self, uid: str) -> Path | None:
        """The local photo for a recipe in the library, if it has one."""
        recipe = self.client.recipe_cache.get(uid)
        if not recipe or recipe.get("in_trash"):
            return None
        name = _photo_file(recipe)
        if name is None or name not in self._photos:
            return None
        return self.photo_dir / name

    def _signed_photo(self, uid: str) -> str | None:
        if self.photo_path(uid) is None:
            return None
        return async_sign_path(self.hass, PHOTO_PATH.format(uid=uid), PHOTO_SIGN_EXPIRY)

    # Queries

    def _visible(self) -> list[Recipe]:
        return [r for r in self.client.recipe_cache.values() if not r.get("in_trash")]

    def _category_names(self, recipe: Recipe) -> list[str]:
        names = {c["uid"]: c["name"] for c in self.categories}
        return [names[uid] for uid in recipe.get("categories") or [] if uid in names]

    def _next_planned(self) -> dict[str, date]:
        coordinator = self.entry.runtime_data.coordinator
        if not coordinator.data:
            return {}
        today = dt_util.now().date()
        planned: dict[str, date] = {}
        for meal in coordinator.data.meals:
            uid = meal.get("recipe_uid")
            if (
                uid
                and meal["date"] >= today
                and (uid not in planned or meal["date"] < planned[uid])
            ):
                planned[uid] = meal["date"]
        return planned

    def list_recipes(
        self,
        query: str | None = None,
        category: str | None = None,
        min_rating: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        recipes = self._visible()
        if query:
            needle = query.casefold()
            recipes = [
                r
                for r in recipes
                if needle in (r.get("name") or "").casefold()
                or needle in (r.get("ingredients") or "").casefold()
            ]
        if category:
            wanted = category.casefold()
            uids = {
                c["uid"]
                for c in self.categories
                if c["uid"] == category or (c.get("name") or "").casefold() == wanted
            }
            recipes = [r for r in recipes if uids & set(r.get("categories") or [])]
        if min_rating:
            recipes = [r for r in recipes if (r.get("rating") or 0) >= min_rating]
        recipes.sort(key=lambda r: ((r.get("name") or "").casefold(), r["uid"]))
        planned = self._next_planned()
        page = recipes[offset : offset + limit]
        result: dict[str, Any] = {
            "total": len(recipes),
            "recipes": [
                {
                    "uid": r["uid"],
                    "name": plain_text(r.get("name")),
                    "categories": self._category_names(r),
                    "rating": r.get("rating") or 0,
                    "prep_time": plain_text(r.get("prep_time")),
                    "cook_time": plain_text(r.get("cook_time")),
                    "total_time": plain_text(r.get("total_time")),
                    "servings": plain_text(r.get("servings")),
                    "photo": self._signed_photo(r["uid"]),
                    "planned_on": planned[r["uid"]].isoformat() if r["uid"] in planned else None,
                }
                for r in page
            ],
        }
        if self.syncing:
            result["syncing"] = True
        return result

    def get_recipe(self, uid: str) -> dict[str, Any] | None:
        recipe = self.client.recipe_cache.get(uid)
        if not recipe or recipe.get("in_trash"):
            return None
        return {
            "uid": recipe["uid"],
            "name": plain_text(recipe.get("name")),
            "description": plain_text(recipe.get("description")),
            "categories": self._category_names(recipe),
            "rating": recipe.get("rating") or 0,
            "servings": plain_text(recipe.get("servings")),
            "prep_time": plain_text(recipe.get("prep_time")),
            "cook_time": plain_text(recipe.get("cook_time")),
            "total_time": plain_text(recipe.get("total_time")),
            "source": plain_text(recipe.get("source")),
            "source_url": plain_text(recipe.get("source_url")),
            "photo": self._signed_photo(uid),
            "notes": plain_text(recipe.get("notes")),
            "ingredients": parse_ingredients(recipe.get("ingredients")),
            "directions": parse_directions(recipe.get("directions")),
        }

    def list_categories(self) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for recipe in self._visible():
            for uid in set(recipe.get("categories") or []):
                counts[uid] = counts.get(uid, 0) + 1
        ordered = sorted(
            self.categories, key=lambda c: (c.get("order_flag") or 0, c.get("name") or "")
        )
        return [
            {
                "uid": c["uid"],
                "name": plain_text(c.get("name")),
                "parent_uid": c.get("parent_uid"),
                "count": counts.get(c["uid"], 0),
            }
            for c in ordered
        ]


class PaprikaPhotoView(HomeAssistantView):
    """Serve a recipe's photo. Needs a logged-in user or a signed path (authSig)."""

    url = PHOTO_PATH
    name = "api:paprika:photo"
    requires_auth = True

    async def get(self, request: web.Request, uid: str) -> web.StreamResponse:
        hass = request.app[KEY_HASS]
        if VALID_UID.match(uid):
            for entry in hass.config_entries.async_loaded_entries(DOMAIN):
                library = getattr(entry.runtime_data, "library", None)
                if library and (path := library.photo_path(uid)):
                    return web.FileResponse(
                        path,
                        headers={
                            "Content-Type": "image/jpeg",
                            "Cache-Control": "private, max-age=86400",
                        },
                    )
        raise web.HTTPNotFound
