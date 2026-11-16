"""Load integration modules without a Home Assistant install: stub only the HA imports."""
import importlib
import pathlib
import sys
import types
from unittest import mock

PKG_DIR = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "robonomics"

for name in [
    "homeassistant", "homeassistant.core", "homeassistant.const", "homeassistant.components",
    "homeassistant.components.persistent_notification", "homeassistant.helpers",
    "homeassistant.helpers.aiohttp_client", "homeassistant.helpers.json", "homeassistant.helpers.storage",
    "homeassistant.helpers.hassio", "aioipfs",
]:
    sys.modules.setdefault(name, mock.MagicMock(name=name))

pkg = types.ModuleType("rbx")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["rbx"] = pkg


def load(module: str):
    return importlib.import_module(f"rbx.{module}")
