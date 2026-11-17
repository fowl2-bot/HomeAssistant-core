"""HTTP adapter for the shared configuration editing service."""

from http import HTTPStatus

from aiohttp import web

from homeassistant.components.http import KEY_HASS, HomeAssistantView, require_admin

from .editor import BaseConfigEditor, InvalidConfigData, InvalidConfigKey


class BaseEditConfigView(HomeAssistantView):
    """Expose an in-process configuration editor over the existing REST API."""

    def __init__(
        self, component: str, config_type: str, editor: BaseConfigEditor
    ) -> None:
        """Initialize the view."""
        self.url = f"/api/config/{component}/{config_type}/{{config_key}}"
        self.name = f"api:config:{component}:{config_type}"
        self.editor = editor

    @require_admin
    async def get(self, request: web.Request, config_key: str) -> web.Response:
        """Read a configuration entry."""
        value = await self.editor.async_get(config_key)
        if value is None:
            return self.json_message("Resource not found", HTTPStatus.NOT_FOUND)
        return self.json(value)

    @require_admin
    async def post(self, request: web.Request, config_key: str) -> web.Response:
        """Validate and persist an entry."""
        try:
            data = await request.json()
        except ValueError:
            return self.json_message("Invalid JSON specified", HTTPStatus.BAD_REQUEST)

        try:
            await self.editor.async_save(config_key, data)
        except InvalidConfigKey as err:
            return self.json_message(f"Key malformed: {err}", HTTPStatus.BAD_REQUEST)
        except InvalidConfigData as err:
            return self.json_message(
                f"Message malformed: {err}", HTTPStatus.BAD_REQUEST
            )

        return self.json({"result": "ok"})

    @require_admin
    async def delete(self, request: web.Request, config_key: str) -> web.Response:
        """Delete an entry."""
        if not await self.editor.async_delete(config_key):
            return self.json_message("Resource not found", HTTPStatus.BAD_REQUEST)
        return self.json({"result": "ok"})
