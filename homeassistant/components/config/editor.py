"""Shared editing operations for UI-managed YAML configuration.

Transport-specific authentication and error responses belong to the caller.
"""

from collections.abc import Callable, Coroutine
from typing import Any, override

import probatio

from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.yaml_config import async_get_config_file_store
from homeassistant.util.hass_dict import HassKey

from .const import ACTION_CREATE_UPDATE, ACTION_DELETE

type _ConfigData = dict[str, dict[str, Any]] | list[dict[str, Any]]
type _PostWriteHook = Callable[[str, str], Coroutine[Any, Any, None]]

_EDITORS: HassKey[dict[str, "BaseConfigEditor[Any]"]] = HassKey(
    "config_yaml_editors"
)


class InvalidConfigKey(HomeAssistantError):
    """A configuration key was rejected."""


class InvalidConfigData(HomeAssistantError):
    """Configuration data was rejected."""


class BaseConfigEditor[_DataT: (dict[str, dict[str, Any]], list[dict[str, Any]])]:
    """Validate and persist one class of UI-managed configuration."""

    def __init__(
        self,
        hass: HomeAssistant,
        path: str,
        key_schema: Callable[[Any], str],
        *,
        post_write_hook: _PostWriteHook | None = None,
        data_schema: Callable[[dict[str, Any]], Any] | None = None,
        data_validator: Callable[
            [HomeAssistant, str, dict[str, Any]],
            Coroutine[Any, Any, dict[str, Any] | None],
        ]
        | None = None,
    ) -> None:
        """Initialize the editor."""
        if (data_schema is None) == (data_validator is None):
            raise ValueError("Must specify exactly one of data_schema or data_validator")
        self.hass = hass
        self.path = path
        self.key_schema = key_schema
        self.data_schema = data_schema
        self.data_validator = data_validator
        self.post_write_hook = post_write_hook
        self._store = async_get_config_file_store(hass, hass.config.path(path))

    def _empty_config(self) -> _DataT:
        """Return an empty configuration for a missing file."""
        raise NotImplementedError

    def _get_value(self, data: _DataT, config_key: str) -> dict[str, Any] | None:
        """Find a configuration entry."""
        raise NotImplementedError

    def _write_value(
        self, data: _DataT, config_key: str, new_value: dict[str, Any]
    ) -> None:
        """Write an entry into the loaded configuration."""
        raise NotImplementedError

    def _delete_value(self, data: _DataT, config_key: str) -> None:
        """Delete an entry from the loaded configuration."""
        raise NotImplementedError

    async def async_get(self, config_key: str) -> dict[str, Any] | None:
        """Read a single entry."""
        current = await self._store.async_read(self._empty_config)
        return self._get_value(current, config_key)

    async def async_save(self, config_key: str, value: dict[str, Any]) -> None:
        """Validate and atomically persist a single entry."""
        try:
            self.key_schema(config_key)
        except probatio.Invalid as err:
            raise InvalidConfigKey(str(err)) from err

        try:
            if self.data_validator is not None:
                await self.data_validator(self.hass, config_key, value)
            else:
                # Exactly one validator is required by __init__.
                self.data_schema(value)  # type: ignore[misc]
        except (probatio.Invalid, HomeAssistantError) as err:
            raise InvalidConfigData(str(err)) from err

        def mutate(current: _DataT) -> bool:
            self._write_value(current, config_key, value)
            return True

        await self._store.async_update(
            self._empty_config,
            mutate,
            on_commit=lambda: self._post_write(ACTION_CREATE_UPDATE, config_key),
        )

    async def async_delete(self, config_key: str) -> bool:
        """Delete an entry; return False when no such entry exists."""

        def mutate(current: _DataT) -> bool:
            if self._get_value(current, config_key) is None:
                return False
            self._delete_value(current, config_key)
            return True

        return await self._store.async_update(
            self._empty_config,
            mutate,
            on_commit=lambda: self._post_write(ACTION_DELETE, config_key),
        )

    @callback
    def _post_write(self, action: str, config_key: str) -> None:
        """Schedule the same reload or cleanup for every caller."""
        if self.post_write_hook is not None:
            self.hass.async_create_task(self.post_write_hook(action, config_key))


class KeyBasedConfigEditor(BaseConfigEditor[dict[str, dict[str, Any]]]):
    """Edit configuration keyed by slug."""

    @override
    def _empty_config(self) -> dict[str, dict[str, Any]]:
        """Return empty configuration."""
        return {}

    @override
    def _get_value(
        self, data: dict[str, dict[str, Any]], config_key: str
    ) -> dict[str, Any] | None:
        """Get the entry."""
        return data.get(config_key)

    @override
    def _write_value(
        self,
        data: dict[str, dict[str, Any]],
        config_key: str,
        new_value: dict[str, Any],
    ) -> None:
        """Update the entry."""
        data.setdefault(config_key, {}).update(new_value)

    @override
    def _delete_value(
        self, data: dict[str, dict[str, Any]], config_key: str
    ) -> None:
        """Delete the entry."""
        del data[config_key]


class IdBasedConfigEditor(BaseConfigEditor[list[dict[str, Any]]]):
    """Edit a list of entries identified by `id`."""

    @override
    def _empty_config(self) -> list[dict[str, Any]]:
        """Return empty configuration."""
        return []

    @override
    def _get_value(
        self, data: list[dict[str, Any]], config_key: str
    ) -> dict[str, Any] | None:
        """Get the entry."""
        return next((value for value in data if value.get(CONF_ID) == config_key), None)

    @override
    def _write_value(
        self, data: list[dict[str, Any]], config_key: str, new_value: dict[str, Any]
    ) -> None:
        """Update the entry."""
        if (value := self._get_value(data, config_key)) is None:
            value = {CONF_ID: config_key}
            data.append(value)
        value.update(new_value)

    @override
    def _delete_value(self, data: list[dict[str, Any]], config_key: str) -> None:
        """Delete the entry."""
        index = next(
            idx for idx, value in enumerate(data) if value.get(CONF_ID) == config_key
        )
        data.pop(index)


@callback
def async_register_config_editor(
    hass: HomeAssistant, domain: str, editor: BaseConfigEditor[Any]
) -> None:
    """Register the editor for callers inside Home Assistant."""
    editors = hass.data.setdefault(_EDITORS, {})
    if domain in editors:
        raise ValueError(f"Config editor already registered for {domain}")
    editors[domain] = editor


@callback
def async_get_config_editor(
    hass: HomeAssistant, domain: str
) -> BaseConfigEditor[Any] | None:
    """Look up a registered editor, without requiring an HTTP request."""
    return hass.data.get(_EDITORS, {}).get(domain)
