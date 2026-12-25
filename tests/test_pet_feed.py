"""Offline tests for the pet camera treat command and button."""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from debug_tools.bootstrap import _bootstrap_integration_modules

MODULES = _bootstrap_integration_modules()
COORDINATOR = MODULES["coordinator"].CloudEdgeMeariCoordinator
API = importlib.import_module("custom_components.cloudplus.api")


class FakeHomeAssistantError(Exception):
    """Stand-in for homeassistant.exceptions.HomeAssistantError."""


def load_button() -> ModuleType:
    """Import the button platform with its Home Assistant types stubbed."""
    component = ModuleType("homeassistant.components.button")
    component.ButtonEntity = type("ButtonEntity", (), {})
    errors = ModuleType("homeassistant.exceptions")
    errors.HomeAssistantError = FakeHomeAssistantError
    errors.ServiceValidationError = type("ServiceValidationError", (FakeHomeAssistantError,), {})
    stubs = {component.__name__: component, errors.__name__: errors}
    with patch.dict(sys.modules, stubs):
        return importlib.import_module("custom_components.cloudplus.button")


BUTTON = load_button()


class PetFeedApiTests(unittest.TestCase):
    """The wire format of the treat command."""

    def send(self, reply: dict) -> tuple[bool, Mock]:
        """Send one treat command against a fake cloud reply."""
        client = API.MeariApiClient.__new__(API.MeariApiClient)
        client._openapi_get = Mock(return_value=reply)
        return client.pet_feed("synthetic-camera"), client._openapi_get

    def test_sends_code_845_once_directly_to_the_device(self) -> None:
        ok, request = self.send({"code": 100001})
        self.assertTrue(ok)
        request.assert_called_once()
        path, params = request.call_args.args
        self.assertEqual(path, "/openapi/device/config")
        self.assertNotIn("target", params)
        payload = json.loads(base64.b64decode(params["params"]))
        self.assertEqual(payload["action"], "set")
        self.assertEqual(payload["iot"], {"845": 1})

    def test_reports_a_rejected_command(self) -> None:
        with self.assertLogs(API._LOGGER, "WARNING"):
            ok, request = self.send({"errid": 7})
        self.assertFalse(ok)
        request.assert_called_once()


class TreatButtonTests(unittest.TestCase):
    """When the button exists and what a press does."""

    def buttons(self, caps: dict) -> list:
        """Set up the platform for a camera with the given capabilities."""
        coord = COORDINATOR.__new__(COORDINATOR)
        coord._capabilities = caps
        coord._device = {}
        coord._sn_num = "synthetic-camera"
        coord._device_name = "Synthetic camera"
        coord._device_category = "ipc"
        coord._is_snap = False
        coord._api = None
        entry = SimpleNamespace(entry_id="entry")
        hass = SimpleNamespace(data={BUTTON.DOMAIN: {"entry": coord}})
        added: list = []
        asyncio.run(BUTTON.async_setup_entry(hass, entry, added.extend))
        return added

    def test_only_pet_cameras_get_the_button(self) -> None:
        self.assertEqual(self.buttons({}), [])
        self.assertEqual([b._attr_name for b in self.buttons({"pet": 1})], ["Give Treat"])

    def press(self, **feed: object) -> Mock:
        """Press the button with a fake API result."""
        button = self.buttons({"pet": 1})[0]
        button._coordinator._api = Mock(pet_feed=Mock(**feed))

        async def run(func, *args):
            return func(*args)

        button.hass = SimpleNamespace(async_add_executor_job=run)
        asyncio.run(button.async_press())
        return button._coordinator._api.pet_feed

    def test_press_sends_one_treat(self) -> None:
        self.press(return_value=True).assert_called_once_with("synthetic-camera")

    def test_failures_surface_without_the_request_url(self) -> None:
        with self.assertRaises(FakeHomeAssistantError):
            self.press(return_value=False)
        with self.assertRaises(FakeHomeAssistantError) as caught:
            self.press(side_effect=OSError("https://host/?signature=secret"))
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
