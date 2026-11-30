"""robonomics-interface 3.0 against what the integration wrote on the 1.x stack (fixtures/old_stack.json)."""
import asyncio
import json
import pathlib
import unittest
from unittest import mock

from robonomicsinterface import Keypair
from robonomicsinterface.extrinsic import Event

from conftest import load

utils = load("utils")
file_parser = load("config_flow_helpers.file_parser")
validation = load("config_flow_helpers.validation")
OLD = json.loads((pathlib.Path(__file__).parent / "fixtures" / "old_stack.json").read_text())


class KeysTest(unittest.TestCase):
    def test_same_address_from_mnemonic_and_stored_seed(self):
        self.assertEqual(Keypair.from_mnemonic(OLD["mnemonic"]).address, OLD["address"])
        # config entries keep CONF_ADMIN_SEED as the 0x seed the old stack stored
        self.assertEqual(Keypair.from_secret(OLD["seed_hex"]).address, OLD["address"])
        self.assertEqual(Keypair.from_secret(OLD["account_seed_hex"]).address, OLD["address"])

    def test_config_flow_turns_a_mnemonic_into_the_old_seed(self):
        self.assertEqual(validation.ConfigValidator.get_raw_seed_from_config(OLD["mnemonic"]), OLD["seed_hex"])

    def test_polkadotjs_backup_opens_to_the_seed(self):
        seed = file_parser._open_ed25519_backup(OLD["backup"], OLD["backup_password"])
        self.assertEqual("0x" + seed.hex(), OLD["seed_hex"])

    def test_polkadotjs_backup_wrong_password(self):
        from nacl.exceptions import CryptoError
        with self.assertRaises(CryptoError):
            file_parser._open_ed25519_backup(OLD["backup"], "wrong")


class EncryptionTest(unittest.TestCase):
    controller = Keypair.from_mnemonic(OLD["mnemonic"])
    device = Keypair.from_mnemonic(OLD["device_mnemonic"])

    def test_old_telemetry_for_devices_opens(self):
        for kp in (self.controller, self.device):
            self.assertEqual(
                utils.decrypt_message_devices(OLD["for_devices"], self.controller.public_key, kp), OLD["payload"]
            )

    def test_old_box_opens(self):
        got = utils.decrypt_message(OLD["box_device_to_controller"], self.device.public_key, self.controller)
        self.assertEqual(got, b"hello")

    def test_new_telemetry_round_trip_and_fresh_nonces(self):
        packed = utils.encrypt_for_devices(OLD["payload"], self.controller, [self.device.address, self.controller.address])
        self.assertEqual(utils.decrypt_message_devices(packed, self.controller.public_key, self.device), OLD["payload"])
        boxes = json.loads(packed).values()
        self.assertEqual(len({b[2:50] for b in boxes}), len(boxes), "every box has its own nonce")

    def test_device_check(self):
        self.assertTrue(utils.check_if_address_is_ed(self.device.address))


class HashesTest(unittest.TestCase):
    def test_qm_to_bytes_matches_old(self):
        self.assertEqual(utils.ipfs_qm_hash_to_32_bytes(OLD["qm"]), OLD["qm_bytes"])
        self.assertEqual(utils.ipfs_32_bytes_to_qm_hash(OLD["qm_bytes"]), OLD["qm"])

    def test_web3_auth_signs_the_address(self):
        kp = Keypair.from_secret(OLD["seed_hex"])
        user, signature = utils.web_3_auth(kp)
        self.assertEqual(user, f"sub-{kp.address}")
        self.assertTrue(kp.verify(kp.address, bytes.fromhex(signature[2:])))


class EventsTest(unittest.TestCase):
    def setUp(self):
        self.robonomics_mod = load("robonomics")
        self.hass = mock.MagicMock()
        self.hass.data = {"robonomics": {}}
        self.tasks = []
        self.hass.async_create_task.side_effect = lambda coro: self.tasks.append(coro) or coro.close()
        controller = Keypair.from_mnemonic(OLD["mnemonic"])
        self.device = Keypair.from_mnemonic(OLD["device_mnemonic"]).address
        self.owner = "4CQpDYZjhvH5tSNvTFQPcYDPtP6S2pG8M3YTc9KNiwPpFi4r"
        with mock.patch.object(self.robonomics_mod, "RobonomicsClient"):
            self.r = self.robonomics_mod.Robonomics(self.hass, self.owner, OLD["seed_hex"], None, "polkadot")
        self.controller = controller.address
        self.r.devices_list = [self.device]

    def test_new_devices_updates_the_list_without_the_controller(self):
        other = Keypair.from_mnemonic(Keypair.generate_mnemonic()).address
        self.r._dispatch(Event("RWS", "NewDevices", (self.owner, [self.owner, self.controller, other]), 1))
        self.assertEqual(self.r.devices_list, [self.owner, other])

    def test_new_devices_of_another_owner_is_ignored(self):
        self.r._dispatch(Event("RWS", "NewDevices", (self.device, []), 1))
        self.assertEqual(self.r.devices_list, [self.device])

    def test_launch_to_controller_from_device_is_handled(self):
        with mock.patch.object(self.r, "_handle_launch", mock.AsyncMock()) as handle:
            self.r._dispatch(Event("Launch", "NewLaunch", (self.device, self.controller, OLD["qm_bytes"]), 1))
            handle.assert_called_once_with(self.device, OLD["qm_bytes"])

    def test_launch_from_stranger_or_to_another_robot_is_ignored(self):
        stranger = Keypair.from_mnemonic(Keypair.generate_mnemonic()).address
        with mock.patch.object(self.r, "_handle_launch", mock.AsyncMock()) as handle:
            self.r._dispatch(Event("Launch", "NewLaunch", (stranger, self.controller, OLD["qm_bytes"]), 1))
            self.r._dispatch(Event("Launch", "NewLaunch", (self.device, stranger, OLD["qm_bytes"]), 1))
            handle.assert_not_called()

    def test_finality_gap_reads_every_block_once(self):
        client = self.r.client
        client.chain.block_hash = mock.AsyncMock(side_effect=lambda n: f"0x{n:064x}")
        client.query = mock.AsyncMock(return_value=[])
        asyncio.run(self.r._process_up_to(100))
        asyncio.run(self.r._process_up_to(103))
        self.assertEqual([c.args[0] for c in client.chain.block_hash.call_args_list], [100, 101, 102, 103])


if __name__ == "__main__":
    unittest.main()
