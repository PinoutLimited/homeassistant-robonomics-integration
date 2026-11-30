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
    "homeassistant.helpers.hassio", "homeassistant.util", "homeassistant.util.ssl",
    "homeassistant.util.dt", "homeassistant.auth", "homeassistant.auth.const",
    "homeassistant.auth.providers", "homeassistant.components.file_upload",
    "homeassistant.exceptions", "homeassistant.helpers.service",
    "aioipfs", "aiofile", "aiofiles", "aiohttp", "async_timeout", "ipfshttpclient2", "pinatapy",
    "pyproxy", "pyproxy.utils", "pyproxy.utils.message", "voluptuous",
]:
    sys.modules.setdefault(name, mock.MagicMock(name=name))

pkg = types.ModuleType("rbx")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["rbx"] = pkg


def load(module: str):
    return importlib.import_module(f"rbx.{module}")
