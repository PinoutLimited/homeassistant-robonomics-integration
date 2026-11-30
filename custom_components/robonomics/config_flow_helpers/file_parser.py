import base64
import hashlib
import json
import logging

from nacl.exceptions import CryptoError
from nacl.secret import SecretBox
from robonomicsinterface import Keypair

from homeassistant.core import HomeAssistant
from homeassistant.components.file_upload import process_uploaded_file

from ..const import (
    CONF_ADMIN_SEED,
    CONF_IPFS_GATEWAY,
    CONF_IPFS_GATEWAY_AUTH,
    CONF_IPFS_GATEWAY_PORT,
    CONF_PINATA_PUB,
    CONF_PINATA_SECRET,
    CONF_SENDING_TIMEOUT,
    CONF_SUB_OWNER_ADDRESS,
    CONF_CONTROLLER_TYPE,
    CONF_NETWORK
)
from ..exceptions import (
    InvalidConfigPassword,
    InvalidConfigFormat,
)

_LOGGER = logging.getLogger(__name__)

class ConfigFileParser:
    def __init__(self, hass: HomeAssistant, config_file_id: str, password: str) -> None:
        self.hass: HomeAssistant = hass
        self.file_id: str = config_file_id
        self.password: str = password
        self.config: dict = {}

    async def parse(self) -> dict:
        """Parse the uploaded configuration file, decrypt sensitive data, and populate the configuration dictionary.

        Returns:
            dict: The parsed and processed configuration data.

        Raises:
            InvalidConfigFormat: If the file data is not in the expected format.
            InvalidConfigPassword: If the decryption of sensitive data fails.

        """
        file_data = await self.hass.async_add_executor_job(self._load_file_data)
        if not file_data:
            raise InvalidConfigFormat
        if "controller" in file_data and "owner" in file_data:
            if file_data["controller"]["private"]:
                if not self._decrypt_controller(file_data["controller"]["private"]):
                    raise InvalidConfigPassword
            self.config[CONF_SUB_OWNER_ADDRESS] = file_data["owner"]
        elif "encoded" in file_data:
            if not self._decrypt_controller(file_data):
                raise InvalidConfigPassword
            return self.config
        self._fill_gateways_fields(file_data)
        self.config[CONF_SENDING_TIMEOUT] = int(file_data["datalog"]["interval"]) if file_data["datalog"]["interval"] else 10
        self.config[CONF_NETWORK] = file_data["network"] if file_data["network"] else "polkadot"
        _LOGGER.debug(f"Config: {self.config}")
        return self.config


    def _load_file_data(self) -> dict | None:
        with process_uploaded_file(self.hass, self.file_id) as f:
            config_file_data = f.read_text(encoding="utf-8")
        try:
            return json.loads(config_file_data)
        except Exception as e:
            _LOGGER.error(f"Exception in parsing config file: {e}")

    def _decrypt_controller(self, controller_encrypted: dict | str) -> bool:
        """Decrypt controller info from config file. Fill CONF_ADMIN_SEED and CONF_CONTROLLER_TYPE fields in self.config."""

        if isinstance(controller_encrypted, str):
            controller_encrypted = json.loads(controller_encrypted)
        try:
            seed = _open_ed25519_backup(controller_encrypted, self.password)
        except CryptoError:
            return False
        self.config[CONF_ADMIN_SEED] = f"0x{seed.hex()}"
        self.config[CONF_CONTROLLER_TYPE] = "ed25519"
        return True

    def _fill_gateways_fields(self, file_data: dict) -> None:
        """Fill IPFS and Pinata fields in self.config."""
        if file_data["pinata"]["public"] and file_data["pinata"]["private"]:
            self.config[CONF_PINATA_PUB] = file_data["pinata"]["public"]
            self.config[CONF_PINATA_SECRET] = file_data["pinata"]["private"]
        if file_data["ipfs"]["url"]:
            self.config[CONF_IPFS_GATEWAY] = file_data["ipfs"]["url"]
        self.config[CONF_IPFS_GATEWAY_PORT] = file_data["ipfs"]["port"] if file_data["ipfs"]["port"] else 443
        self.config[CONF_IPFS_GATEWAY_AUTH] = True


# A polkadot.js keyring backup, version 3: scrypt(password) opens a NaCl SecretBox holding
# PKCS8(secret, public key). robonomics-interface reads these files only from 3.1 on, and the
# Report Service integration pins 3.0, so ED25519 backups are opened here.
_SALT = 32
_SCRYPT_HEADER = _SALT + 12
_NONCE = 24
_SCRYPT_SETTINGS = {(1 << 13, 10, 8), (1 << 14, 5, 8), (1 << 15, 3, 8), (1 << 15, 1, 8), (1 << 16, 2, 8), (1 << 17, 1, 8)}
_PKCS8_HEADER = bytes([48, 83, 2, 1, 1, 48, 5, 6, 3, 43, 101, 112, 4, 34, 4, 32])
_PKCS8_DIVIDER = bytes([161, 35, 3, 33, 0])


def _open_ed25519_backup(document: dict, password: str) -> bytes:
    """The 32-byte ED25519 seed of a polkadot.js backup; CryptoError if it does not open."""
    encoding = document.get("encoding", {})
    if encoding.get("version") != "3" or encoding.get("content", [None, None])[:2] != ["pkcs8", "ed25519"]:
        raise InvalidConfigFormat
    if encoding.get("type") != ["scrypt", "xsalsa20-poly1305"]:
        raise InvalidConfigFormat
    encoded = document["encoded"]
    body = bytes.fromhex(encoded[2:]) if encoded.startswith("0x") else base64.b64decode(encoded)
    n, p, r = (int.from_bytes(body[_SALT + 4 * i : _SALT + 4 * i + 4], "little") for i in range(3))
    if (n, p, r) not in _SCRYPT_SETTINGS:
        raise InvalidConfigFormat
    key = hashlib.scrypt(password.encode(), salt=body[:_SALT], n=n, r=r, p=p, maxmem=1 << 28, dklen=32)
    pkcs8 = SecretBox(key).decrypt(body[_SCRYPT_HEADER + _NONCE :], body[_SCRYPT_HEADER : _SCRYPT_HEADER + _NONCE])
    secret_end = len(_PKCS8_HEADER) + 64
    if pkcs8[: len(_PKCS8_HEADER)] != _PKCS8_HEADER or pkcs8[secret_end : secret_end + len(_PKCS8_DIVIDER)] != _PKCS8_DIVIDER:
        raise InvalidConfigFormat
    seed = pkcs8[len(_PKCS8_HEADER) : len(_PKCS8_HEADER) + 32]
    if Keypair.from_seed(bytes(seed)).public_key != Keypair.from_address(document["address"]).public_key:
        raise InvalidConfigFormat
    return bytes(seed)
