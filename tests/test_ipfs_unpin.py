import asyncio
import sys
import unittest

from conftest import load

sys.modules["homeassistant.core"].HomeAssistant = type("HomeAssistant", (), {})
sys.modules["aioipfs"].exceptions.APIError = type("APIError", (Exception,), {})

local_gateway = load("ipfs_helpers.add_gateways.local_gateway")
ipfs = load("ipfs")


class FakeIPFS:
    def __init__(self):
        self.mfs = {}
        self.pinned = set()
        self.files = self
        self.pin = self._Pin(self)

    class _Pin:
        def __init__(self, node):
            self.node = node

        async def ls(self):
            return {"Keys": {h: {"Type": "recursive"} for h in self.node.pinned}}

        async def rm(self, ipfs_hash):
            self.node.pinned.discard(ipfs_hash)

    async def stat(self, path):
        if path not in self.mfs:
            raise FileNotFoundError(path)
        return {"Hash": self.mfs[path], "Type": "file"}

    async def rm(self, path, recursive=False):
        del self.mfs[path]

    async def cp(self, src, dst):
        self.mfs[dst] = src.removeprefix("/ipfs/")

    async def ls(self, path):
        prefix = path.rstrip("/") + "/"
        return {"Entries": [{"Name": p[len(prefix):]} for p in sorted(self.mfs) if p.startswith(prefix)]}


class FakeHass(sys.modules["homeassistant.core"].HomeAssistant):
    def __init__(self):
        self.data = {ipfs.DOMAIN: {}}
        self.states = type("S", (), {"async_set": lambda *a, **k: None})()


class RemoveUnpins(unittest.TestCase):
    def setUp(self):
        self.hass = FakeHass()
        self.node = FakeIPFS()
        self.node.mfs["/telemetry/a-1"] = "QmOld"
        self.node.pinned.add("QmOld")

    def test_replacing_a_file_releases_its_pin(self):
        gw = local_gateway.LocalGateway(self.hass)
        asyncio.run(gw._remove("/telemetry/a-1", self.node))
        self.assertNotIn("/telemetry/a-1", self.node.mfs)
        self.assertNotIn("QmOld", self.node.pinned)

    def test_old_telemetry_cleanup_releases_pins(self):
        for i in range(2, ipfs.IPFS_MAX_FILE_NUMBER + 3):
            self.node.mfs[f"{ipfs.IPFS_TELEMETRY_PATH}/a-{i}"] = f"Qm{i}"
            self.node.pinned.add(f"Qm{i}")
        self.node.mfs[f"{ipfs.IPFS_TELEMETRY_PATH}/a-1"] = "QmOld"
        node = self.node

        class Client:
            async def __aenter__(self):
                return node

            async def __aexit__(self, *a):
                return False

        sys.modules["aioipfs"].AsyncIPFS = Client
        asyncio.run(ipfs._delete_ipfs_telemetry_files_if_needed(self.hass))
        left = [p for p in node.mfs if p.startswith(ipfs.IPFS_TELEMETRY_PATH)]
        self.assertEqual(len(left), ipfs.IPFS_MAX_FILE_NUMBER)
        self.assertEqual(len(node.pinned), ipfs.IPFS_MAX_FILE_NUMBER)


if __name__ == "__main__":
    unittest.main()
