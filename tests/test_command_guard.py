import json

import unittest
from substrateinterface import Keypair, KeypairType

from conftest import load

guard_mod = load("command_guard")
utils = load("utils")

NOW = 1_800_000_000


def kp(phrase=None):
    return Keypair.create_from_mnemonic(phrase or Keypair.generate_mnemonic(), crypto_type=KeypairType.ED25519, ss58_format=32)


CTRL, ALICE, MALLORY = kp(), kp(), kp()
DEVICES = [ALICE.ss58_address]


def open_box(hex_data: str, sender: str) -> str:
    pk = Keypair(ss58_address=sender, crypto_type=KeypairType.ED25519).public_key
    return utils.decrypt_message(hex_data, pk, CTRL).decode()


def call(sender_kp, body, claimed=None):
    data = utils.encrypt_message(json.dumps(body), sender_kp, CTRL.public_key)
    return {"sender": claimed or sender_kp.ss58_address, "data": data}


def body(**kw):
    b = {"v": 2, "platform": "light", "name": "turn_on", "params": {"entity_id": "light.kitchen", "brightness": 200}, "ts": NOW, "nonce": "0x00112233445566778899aabb"}
    b.update(kw)
    return b


class CommandGuardTest(unittest.TestCase):
    def setUp(self):
        self.guard = guard_mod.CommandGuard(clock=lambda: NOW)

    def test_accepts_v2_from_a_listed_device(self):
        c = self.guard.check(call(ALICE, body()), DEVICES, open_box)
        self.assertEqual((c.sender, c.platform, c.name, c.entity_id, c.params), (ALICE.ss58_address, "light", "turn_on", "light.kitchen", {"brightness": 200}))


    def test_rejects_plaintext_json(self):
        with self.assertRaisesRegex(guard_mod.Rejected, "not an encrypted command"):
            self.guard.check(body(), DEVICES, open_box)


    def test_rejects_sender_outside_the_subscription(self):
        with self.assertRaisesRegex(guard_mod.Rejected, "not a device"):
            self.guard.check(call(MALLORY, body()), DEVICES, open_box)


    def test_rejects_impersonation_of_a_listed_device(self):
        with self.assertRaisesRegex(guard_mod.Rejected, "does not open"):
            self.guard.check(call(MALLORY, body(), claimed=ALICE.ss58_address), DEVICES, open_box)


    def test_rejects_replay(self):
        msg = call(ALICE, body())
        self.guard.check(msg, DEVICES, open_box)
        with self.assertRaisesRegex(guard_mod.Rejected, "replayed"):
            self.guard.check(msg, DEVICES, open_box)


    def test_rejects_stale_and_unversioned(self):
        with self.assertRaisesRegex(guard_mod.Rejected, "stale"):
            self.guard.check(call(ALICE, body(ts=NOW - 61)), DEVICES, open_box)
        legacy = {k: v for k, v in body().items() if k not in ("v", "ts", "nonce")}
        with self.assertRaisesRegex(guard_mod.Rejected, "unversioned"):
            self.guard.check(call(ALICE, legacy), DEVICES, open_box)


    def test_every_box_gets_a_fresh_nonce(self):
        """substrate-interface's default nonce is fixed per process; utils.encrypt_message must not use it."""
        nonces = {utils.encrypt_message("x", CTRL, ALICE.public_key)[2:50] for _ in range(20)}
        self.assertEqual(len(nonces), 20)


    def test_v2_command_in_the_app_wire_format_is_accepted(self):
        """Same body shape as packages/home sealCommand; the JS->Python path itself is proven by the stand e2e."""
        msg = call(ALICE, body(nonce="0x" + "ab" * 12))
        self.assertEqual(self.guard.check(msg, DEVICES, open_box).entity_id, "light.kitchen")


if __name__ == "__main__":
    unittest.main()
