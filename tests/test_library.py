"""Tests for the recipe library services and photo view, run through Home Assistant."""

import asyncio
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from aiohttp import StreamReader

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.paprika import api
from custom_components.paprika.const import DOMAIN
from custom_components.paprika.library import PhotoTooLargeError, read_limited

from .fake_paprika import EMAIL, TOKEN, FakePaprika

CAPTURE_DATE = "2026-11-15 12:00:00"
POLL = timedelta(minutes=15, seconds=1)

DAL = "96F85648-C1F5-0AE4-75CC-AE712419A1B6"  # no photo, rating 0
BANANA_BREAD = "ECA15BBD-8820-0529-6D99-66FF89DBFD03"  # has a photo
FLAPJACKS = "C4B2A1AD-2CCD-4D88-9654-8E639523686C"  # has a photo, rating 4
CATEGORY_1 = "2204F3F5-DA0C-B84D-AC70-B0082D254050"


@pytest.fixture(autouse=True)
def _frozen_at_capture_date(freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    freezer.move_to(CAPTURE_DATE)
    return freezer


async def _set_up(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title=EMAIL, data={"token": TOKEN}, entry_id="abc")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def _call(hass: HomeAssistant, service: str, **data: Any) -> dict:
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True
    )


def _recipe_fetches(paprika: FakePaprika) -> list[str]:
    return [p for p in paprika.paths() if p.startswith("sync/recipe/")]


def _names(response: dict) -> list[str]:
    return [r["name"] for r in response["recipes"]]


async def test_list_recipes_returns_library_sorted_by_name(
    hass: HomeAssistant, paprika: FakePaprika
) -> None:
    await _set_up(hass)

    response = await _call(hass, "list_recipes")

    assert response["total"] == 3
    assert _names(response) == ["Banana Bread", "Flapjacks", "Spinach Dal"]
    assert "syncing" not in response
    dal = response["recipes"][2]
    assert dal["uid"] == DAL
    assert dal["categories"] == ["Category 1"]
    assert dal["photo"] is None
    assert set(dal) == {
        "uid",
        "name",
        "categories",
        "rating",
        "prep_time",
        "cook_time",
        "total_time",
        "servings",
        "photo",
        "planned_on",
    }


async def test_list_recipes_shows_next_planned_date(
    hass: HomeAssistant, paprika: FakePaprika
) -> None:
    today = "2026-11-15"
    planned = {
        m["recipe_uid"]: m["date"][:10]
        for m in sorted(paprika.data["meals"], key=lambda m: m["date"], reverse=True)
        if m["recipe_uid"] and m["date"][:10] >= today
    }
    await _set_up(hass)

    response = await _call(hass, "list_recipes")

    assert {r["uid"]: r["planned_on"] for r in response["recipes"]} == {
        uid: planned.get(uid) for uid in (DAL, BANANA_BREAD, FLAPJACKS)
    }


@pytest.mark.parametrize(
    ("data", "names"),
    [
        ({"query": "flap"}, ["Flapjacks"]),
        ({"query": "CHEDDAR"}, ["Spinach Dal"]),  # an ingredient
        ({"query": "x" * 150}, []),
        ({"category": "category 1"}, ["Spinach Dal"]),
        ({"category": CATEGORY_1}, ["Spinach Dal"]),
        ({"category": "No such category"}, []),
        ({"min_rating": 4}, ["Flapjacks"]),
        ({"limit": 1, "offset": 1}, ["Flapjacks"]),
    ],
)
async def test_list_recipes_filters(
    hass: HomeAssistant, paprika: FakePaprika, data: dict, names: list[str]
) -> None:
    await _set_up(hass)

    response = await _call(hass, "list_recipes", **data)

    assert _names(response) == names


async def test_list_recipes_total_counts_all_matches_not_the_page(hass: HomeAssistant) -> None:
    await _set_up(hass)

    response = await _call(hass, "list_recipes", limit=1)

    assert (response["total"], len(response["recipes"])) == (3, 1)


async def test_list_recipes_caps_limit(hass: HomeAssistant, paprika: FakePaprika) -> None:
    for i in range(205):
        paprika.add_recipe(name=f"Recipe {i:03}")
    await _set_up(hass)

    response = await _call(hass, "list_recipes", limit=1000)

    assert response["total"] == 208
    assert len(response["recipes"]) == 200


async def test_trashed_recipes_are_left_out(hass: HomeAssistant, paprika: FakePaprika) -> None:
    trashed = paprika.add_recipe(name="Binned", in_trash=True, categories=[CATEGORY_1])
    await _set_up(hass)

    assert "Binned" not in _names(await _call(hass, "list_recipes"))
    with pytest.raises(ServiceValidationError):
        await _call(hass, "get_recipe", uid=trashed)
    categories = (await _call(hass, "list_categories"))["categories"]
    assert next(c for c in categories if c["uid"] == CATEGORY_1)["count"] == 1


async def test_get_recipe_returns_structured_plain_text(
    hass: HomeAssistant, paprika: FakePaprika
) -> None:
    uid = paprika.add_recipe(
        name="Stew",
        description="<p>Rich &amp; <b>hearty</b></p>",
        ingredients="**STEW**\n1 onion",
        directions="Simmer for 1½ hrs.",
        source_url="https://example.com/stew",
        rating=5,
        categories=[CATEGORY_1],
    )
    await _set_up(hass)

    recipe = await _call(hass, "get_recipe", uid=uid)

    assert recipe["description"] == "Rich & hearty"
    assert recipe["categories"] == ["Category 1"]
    assert recipe["rating"] == 5
    assert recipe["source_url"] == "https://example.com/stew"
    assert recipe["ingredients"] == [
        {"kind": "header", "text": "STEW"},
        {"kind": "item", "text": "1 onion"},
    ]
    assert recipe["directions"] == [
        {
            "kind": "step",
            "text": "Simmer for 1½ hrs.",
            "timers": [{"minutes": 90, "label": "1½ hrs", "start": 11, "end": 17}],
        }
    ]
    assert "photo_url" not in recipe


async def test_get_unknown_recipe_raises(hass: HomeAssistant) -> None:
    await _set_up(hass)

    with pytest.raises(ServiceValidationError):
        await _call(hass, "get_recipe", uid="DOES-NOT-EXIST")


async def test_get_recipe_rejects_uid_that_is_not_an_id(hass: HomeAssistant) -> None:
    await _set_up(hass)

    with pytest.raises(Exception, match="uid"):
        await _call(hass, "get_recipe", uid="../status")


async def test_list_categories_counts_recipes(hass: HomeAssistant) -> None:
    await _set_up(hass)

    response = await _call(hass, "list_categories")

    assert response == {
        "categories": [
            {"uid": CATEGORY_1, "name": "Category 1", "parent_uid": None, "count": 1},
            {
                "uid": "EE0826DE-CE75-28F5-75AF-2E5FB5CA053B",
                "name": "Category 2",
                "parent_uid": None,
                "count": 1,
            },
            {
                "uid": "F4641D7C-DA72-0ECF-A2D2-227965724DDC",
                "name": "Category 3",
                "parent_uid": "EE0826DE-CE75-28F5-75AF-2E5FB5CA053B",
                "count": 1,
            },
        ]
    }


async def test_setup_does_not_wait_for_the_library(
    hass: HomeAssistant, paprika: FakePaprika
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title=EMAIL, data={"token": TOKEN})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    response = await _call(hass, "list_recipes")

    assert response["syncing"] is True
    await hass.async_block_till_done(wait_background_tasks=True)
    response = await _call(hass, "list_recipes")
    assert response["total"] == 3
    assert "syncing" not in response


async def test_quiet_poll_does_not_resync_library(
    hass: HomeAssistant, paprika: FakePaprika, freezer: FrozenDateTimeFactory
) -> None:
    await _set_up(hass)
    paprika.requests.clear()

    freezer.tick(POLL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert paprika.paths() == ["sync/status"]


async def test_recipe_change_refetches_only_that_recipe(
    hass: HomeAssistant, paprika: FakePaprika, freezer: FrozenDateTimeFactory
) -> None:
    await _set_up(hass)
    paprika.edit_recipe(DAL, name="Lentil Dal")
    paprika.requests.clear()

    freezer.tick(POLL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _recipe_fetches(paprika) == [f"sync/recipe/{DAL}"]
    assert "Lentil Dal" in _names(await _call(hass, "list_recipes"))


async def test_library_survives_restart_and_refetches_only_changed_recipes(
    hass: HomeAssistant, paprika: FakePaprika, hass_storage: dict[str, Any]
) -> None:
    entry = await _set_up(hass)
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}.library"]["data"]
    assert set(saved["recipes"]) == {DAL, BANANA_BREAD, FLAPJACKS}

    paprika.edit_recipe(FLAPJACKS, name="Oat Flapjacks")
    paprika.requests.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _recipe_fetches(paprika) == [f"sync/recipe/{FLAPJACKS}"]
    assert "Oat Flapjacks" in _names(await _call(hass, "list_recipes"))


async def test_removing_account_deletes_saved_library(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    entry = await _set_up(hass)
    key = f"{DOMAIN}.{entry.entry_id}.library"
    assert key in hass_storage

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert key not in hass_storage


async def test_failed_recipe_is_retried_with_backoff(
    hass: HomeAssistant, paprika: FakePaprika, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "RECIPE_FETCH_BACKOFF", 0)
    paprika.fail(f"sync/recipe/{DAL}", TimeoutError())
    await _set_up(hass)

    assert _recipe_fetches(paprika).count(f"sync/recipe/{DAL}") == api.RECIPE_FETCH_ATTEMPTS
    assert "Spinach Dal" not in _names(await _call(hass, "list_recipes"))


async def test_failed_recipe_is_retried_on_next_poll(
    hass: HomeAssistant,
    paprika: FakePaprika,
    freezer: FrozenDateTimeFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api, "RECIPE_FETCH_BACKOFF", 0)
    paprika.fail(f"sync/recipe/{DAL}", 500)
    await _set_up(hass)
    paprika.recover(f"sync/recipe/{DAL}")
    paprika.requests.clear()

    freezer.tick(POLL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _recipe_fetches(paprika) == [f"sync/recipe/{DAL}"]
    assert "Spinach Dal" in _names(await _call(hass, "list_recipes"))


# Photos


async def test_photos_are_downloaded_once_resized_without_paprika_token(
    hass: HomeAssistant, paprika: FakePaprika, photo_dir: Path
) -> None:
    entry = await _set_up(hass)

    files = sorted(await hass.async_add_executor_job(lambda: [p.name for p in photo_dir.iterdir()]))
    assert len(files) == 2
    assert all(f.endswith(".jpg") for f in files)
    with Image.open(photo_dir / files[0]) as image:
        assert max(image.size) == 1024
        assert image.format == "JPEG"
    assert len(paprika.photo_requests) == 2
    assert all("Authorization" not in headers for _, headers in paprika.photo_requests)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(paprika.photo_requests) == 2


async def test_photo_field_is_a_signed_path_never_paprikas_url(hass: HomeAssistant) -> None:
    await _set_up(hass)

    recipe = await _call(hass, "get_recipe", uid=BANANA_BREAD)

    assert recipe["photo"].startswith(f"/api/paprika/photo/{BANANA_BREAD}?authSig=")
    assert "/photos/" not in str(recipe)
    assert (await _call(hass, "get_recipe", uid=DAL))["photo"] is None


async def test_signed_photo_path_serves_the_photo(
    hass: HomeAssistant, hass_client_no_auth: Any
) -> None:
    await _set_up(hass)
    path = (await _call(hass, "get_recipe", uid=BANANA_BREAD))["photo"]
    client = await hass_client_no_auth()

    response = await client.get(path)

    assert response.status == 200
    assert response.content_type == "image/jpeg"
    with Image.open(BytesIO(await response.read())) as image:
        assert image.format == "JPEG"


async def test_unsigned_photo_path_is_refused(
    hass: HomeAssistant, hass_client_no_auth: Any
) -> None:
    await _set_up(hass)
    client = await hass_client_no_auth()

    response = await client.get(f"/api/paprika/photo/{BANANA_BREAD}")

    assert response.status == 401


async def test_photo_for_recipe_without_one_is_not_found(
    hass: HomeAssistant, hass_client: Any
) -> None:
    await _set_up(hass)
    client = await hass_client()

    assert (await client.get(f"/api/paprika/photo/{DAL}")).status == 404
    assert (await client.get("/api/paprika/photo/NOPE")).status == 404


async def test_failed_photo_download_leaves_photo_null(
    hass: HomeAssistant, paprika: FakePaprika
) -> None:
    paprika.photos.clear()
    await _set_up(hass)

    recipe = await _call(hass, "get_recipe", uid=BANANA_BREAD)

    assert recipe["photo"] is None


async def test_expired_photo_link_is_refreshed_from_the_recipe(
    hass: HomeAssistant, paprika: FakePaprika, hass_storage: dict[str, Any]
) -> None:
    saved = {uid: dict(recipe) for uid, recipe in paprika.recipes.items()}
    saved[BANANA_BREAD]["photo_url"] = "https://example.com/photos/expired.jpg"
    hass_storage[f"{DOMAIN}.abc.library"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.abc.library",
        "data": {"recipes": saved, "missing": {}, "categories": []},
    }

    await _set_up(hass)

    # Only the recipe with the expired link is fetched again (the others are the
    # two listed-but-missing fixtures, which weren't in the saved library).
    assert f"sync/recipe/{BANANA_BREAD}" in _recipe_fetches(paprika)
    assert f"sync/recipe/{FLAPJACKS}" not in _recipe_fetches(paprika)
    assert (await _call(hass, "get_recipe", uid=BANANA_BREAD))["photo"] is not None


async def test_photo_failures_are_logged_once_per_sync(
    hass: HomeAssistant, paprika: FakePaprika, caplog: pytest.LogCaptureFixture
) -> None:
    paprika.photos.clear()

    await _set_up(hass)

    lines = [
        r
        for r in caplog.records
        if r.name == "custom_components.paprika.library" and r.levelname == "WARNING"
    ]
    assert len(lines) == 1
    assert "Could not download 2 recipe photos" in lines[0].getMessage()
    assert "/photos/" not in lines[0].getMessage()


async def test_photo_body_is_read_to_the_end_across_chunks() -> None:
    reader = StreamReader(Mock(_reading_paused=False), 2**16)
    reader.feed_data(b"first chunk ")
    # The rest arrives after reading has started, as over a real network.
    reading = asyncio.ensure_future(read_limited(reader, 1000))
    await asyncio.sleep(0)
    reader.feed_data(b"second chunk")
    reader.feed_eof()

    assert await reading == b"first chunk second chunk"


async def test_photo_over_the_size_limit_is_refused() -> None:
    reader = StreamReader(Mock(_reading_paused=False), 2**16)
    reader.feed_data(b"x" * 11)
    reader.feed_eof()

    with pytest.raises(PhotoTooLargeError):
        await read_limited(reader, 10)


async def test_failed_photo_is_retried_on_next_poll(
    hass: HomeAssistant, paprika: FakePaprika, freezer: FrozenDateTimeFactory
) -> None:
    photos = dict(paprika.photos)
    paprika.photos.clear()
    await _set_up(hass)
    assert (await _call(hass, "get_recipe", uid=BANANA_BREAD))["photo"] is None
    paprika.photos.update(photos)
    paprika.requests.clear()

    freezer.tick(POLL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (await _call(hass, "get_recipe", uid=BANANA_BREAD))["photo"] is not None
    assert _recipe_fetches(paprika) == [], "a photo retry refetches no unchanged recipe"


async def test_expired_photo_link_refresh_backs_off_when_rate_limited(
    hass: HomeAssistant,
    paprika: FakePaprika,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api, "RECIPE_FETCH_BACKOFF", 0)
    saved = {uid: dict(recipe) for uid, recipe in paprika.recipes.items()}
    saved[BANANA_BREAD]["photo_url"] = "https://example.com/photos/expired.jpg"
    hass_storage[f"{DOMAIN}.abc.library"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.abc.library",
        "data": {"recipes": saved, "missing": {}, "categories": []},
    }
    path = f"sync/recipe/{BANANA_BREAD}"
    paprika.fail(path, 429, times=1)

    await _set_up(hass)

    assert _recipe_fetches(paprika).count(path) == 2
    assert (await _call(hass, "get_recipe", uid=BANANA_BREAD))["photo"] is not None
