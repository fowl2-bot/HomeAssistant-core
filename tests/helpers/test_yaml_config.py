"""Test shared YAML configuration file transactions."""

import asyncio
from collections.abc import Callable
from threading import Event
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers import yaml_config
from homeassistant.helpers.yaml_config import async_get_config_file_store


def _append(item: str) -> Callable[[list[dict[str, str]]], bool]:
    """Build a synchronous list mutation."""

    def mutate(data: list[dict[str, str]]) -> bool:
        data.append({"id": item})
        return True

    return mutate


async def test_config_file_store_shared_per_path(hass: HomeAssistant) -> None:
    """All clients editing the same path reuse the same lock and store."""
    path = hass.config.path("automations.yaml")
    store = async_get_config_file_store(hass, path)

    assert async_get_config_file_store(hass, path) is store
    assert async_get_config_file_store(hass, f"{path}/../automations.yaml") is store
    assert (
        async_get_config_file_store(hass, hass.config.path("scripts.yaml")) is not store
    )


def test_config_file_store_requires_absolute_path(hass: HomeAssistant) -> None:
    """Reject paths that depend on the process working directory."""
    with pytest.raises(ValueError, match="absolute path"):
        async_get_config_file_store(hass, "automations.yaml")


async def test_config_file_store_serializes_concurrent_writes(
    hass: HomeAssistant,
) -> None:
    """Concurrent read-modify-write callers cannot discard each other's edits."""
    store = async_get_config_file_store(hass, hass.config.path("test_shared_yaml.yaml"))

    results = await asyncio.gather(
        *(store.async_update(list, _append(str(i))) for i in range(10))
    )

    assert all(results)
    data = await store.async_read(list)
    assert sorted(row["id"] for row in data) == [str(i) for i in range(10)]


async def test_config_file_store_rejected_mutation(hass: HomeAssistant) -> None:
    """Rejecting a mutation does not persist any in-memory changes."""
    store = async_get_config_file_store(hass, hass.config.path("test_reject_yaml.yaml"))
    commits: list[str] = []
    assert await store.async_update(
        list, _append("original"), on_commit=lambda: commits.append("original")
    )

    def reject(data: list[dict[str, str]]) -> bool:
        data.append({"id": "unwanted"})
        return False

    assert not await store.async_update(
        list, reject, on_commit=lambda: commits.append("rejected")
    )
    assert commits == ["original"]
    assert await store.async_read(list) == [{"id": "original"}]


async def test_config_file_store_exception_does_not_write(hass: HomeAssistant) -> None:
    """Exceptions leave the file unchanged and release the mutation lock."""
    store = async_get_config_file_store(hass, hass.config.path("test_error_yaml.yaml"))
    assert await store.async_update(list, _append("original"))

    def fail(data: list[dict[str, str]]) -> bool:
        data.append({"id": "unwanted"})
        raise ValueError("conflict")

    commits: list[str] = []
    with pytest.raises(ValueError, match="conflict"):
        await store.async_update(
            list, fail, on_commit=lambda: commits.append("failed")
        )

    assert not commits
    assert await store.async_update(
        list, _append("next"), on_commit=lambda: commits.append("next")
    )
    assert commits == ["next"]
    assert await store.async_read(list) == [{"id": "original"}, {"id": "next"}]


async def test_config_file_store_failed_write_does_not_notify(
    hass: HomeAssistant,
) -> None:
    """Do not report a commit when writing to disk fails."""
    store = async_get_config_file_store(hass, hass.config.path("test_failed_yaml.yaml"))
    commits: list[str] = []
    with patch.object(yaml_config, "_write", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            await store.async_update(
                list, _append("failed"), on_commit=lambda: commits.append("failed")
            )

    assert not commits
    assert await store.async_read(list) == []
    assert await store.async_update(
        list, _append("working"), on_commit=lambda: commits.append("working")
    )
    assert commits == ["working"]
    assert await store.async_read(list) == [{"id": "working"}]


async def test_config_file_store_waits_for_write_after_cancellation(
    hass: HomeAssistant,
) -> None:
    """Cancelling a writer cannot unlock while its executor is writing."""
    store = async_get_config_file_store(hass, hass.config.path("test_cancel_yaml.yaml"))
    started = Event()
    allow_write = Event()
    original_write = yaml_config._write
    commits: list[str] = []

    def delayed_write(path: str, data: dict | list) -> None:
        started.set()
        if not allow_write.wait(timeout=10):
            raise TimeoutError("Test write was not released")
        original_write(path, data)

    with patch.object(yaml_config, "_write", side_effect=delayed_write):
        first = asyncio.create_task(
            store.async_update(
                list, _append("first"), on_commit=lambda: commits.append("first")
            )
        )
        try:
            assert await hass.async_add_executor_job(started.wait, 5)
            first.cancel()
            await asyncio.sleep(0)
            assert not first.done()

            second = asyncio.create_task(
                store.async_update(
                    list, _append("second"), on_commit=lambda: commits.append("second")
                )
            )
            await asyncio.sleep(0)
            assert not second.done()

            allow_write.set()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert await second
        finally:
            allow_write.set()

    assert commits == ["first", "second"]
    assert await store.async_read(list) == [{"id": "first"}, {"id": "second"}]
