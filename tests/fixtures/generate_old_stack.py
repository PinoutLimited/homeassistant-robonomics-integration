"""Writes old_stack.json: values made by the 1.x stack (substrate-interface 1.8.1 and
robonomics-interface 1.6.3, what the integration ran on before 3.0). The tests check that
the 3.0 code reads them and that the old stack opens what 3.0 writes.

Run with those two packages installed: python tests/fixtures/generate_old_stack.py
"""
import json
import pathlib

from robonomicsinterface import Account
from robonomicsinterface.utils import ipfs_32_bytes_to_qm_hash, ipfs_qm_hash_to_32_bytes, web_3_auth
from substrateinterface import Keypair, KeypairType

MNEMONIC = "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
DEVICE_MNEMONIC = "legal winner thank year wave sausage worth useful legal winner thank yellow"
QM = "QmdVrwQ5cjMFZTgSuATGN5DmcrGySyoatHcmGdSTVyJrtS"


def ed(m):
    return Keypair.create_from_mnemonic(m, crypto_type=KeypairType.ED25519, ss58_format=32)


controller, device = ed(MNEMONIC), ed(DEVICE_MNEMONIC)
data_mnemonic = Keypair.generate_mnemonic()
data_kp = ed(data_mnemonic)
payload = json.dumps({"twin_id": 7, "entities": {"light.lamp": "on"}})
for_devices = {
    controller.ss58_address: "0x" + controller.encrypt_message(data_mnemonic, controller.public_key, nonce=bytes(range(24))).hex(),
    device.ss58_address: "0x" + controller.encrypt_message(data_mnemonic, device.public_key, nonce=bytes(range(1, 25))).hex(),
    "data": "0x" + controller.encrypt_message(payload, data_kp.public_key, nonce=bytes(range(2, 26))).hex(),
}
usr, pwd = web_3_auth("0x" + controller.private_key.hex())
out = {
    "mnemonic": MNEMONIC,
    "device_mnemonic": DEVICE_MNEMONIC,
    "address": controller.ss58_address,
    "seed_hex": "0x" + controller.private_key.hex(),
    "account_seed_hex": "0x" + Account(MNEMONIC, crypto_type=KeypairType.ED25519).keypair.private_key.hex(),
    "payload": payload,
    "for_devices": json.dumps(for_devices),
    "box_device_to_controller": "0x" + device.encrypt_message("hello", controller.public_key, nonce=bytes(range(3, 27))).hex(),
    "qm": QM,
    "qm_bytes": ipfs_qm_hash_to_32_bytes(QM),
    "qm_back": ipfs_32_bytes_to_qm_hash(ipfs_qm_hash_to_32_bytes(QM)),
    "web3_auth_sr25519": [usr, pwd],
}
# substrate-interface cannot export ED25519 backups; polkadot.js makes that one (backup.mjs).
backup_file = pathlib.Path(__file__).with_name("polkadotjs_backup.json")
out["backup"] = json.loads(backup_file.read_text()) if backup_file.exists() else None
out["backup_password"] = "correct horse"  # the password backup.mjs uses
pathlib.Path(__file__).with_name("old_stack.json").write_text(json.dumps(out, indent=1) + "\n")
print("written", controller.ss58_address)
