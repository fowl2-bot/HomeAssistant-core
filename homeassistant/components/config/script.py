"""Provide configuration end points for scripts."""

from typing import Any, override

from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN
from homeassistant.components.script.config import async_validate_config_item  # pylint: disable=home-assistant-component-root-import
from homeassistant.config import SCRIPT_CONFIG_PATH
from homeassistant.const import SERVICE_RELOAD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import ACTION_DELETE
from .editor import KeyBasedConfigEditor, async_register_config_editor
from .view import BaseEditConfigView


@callback
def async_setup(hass: HomeAssistant) -> bool:
    """Set up the script config API."""

    async def hook(action: str, config_key: str) -> None:
        """post_write_hook for Config View that reloads scripts."""
        if action != ACTION_DELETE:
            await hass.services.async_call(SCRIPT_DOMAIN, SERVICE_RELOAD)
            return

        ent_reg = er.async_get(hass)

        entity_id = ent_reg.async_get_entity_id(
            SCRIPT_DOMAIN, SCRIPT_DOMAIN, config_key
        )

        if entity_id is None:
            return

        ent_reg.async_remove(entity_id)

    editor = ScriptConfigEditor(
        hass,
        SCRIPT_CONFIG_PATH,
        cv.slug,
        post_write_hook=hook,
            data_validator=async_validate_config_item,
    )
    async_register_config_editor(hass, SCRIPT_DOMAIN, editor)
    hass.http.register_view(BaseEditConfigView(SCRIPT_DOMAIN, "config", editor))
    return True


class ScriptConfigEditor(KeyBasedConfigEditor):
    """Edit script config."""

    @override
    def _write_value(
        self,
        data: dict[str, dict[str, Any]],
        config_key: str,
        new_value: dict[str, Any],
    ) -> None:
        """Set value."""
        data[config_key] = new_value
