"""Coordinate YAML configuration edits within Home Assistant.

Callers editing the same file through this helper share a lock covering the
read-modify-atomic-write transaction. This does not protect against callers
that bypass the helper or writers in another process.
"""

import asyncio
from collections.abc import Callable
import os
from typing import Any, cast

from homeassistant.core import HomeAssistant, callback
from homeassistant.util.file import write_utf8_file_atomic
from homeassistant.util.yaml import dump, load_yaml
from homeassistant.util.yaml.loader import JSON_TYPE

_DATA_STORES = "yaml_config.file_stores"


class ConfigFileStore:
    """Serialize read-modify-write operations for one YAML configuration file."""

    def __init__(self, hass: HomeAssistant, path: str) -> None:
        """Initialize a file store with an absolute path."""
        self._hass = hass
        self._path = path
        self._mutation_lock = asyncio.Lock()

    async def _async_load[_T: (dict[str, dict[str, Any]], list[dict[str, Any]])](
        self, empty_factory: Callable[[], _T]
    ) -> _T:
        """Load the current data with the mutation lock held."""
        current = await self._hass.async_add_executor_job(_read, self._path)
        return cast(_T, current) if current else empty_factory()

    async def async_read[_T: (dict[str, dict[str, Any]], list[dict[str, Any]])](
        self, empty_factory: Callable[[], _T]
    ) -> _T:
        """Read a consistent YAML configuration snapshot."""
        async with self._mutation_lock:
            return await self._async_load(empty_factory)

    async def async_update[
        _T: (dict[str, dict[str, Any]], list[dict[str, Any]])
    ](
        self, empty_factory: Callable[[], _T], mutate: Callable[[_T], bool]
    ) -> bool:
        """Apply a synchronous mutation under the shared lock.

        The callback runs on the Home Assistant event loop. Return False to
        skip the write (for example, when the entry does not exist). Exceptions
        also abort without writing. Cancellation during the write waits for
        the executor to finish before releasing the lock. Authorization is the
        caller's responsibility.
        """
        async with self._mutation_lock:
            current = await self._async_load(empty_factory)
            if not mutate(current):
                return False
            write = self._hass.async_add_executor_job(_write, self._path, current)
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                # Cancellation of an HTTP request must not unlock this file
                # while its executor write is still in progress.
                await write
                raise
            return True


@callback
def async_get_config_file_store(hass: HomeAssistant, path: str) -> ConfigFileStore:
    """Return the shared YAML editor for an absolute configuration file path."""
    if not os.path.isabs(path):
        raise ValueError("Config file store requires an absolute path")

    path = os.path.normpath(path)
    stores: dict[str, ConfigFileStore] = hass.data.setdefault(_DATA_STORES, {})
    if (store := stores.get(path)) is None:
        store = stores[path] = ConfigFileStore(hass, path)
    return store


def _read(path: str) -> JSON_TYPE | None:
    """Read YAML from disk, if present."""
    if not os.path.isfile(path):
        return None
    return load_yaml(path)


def _write(path: str, data: dict | list) -> None:
    """Serialize before atomically replacing the YAML file."""
    contents = dump(data)
    write_utf8_file_atomic(path, contents)
