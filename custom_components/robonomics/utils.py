import asyncio
import functools
import json
import logging
import os
import random
import shutil
import socket
import string
import tempfile
import time
import typing as tp

import aioipfs
from robonomicsinterface import Keypair

from homeassistant.components.persistent_notification import DOMAIN as NOTIFY_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.json import JSONEncoder
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
VERSION_STORAGE = 6
SERVICE_PERSISTENT_NOTIFICATION = "create"


async def create_notification(
    hass: HomeAssistant, service_data: dict[str, str], notification_id: str = ""
) -> None:
    """Create HomeAssistant notification.

    :param hass: HomeAssistant instance
    :param service_data: Message for notification
    """
    service_data["notification_id"] = f"{DOMAIN}/notification_id"
    await hass.services.async_call(
        domain=NOTIFY_DOMAIN,
        service=SERVICE_PERSISTENT_NOTIFICATION,
        service_data=service_data,
    )


def encrypt_message(
    message: tp.Union[bytes, str], sender_keypair: Keypair, recipient_public_key: bytes
) -> str:
    """Encrypt message with sender private key and recipient public key

    :param message: Message to encrypt
    :param sender_keypair: Sender account Keypair
    :param recipient_public_key: Recipient public key

    :return: encrypted message, 0x hex of a NaCl box with a fresh random nonce in front
    """

    return f"0x{sender_keypair.encrypt_message(message, recipient_public_key).hex()}"


def check_if_address_is_ed(address: str) -> bool:
    """An SR25519 public key is usually not a valid ED25519 point, so a box to it fails."""
    try:
        recipient = Keypair.from_address(address)
        Keypair.from_mnemonic(Keypair.generate_mnemonic()).encrypt_message("test", recipient.public_key)
        return True
    except Exception:
        _LOGGER.warning(f"Address {address} is not ED25519 type")
        return False


def decrypt_message(
    encrypted_message: str, sender_public_key: bytes, recipient_keypair: Keypair
) -> bytes:
    """Decrypt message with recipient private key and sender public key

    :param encrypted_message: Message to decrypt, hex with or without 0x
    :param sender_public_key: Sender public key
    :param recipient_keypair: Recipient account keypair

    :return: Decrypted message
    """

    return recipient_keypair.decrypt_message(
        bytes.fromhex(encrypted_message.removeprefix("0x")), sender_public_key
    )


def encrypt_for_devices(data: tp.Union[str, dict, bytes], sender_kp: Keypair, devices: tp.List[str]) -> str:
    """Encrypt data for random generated private key, then encrypt this key for device from the list.

    :param data: Data to encrypt
    :param sender_kp: ED25519 account keypair that encrypts the data
    :param devices: List of ss58 ED25519 addresses

    :return: JSON string consists of encrypted data and a key encrypted for all accounts in the subscription
    """
    try:
        random_seed = Keypair.generate_mnemonic()
        random_kp = Keypair.from_mnemonic(random_seed)
        encrypted_keys = {}
        for device in devices:
            try:
                receiver = Keypair.from_address(device)
                encrypted_keys[device] = encrypt_message(random_seed, sender_kp, receiver.public_key)
            except Exception as e:
                _LOGGER.warning(
                    f"Faild to encrypt key for: {device} with error: {e}. Check your RWS devices, you may have SR25519 address in devices."
                )
        payload = data if isinstance(data, bytes) else str(data)
        encrypted_keys["data"] = encrypt_message(payload, sender_kp, random_kp.public_key)
        return json.dumps(encrypted_keys)
    except Exception as e:
        _LOGGER.error(f"Exception in encrypt for devices: {e}")


def decrypt_message_devices(
    data: str | dict, sender_public_key: bytes, recipient_keypair: Keypair
) -> str:
    """Decrypt message that was encrypted fo devices.

    :param data: Ancrypted data
    :param sender_public_key: Sender address
    :param recipient_keypair: Recepient account keypair

    :return: Decrypted message
    """
    try:
        _LOGGER.debug(f"Start decrypt for device {recipient_keypair.address}")
        data_json = json.loads(data) if isinstance(data, str) else data
        if recipient_keypair.address not in data_json:
            _LOGGER.error("Error in decrypt for devices: account is not in devices")
            return None
        decrypted_seed = decrypt_message(
            data_json[recipient_keypair.address], sender_public_key, recipient_keypair
        ).decode("utf-8")
        data_keypair = Keypair.from_mnemonic(decrypted_seed)
        return decrypt_message(data_json["data"], sender_public_key, data_keypair).decode("utf-8")
    except Exception as e:
        _LOGGER.error(f"Exception in decrypt for devices: {e}")


_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    return "1" * (len(data) - len(data.lstrip(b"\0"))) + out


def _b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        n = n * 58 + _B58.index(ch)
    body = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return b"\0" * (len(text) - len(text.lstrip("1"))) + body


def ipfs_32_bytes_to_qm_hash(string_32_bytes: str) -> str:
    """0x + 32 bytes (a sha2-256 digest without its multihash prefix) to an IPFS Qm... hash."""
    return _b58encode(b"\x12 " + bytes.fromhex(string_32_bytes.removeprefix("0x")))


def ipfs_qm_hash_to_32_bytes(ipfs_qm: str) -> str:
    """IPFS Qm... hash to 0x + the 32-byte digest, as Launch and DigitalTwin store it."""
    return f"0x{_b58decode(ipfs_qm)[2:].hex()}"


def web_3_auth(keypair: Keypair) -> tp.Tuple[str, str]:
    """Basic-auth pair for a Web3-auth IPFS gateway: sub-<address> and a signature of it."""
    return f"sub-{keypair.address}", f"0x{keypair.sign(keypair.address).hex()}"


def generate_password(length: int = 10) -> str:
    """Generate random string with the given length.

    :param lenght: Password length

    :return: Generated password
    """

    letters = string.ascii_letters + string.digits
    return "".join(random.choice(letters) for i in range(length))


def to_thread(func: tp.Callable) -> tp.Coroutine:
    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        return await asyncio.to_thread(func, *args, **kwargs)

    return wrapper


async def get_hash(filename: str) -> str | None:
    """Get file's IPFS hash.

    :param filename: Path to the backup file

    :return: Hash of the file or None
    """

    try:
        async with aioipfs.AsyncIPFS() as client:
            async for added in client.add([filename], pin=False):
                ipfs_hash_local = added["Hash"]
    except Exception as e:
        _LOGGER.error(f"Exception in get_hash with local node: {e}")
        ipfs_hash_local = None
    return ipfs_hash_local


def _get_store_for_key(hass: HomeAssistant, key: str):
    """Create a Store object for the key."""
    return Store(
        hass,
        VERSION_STORAGE,
        f"robonomics.{key}",
        encoder=JSONEncoder,
        atomic_writes=True,
    )


async def async_load_from_store(hass, key):
    """Load the retained data from store and return de-serialized data."""
    return await _get_store_for_key(hass, key).async_load() or {}


async def async_remove_store(hass: HomeAssistant, key: str):
    """Remove data from store for given key"""
    await _get_store_for_key(hass, key).async_remove()


async def async_save_to_store(hass, key, data) -> bool:
    """Generate dynamic data to store and save it to the filesystem.

    The data is only written if the content on the disk has changed
    by reading the existing content and comparing it.

    If the data has changed this will generate two executor jobs

    If the data has not changed this will generate one executor job
    """
    current = await async_load_from_store(hass, key)
    if current is None or current != data:
        await _get_store_for_key(hass, key).async_save(data)
        return
    _LOGGER.debug(f"Content in .storage/robonomics.{key} was't changed")


async def add_or_change_store(
    hass: HomeAssistant, store_key: str, data_key: str, data_value: str
) -> None:
    current_data = await async_load_from_store(hass, store_key)
    if current_data is None:
        current_data = {}
    current_data[data_key] = data_value
    await async_save_to_store(hass, store_key, current_data)


async def remove_from_store(hass: HomeAssistant, store_key: str, data_key: str) -> None:
    current_data = await async_load_from_store(hass, store_key)
    if current_data is not None:
        if current_data.pop(data_key, None):
            await async_save_to_store(hass, store_key, current_data)


async def async_post_request(
    hass: HomeAssistant, url: str, headers: dict, data: str
) -> tp.Optional[dict]:
    _LOGGER.debug(f"Request to {url} with data: {data}")
    websession = async_create_clientsession(hass)
    resp = await websession.post(url, headers=headers, data=data)
    if resp.status == 200:
        return await resp.json()
    else:
        _LOGGER.error(f"Post request faild with response {resp.status}")


def get_ip_address():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 1))
        ip_address = s.getsockname()[0]
        return ip_address
    except socket.error:
        return None


def verify_sign(signature: str, address: str) -> bool:
    try:
        if signature.startswith("0x"):
            signature = signature[2:]
        signature_bytes = bytes.fromhex(signature)
        return Keypair.from_address(address).verify(address, signature_bytes)
    except Exception as e:
        _LOGGER.error(f"Exception during signature verification: {e}")


def format_libp2p_node_multiaddress(peer_id: str) -> tp.Optional[str]:
    """Format libp2p node local multiaddress from ip and peer id.

    :param peer_id: Peer id of the libp2p node.

    :return: Formatted multiaddress or None.
    """

    ip_address = get_ip_address()
    _LOGGER.debug(f"IP address {ip_address}")
    if (ip_address is not None) and (peer_id):
        multiaddress = f"/ip4/{ip_address}/tcp/9999/ws/p2p/{peer_id}"
        return multiaddress

async def async_listdir(hass: HomeAssistant, path: str) -> tp.List[str]:
    """List directory content."""
    return await hass.async_add_executor_job(os.listdir, path)

async def async_remove_file(hass: HomeAssistant, path: str) -> None:
    """Remove file."""
    return await hass.async_add_executor_job(os.remove, path)

class FileSystemUtils:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._temp_dir = tempfile.gettempdir()

    async def write_data_to_temp_file(
        self, data: str | bytes, config: bool = False, filename: str | None = None
    ) -> str:
        """Create file and store data in it.

        :param data: data, which to be written to the file
        :param config: is file fo config (True) or for telemetry (False)
        :param filename: Name of the file if not config or z2m backup

        :return: path to created file
        """
        return await self.hass.async_add_executor_job(self._write_data_to_temp_file, data, config, filename)

    async def read_file_data(self, filename: str, keys: str = "r") -> str | bytes:
        """Read data from a file asynchronously.

        :param filename: The name of the file to read.
        :param keys: The mode in which the file is opened (default is "r").

        :return: The content of the file as a string or bytes.
        """
        return await self.hass.async_add_executor_job(self._read_file_data, filename, keys)

    async def write_file_data(self, filename: str, data: str | bytes, keys: str = "w") -> None:
        await self.hass.async_add_executor_job(self._write_file_data, filename, data, keys)

    def get_path_in_temp_dir(self, filename: str | None = None) -> str:
        if filename is not None:
            final_path = f"{self._temp_dir}/{filename}"
        else:
            final_path = self._temp_dir
        return final_path

    async def path_is_dir(self, path: str) -> bool:
        return await self.hass.async_add_executor_job(self._path_is_dir, path)

    async def delete_temp_dir(self, dirpath: str) -> None:
        """Delete temporary directory.

        :param dirpath: the path to the directory
        """
        return await self.hass.async_add_executor_job(self._delete_temp_dir, dirpath)

    async def delete_temp_file(self, filename: str) -> None:
        """Delete temporary file.

        :param filename: the name of the file to delete
        """
        return await self.hass.async_add_executor_job(self._delete_temp_file, filename)

    def _delete_temp_file(self, filename: str) -> None:
        if os.path.exists(filename):
            os.remove(filename)
            _LOGGER.debug(f"Temp file {filename} was removed")

    def _delete_temp_dir(self, dirpath: str) -> None:
        if os.path.exists(dirpath) and os.path.isdir(dirpath):
            shutil.rmtree(dirpath)

    def _path_is_dir(self, path: str) -> bool:
        return os.path.isdir(path)

    def _write_file_data(self, filename: str, data: str | bytes, keys: str = "w") -> None:
        with open(filename, keys) as f:
            data = f.write(data)

    def _read_file_data(self, filename: str, keys: str = "r") -> str | bytes:
        with open(filename, keys) as f:
            data = f.read()
        return data

    def _write_data_to_temp_file(
        self, data: str | bytes, config: bool = False, filename: str | None = None
    ) -> str:
        dirname = tempfile.gettempdir()
        if filename is not None:
            filepath = f"{dirname}/{filename}"
            if isinstance(data, str):
                with open(filepath, "w") as f:
                    f.write(data)
            else:
                with open(filepath, "wb") as f:
                    f.write(data)
        else:
            if isinstance(data, str):
                if config:
                    filepath = f"{dirname}/config_encrypted-{time.time()}"
                else:
                    filepath = f"{dirname}/data-{time.time()}"
                with open(filepath, "w") as f:
                    f.write(data)
            else:
                filepath = f"{dirname}/z2m-backup.zip"
                with open(filepath, "wb") as f:
                    f.write(data)
        return filepath