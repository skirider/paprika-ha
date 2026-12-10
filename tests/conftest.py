"""Shared fixtures.

Every test runs against `FakePaprika`: aioresponses intercepts all aiohttp requests,
so the real Paprika service is never contacted and nothing needs mocking per test.
pytest-homeassistant-custom-component's socket blocking is a second safety net.
"""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
import re

from aioresponses import aioresponses
import pytest

from custom_components.paprika import library
from custom_components.paprika.api import PaprikaApi

from .fake_paprika import PHOTO_HOST, TOKEN, FakePaprika, refuse

PAPRIKA_URL = re.compile(r"^https://(www\.)?paprikaapp\.com/api/.*")
PHOTO_URL = re.compile("^" + re.escape(PHOTO_HOST) + ".*")
ANY_URL = re.compile(r".*")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/paprika in every test."""


@pytest.fixture(autouse=True)
def photo_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep downloaded recipe photos out of the shared test config directory."""
    path = tmp_path / "paprika_photos"
    monkeypatch.setattr(library, "PHOTO_DIR", str(path))
    return path


@pytest.fixture(autouse=True)
def paprika() -> Iterator[FakePaprika]:
    """The fake Paprika account that every request in a test is served from."""
    fake = FakePaprika()
    # Local servers (hass_client, aiohttp_client) pass through; pytest-socket only allows those.
    with aioresponses(passthrough=["http://127.0.0.1"]) as mock:
        for method in ("GET", "POST", "PUT", "DELETE"):
            mock.add(PAPRIKA_URL, method=method, callback=_bind(fake, method), repeat=True)
        mock.add(PHOTO_URL, method="GET", callback=fake.handle_photo, repeat=True)
        for method in ("GET", "POST", "PUT", "DELETE"):
            mock.add(ANY_URL, method=method, callback=refuse, repeat=True)
        yield fake


def _bind(fake: FakePaprika, method: str):
    return lambda url, **kwargs: fake.handle(url, method=method, **kwargs)


@pytest.fixture
async def client() -> AsyncIterator[PaprikaApi]:
    """A PaprikaApi client signed in to the fake account."""
    api = PaprikaApi(TOKEN)
    yield api
    await api.async_close()
