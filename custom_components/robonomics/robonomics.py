"""This module contain methods to communicate with Robonomics blockchain"""

from __future__ import annotations

from ast import literal_eval
import asyncio
import json
import logging
import typing as tp

from robonomicsinterface import (
    Keypair,
    RobonomicsClient,
    RobonomicsError,
    TransactionError,
    TransportError,
)
from robonomicsinterface.extrinsic import Event, decode_events

from homeassistant.core import HomeAssistant
from homeassistant.util.ssl import client_context

from .const import (
    CONF_ADMIN_SEED,
    CONF_KUSAMA,
    CONFIG_PREFIX,
    DAPP_HASH_DATALOG_ADDRESS,
    DOMAIN,
    HANDLE_IPFS_REQUEST,
    IPFS_CONFIG_PATH,
    LAUNCH_REGISTRATION_COMMAND,
    MEDIA_ACC,
    ROBONOMICS,
    ROBONOMICS_WSS_KUSAMA,
    ROBONOMICS_WSS_POLKADOT,
    RWS_DAYS_LEFT_NOTIFY,
    SUBSCRIPTION_LEFT_DAYS,
    TELEMETRY_SENDER,
    TWIN_ID,
    ZERO_ACC,
)
from .ipfs import (
    get_ipfs_data,
    pin_file_to_local_node_by_hash,
    read_ipfs_local_file,
)
from .manage_users import UserManager
from .utils import (
    check_if_address_is_ed,
    create_notification,
    decrypt_message,
    decrypt_message_devices,
    encrypt_for_devices,
    encrypt_message,
    ipfs_32_bytes_to_qm_hash,
    ipfs_qm_hash_to_32_bytes,
)
from .ipfs_helpers.utils import IPFSLocalUtils

_LOGGER = logging.getLogger(__name__)

RESUBSCRIBE_DELAY_S = 5
# After a long disconnect, catch up on at most this many finalized blocks (~30 min at 6 s).
MAX_CATCHUP_BLOCKS = 300


async def get_or_create_twin_id(hass: HomeAssistant) -> None:
    """Try to get current twin id from local storage, datalogs or twin list in blockchain.
    If no existing twin id, create new one.

    :param hass: HomeAssistant instance
    """
    robonomics: Robonomics = hass.data[DOMAIN][ROBONOMICS]
    try:
        config_name, _ = await IPFSLocalUtils(hass).get_last_file_hash(IPFS_CONFIG_PATH, CONFIG_PREFIX)
        current_config = await read_ipfs_local_file(hass, config_name, IPFS_CONFIG_PATH)
        _LOGGER.debug(f"Current twin id is {current_config['twin_id']}")
        hass.data[DOMAIN][TWIN_ID] = current_config["twin_id"]
        return
    except Exception as e:
        _LOGGER.debug(f"Can't load config: {e}")
    last_telemetry_hash = await robonomics.get_last_telemetry_hash()
    if last_telemetry_hash is None:
        await _create_twin(hass, robonomics)
        return
    hass.data[DOMAIN][HANDLE_IPFS_REQUEST] = True
    res = await get_ipfs_data(hass, last_telemetry_hash, number_of_requests=1)
    if res is not None:
        try:
            _LOGGER.debug("Start getting info about telemetry")
            controller = robonomics.controller_keypair
            decrypted_json = json.loads(decrypt_message_devices(res, controller.public_key, controller))
            if int(decrypted_json["twin_id"]) != -1:
                _LOGGER.debug(f"Restored twin id is {decrypted_json['twin_id']}")
                hass.data[DOMAIN][TWIN_ID] = decrypted_json["twin_id"]
            else:
                _LOGGER.debug(f"Restored twin id is incorrect: {decrypted_json['twin_id']}")
        except Exception as e:
            _LOGGER.debug(f"Can't decrypt last telemetry: {e}")
    if TWIN_ID in hass.data[DOMAIN]:
        _LOGGER.debug(f"Got twin id from telemetry: {hass.data[DOMAIN][TWIN_ID]}")
        return
    try:
        _LOGGER.debug("Start looking for the last digital twin belonging to controller")
        twin_id = await robonomics.get_last_digital_twin()
        if twin_id is not None:
            _LOGGER.debug(f"Last twin id is {twin_id}")
            hass.data[DOMAIN][TWIN_ID] = twin_id
        else:
            await _create_twin(hass, robonomics)
    except Exception as e:
        _LOGGER.debug(f"Exception in configure digital twin: {e}")


async def _create_twin(hass: HomeAssistant, robonomics: Robonomics) -> None:
    _LOGGER.debug("Start creating new digital twin")
    new_twin_id = await robonomics.create_digital_twin()
    if new_twin_id != -1:
        hass.data[DOMAIN][TWIN_ID] = new_twin_id
        _LOGGER.debug(f"New twin id is {new_twin_id}")
    else:
        _LOGGER.debug("Twin id was not created")


async def _run_launch_command(
    hass: HomeAssistant, encrypted_command: str, sender_address: str
) -> None:
    """Function to unwrap launch command and call Home Assistant service for device

    :param hass: Home Assistant instance
    :param encrypted_command: command from IPFS
    :param sender_address: launch's user address
    """

    if encrypted_command is None:
        _LOGGER.error("Can't get command")
        return
    _LOGGER.debug(f"Got from launch: {encrypted_command}")
    if "platform" in encrypted_command:
        _LOGGER.warning(f"Rejected plaintext launch command from {sender_address}")
        return
    controller = hass.data[DOMAIN][ROBONOMICS].controller_keypair
    try:
        decrypted = decrypt_message(
            encrypted_command, Keypair.from_address(sender_address).public_key, controller
        ).decode("utf-8")
    except Exception as e:
        _LOGGER.error(f"Exception in decrypt command: {e}")
        return
    _LOGGER.debug(f"Decrypted command: {decrypted}")
    try:
        message = json.loads(decrypted)
    except json.JSONDecodeError:
        message = literal_eval(decrypted)
    try:
        # domain="light", service="turn_on", service_data={"rgb_color": [30, 30, 230]}
        # target={"entity_id": "light.shapes_9275"}
        message_entity_id = message["params"]["entity_id"]
        params = message["params"].copy()
        del params["entity_id"]
        await hass.services.async_call(
            domain=message["platform"],
            service=message["name"],
            service_data=params or None,
            target={"entity_id": message_entity_id},
        )
    except Exception as e:
        _LOGGER.error(f"Exception in sending command: {e}")


class Robonomics:
    """Represents methods to interact with Robonomics parachain"""

    def __init__(
        self,
        hass: HomeAssistant,
        sub_owner_address: str,
        controller_seed: str,
        controller_type: tp.Any,
        network: str,
    ) -> None:
        if controller_type not in (None, "ed25519", 0):
            _LOGGER.warning(f"Controller key type {controller_type} is not supported, using ED25519")
        if network == CONF_KUSAMA:
            # Robonomics on Kusama is legacy and shutting down; the library refuses it unless
            # the genesis check is turned off.
            _LOGGER.warning("Robonomics on Kusama is legacy and shutting down: switch to Polkadot")
            self.client = RobonomicsClient(ROBONOMICS_WSS_KUSAMA, genesis_hash=None, ssl=client_context())
        else:
            self.client = RobonomicsClient(ROBONOMICS_WSS_POLKADOT, ssl=client_context())
        self.hass: HomeAssistant = hass
        self.sub_owner_address: str = sub_owner_address
        self.controller_keypair: Keypair = Keypair.from_secret(controller_seed)
        self.controller_address: str = self.controller_keypair.address
        self.sending_states: bool = False
        self.on_queue: int = 0
        self.devices_list: list[str] = []
        self._events_task: asyncio.Task | None = None
        self._last_block: int | None = None

    async def close(self) -> None:
        await self.unsubscribe()
        await self.client.close()

    def encrypt_for_devices(self, data: str | dict | bytes, devices: list[str] | None = None) -> str:
        devices = list(self.devices_list if devices is None else devices)
        if self.controller_address not in devices:
            devices.append(self.controller_address)
        return encrypt_for_devices(data, self.controller_keypair, devices)

    def decrypt_message_for_devices(self, data: str, sender_address: str | None = None) -> str:
        sender = Keypair.from_address(sender_address or self.controller_address)
        return decrypt_message_devices(data, sender.public_key, self.controller_keypair)

    def encrypt_message(self, data: str, recepient_address: str | None = None) -> str:
        recipient = Keypair.from_address(recepient_address or self.controller_address)
        return encrypt_message(data, self.controller_keypair, recipient.public_key)

    def decrypt_message(self, encrypted_data: str, sender_address: str | None = None) -> str:
        sender = Keypair.from_address(sender_address or self.controller_address)
        return decrypt_message(encrypted_data, sender.public_key, self.controller_keypair).decode()

    async def _handle_launch(self, sender: str, param: str) -> None:
        """Handle a command from launch transaction

        :param sender: Address that sent the launch
        :param param: The launch parameter, an H256 (IPFS hash without its prefix)
        """

        _LOGGER.debug("Start handle launch")
        if param == LAUNCH_REGISTRATION_COMMAND:
            _LOGGER.debug(f"Got registration request from {sender}")
            if check_if_address_is_ed(sender):
                await UserManager(self.hass).create_user(sender)
            return
        self.hass.data[DOMAIN][HANDLE_IPFS_REQUEST] = True
        try:
            ipfs_hash = ipfs_32_bytes_to_qm_hash(param)
            result = await get_ipfs_data(self.hass, ipfs_hash)
            _LOGGER.debug(f"Result: {result}")
            try:
                json_result = json.loads(result)
            except json.decoder.JSONDecodeError:
                json_result = json.loads(self.decrypt_message(result, sender))
            if "password" in json_result:
                _LOGGER.debug(f"Got registration command with password from {sender}")
                if check_if_address_is_ed(sender):
                    await UserManager(self.hass).create_user(sender, json_result["password"])
            elif "platform" in json_result:
                _LOGGER.debug(f"Got call service command {json_result}")
                await _run_launch_command(self.hass, result, sender)
            _LOGGER.debug("Start getting states because of new launch")
            await self.hass.data[DOMAIN][TELEMETRY_SENDER].send()
        except Exception as e:
            _LOGGER.error(f"Exception in launch handler command: {e}")

    async def check_subscription_left_days(self) -> None:
        """Check subscription status and send notification."""
        try:
            ledger = await self.client.rws.ledger(self.sub_owner_address)
        except RobonomicsError as e:
            _LOGGER.error(f"Exception in requesting subscription left days: {e}")
            return
        if ledger is not None and ledger.kind == "Lifetime":
            self.hass.data[DOMAIN][SUBSCRIPTION_LEFT_DAYS] = 100000
            _LOGGER.debug("Subscription is endless")
            return
        days_left = int(ledger.days_left() or 0) if ledger is not None and ledger.is_active() else 0
        _LOGGER.debug(f"Left {days_left} days of subscription")
        self.hass.data[DOMAIN][SUBSCRIPTION_LEFT_DAYS] = days_left
        if days_left == 0:
            await create_notification(self.hass, {
                "message": "Your subscription has ended. You can renew it in [Robonomics DApp](https://robonomics.app/#/rws-buy).",
                "title": "Robonomics Subscription Expires",
            })
        elif days_left <= RWS_DAYS_LEFT_NOTIFY:
            await create_notification(self.hass, {
                "message": f"""Your subscription will end soon. You can use it for another {days_left} days,
                                after that it should be renewed. You can do it in [Robonomics DApp](https://robonomics.app/#/rws-buy).""",
                "title": "Robonomics Subscription Expires",
            })

    async def get_last_telemetry_hash(self) -> str | None:
        """Getting the last hash with telemetry from Datalog.

        :return: Last IPFS hash if success, None otherwise
        """

        try:
            item = await self.client.datalog.latest(self.controller_address)
        except RobonomicsError as e:
            _LOGGER.debug(f"Exception in getting last telemetry hash: {e}")
            return None
        _LOGGER.debug(f"Got last hash from datalog: {item}")
        if item is None or item.text is None or not item.text.startswith("Qm"):
            return None
        return item.text

    async def _send_via_subscription(self, pallet: str, function: str, args: dict) -> tp.Any:
        call = await self.client.compose_call(pallet, function, args)
        return await self.client.rws.call(self.controller_keypair, self.sub_owner_address, call)

    async def create_digital_twin(self) -> int:
        """
        Create new digital twin

        :return: Number of created twin or -1 if failed
        """

        try:
            result = await self._send_via_subscription("DigitalTwin", "create", {})
        except RobonomicsError as e:
            _LOGGER.error(f"Exception in creating digital twin: {e}")
            return -1
        event = result.find("DigitalTwin", "NewDigitalTwin")
        if event is None:
            _LOGGER.error(f"Digital twin was not created, events: {result.events}")
            return -1
        twin_id = int(event.attributes[1])
        _LOGGER.debug(f"Digital twin number {twin_id} was created in block {result.block_hash}")
        return twin_id

    async def get_identity_display_name(self, address: str) -> str | None:
        identity = await self.client.query("Identity", "IdentityOf", address)
        if isinstance(identity, (list, tuple)):  # newer runtimes store (Registration, username)
            identity = identity[0]
        if identity is not None:
            display = identity["info"]["display"]
            key = list(display.keys())[0]
            return display[key]
        return None

    async def get_backup_hash(self, twin_number: int) -> str | None:
        """Get hash for backup file from Datalog.

        :param twin_number: Twin number where hash for backup file stores

        :return: Hash for backup file if success, None otherwise
        """

        try:
            for topic, source in await self._get_twin_info(twin_number) or []:
                if source == self.sub_owner_address:
                    backup_hash = ipfs_32_bytes_to_qm_hash(topic)
                    _LOGGER.debug(f"Backup hash is {backup_hash}")
                    return backup_hash
            _LOGGER.debug("No backup topic was found")
        except Exception as e:
            _LOGGER.error(f"Exception in getting backup hash: {e}")
        return None

    async def set_backup_topic(self, ipfs_hash: str, twin_number: int) -> None:
        """Create new topic in Digital Twin for updated backup."""
        try:
            await self.set_twin_topic_with_remove_old(ipfs_hash, twin_number, self.sub_owner_address)
        except Exception as e:
            _LOGGER.error(f"Exception in set backup topic {e}")

    async def remove_backup_topic(self, twin_number: int) -> None:
        """Remove backup topic in Digital Twin."""
        try:
            await self.remove_twin_topic_for_address(twin_number, self.sub_owner_address)
        except Exception as e:
            _LOGGER.error(f"Exception in remove backup topic {e}")

    async def set_config_topic(self, ipfs_hash: str, twin_number: int) -> None:
        """Create new topic in Digital Twin for updated config."""
        try:
            await self.set_twin_topic_with_remove_old(ipfs_hash, twin_number, self.controller_address)
        except Exception as e:
            _LOGGER.error(f"Exception in set config topic {e}")

    async def set_media_topic(self, ipfs_hash: str, twin_number: int) -> None:
        """Create new topic in Digital Twin for updated media folder."""
        try:
            await self.set_twin_topic_with_remove_old(ipfs_hash, twin_number, MEDIA_ACC)
        except Exception as e:
            _LOGGER.error(f"Exception in set media topic {e}")

    async def remove_twin_topic_for_address(self, twin_number: int, address: str) -> None:
        _LOGGER.debug(f"Start removing twin topic for address {address}")
        for topic, source in await self._get_twin_info(twin_number) or []:
            if source == address:
                await self._set_twin_topic(topic, twin_number, ZERO_ACC)
                return
        _LOGGER.debug(f"Twin topic for address {address} does not exist")

    async def set_twin_topic_with_remove_old(self, ipfs_hash: str, twin_number: int, address: str) -> None:
        _LOGGER.debug(f"Start setting new twin topic: {ipfs_hash} for address {address}")
        bytes_hash = ipfs_qm_hash_to_32_bytes(ipfs_hash)
        for topic, source in await self._get_twin_info(twin_number) or []:
            if source != address:
                continue
            if topic == bytes_hash:
                _LOGGER.debug(f"Topic for address {address} with this ipfs hash exists")
                return
            await self._set_twin_topic(topic, twin_number, ZERO_ACC)
        await self._set_twin_topic(bytes_hash, twin_number, address)

    async def _get_twin_info(self, twin_number: int) -> list[tuple[str, str]] | None:
        return await self.client.query("DigitalTwin", "DigitalTwin", twin_number)

    async def _set_twin_topic(self, bytes_hash: str, twin_number: int, address: str) -> None:
        try:
            await self._send_via_subscription(
                "DigitalTwin", "set_source", {"id": twin_number, "topic": bytes_hash, "source": address}
            )
            _LOGGER.debug(
                f"New topic {bytes_hash} was created for address {address if address != ZERO_ACC else 'zero address'}"
            )
        except RobonomicsError as e:
            _LOGGER.error(f"Exception in set new twin topic: {e}")

    async def pin_dapp_to_local_node(self) -> None:
        try:
            item = await self.client.datalog.latest(DAPP_HASH_DATALOG_ADDRESS)
        except RobonomicsError as e:
            _LOGGER.debug(f"Can't read DApp hash: {e}")
            return
        ipfs_hash = item.text if item is not None else None
        _LOGGER.debug(f"Got DApp IPFS hash: {ipfs_hash}")
        if ipfs_hash is not None:
            await pin_file_to_local_node_by_hash(self.hass, ipfs_hash)

    async def find_password(self, address: str) -> str | None:
        """Look for encrypted password in the datalog of the given account and decrypt it

        :param address: The address of the account

        :return: Decrypted password or None if password wasn't found
        """

        _LOGGER.debug(f"Start look for password for {address}")
        try:
            items = await self.client.datalog.items(address)
        except RobonomicsError as e:
            _LOGGER.debug(f"Can't read datalog of {address}: {e}")
            return None
        for item in reversed(items[-6:]):
            try:
                data = json.loads(item.text or "")
                if (
                    "admin" in data
                    and data["subscription"] == self.sub_owner_address
                    and data["ha"] == self.controller_address
                ):
                    return self.decrypt_message(data["admin"], address)
            except Exception:
                continue
        return None

    def is_subscription_alive(self) -> bool:
        return self._events_task is not None and not self._events_task.done()

    async def subscribe(self) -> None:
        """Follow finalized blocks and handle NewDevices, NewRecord and NewLaunch events"""
        if self.is_subscription_alive():
            return
        self._events_task = self.hass.async_create_background_task(
            self._follow_events(), "robonomics chain events"
        )

    async def unsubscribe(self) -> None:
        if self._events_task is not None:
            self._events_task.cancel()
            try:
                await self._events_task
            except asyncio.CancelledError:
                pass
            self._events_task = None

    async def resubscribe(self) -> None:
        """Close subscription and create new"""
        _LOGGER.debug("Restart subscription to Robonomics events")
        await self.unsubscribe()
        await self.subscribe()

    async def _follow_events(self) -> None:
        while True:
            try:
                subscription = await self.client.subscribe(
                    "chain_subscribeFinalizedHeads", [], "chain_unsubscribeFinalizedHeads"
                )
                try:
                    async for header in subscription:
                        await self._process_up_to(int(header["number"], 16))
                finally:
                    await subscription.close()
            except asyncio.CancelledError:
                raise
            except TransportError as e:
                _LOGGER.debug(f"Chain events subscription dropped, reconnecting: {e}")
            except Exception as e:
                _LOGGER.warning(f"Exception in chain events subscription: {e}")
            await asyncio.sleep(RESUBSCRIBE_DELAY_S)

    async def _process_up_to(self, number: int) -> None:
        # Finality can jump several blocks at once: read every block since the last one seen.
        start = number if self._last_block is None else self._last_block + 1
        if number - start >= MAX_CATCHUP_BLOCKS:
            _LOGGER.warning(f"Chain events of blocks {start}..{number - MAX_CATCHUP_BLOCKS} were skipped after a disconnect")
            start = number - MAX_CATCHUP_BLOCKS + 1
        for n in range(start, number + 1):
            block_hash = await self.client.chain.block_hash(n)
            records = await self.client.query("System", "Events", at=block_hash)
            for event in decode_events(records or []):
                self._dispatch(event)
            self._last_block = n

    def _dispatch(self, event: Event) -> None:
        try:
            if event.pallet == "Launch" and event.name == "NewLaunch":
                sender, robot, param = event.attributes
                if robot != self.controller_address:
                    return
                if sender in self.devices_list or sender == self.controller_address:
                    self.hass.async_create_task(self._handle_launch(sender, param))
                else:
                    _LOGGER.debug(f"Got launch from not linked device: {sender}")
            elif event.pallet == "Datalog" and event.name == "NewRecord":
                sender, timestamp, record = event.attributes
                if sender in self.devices_list:  # datalog to change password
                    self.hass.async_create_task(
                        UserManager(self.hass).create_or_update_user((sender, timestamp, record))
                    )
                elif sender == DAPP_HASH_DATALOG_ADDRESS:
                    self.hass.async_create_task(pin_file_to_local_node_by_hash(self.hass, record))
            elif event.pallet == "RWS" and event.name == "NewDevices":
                owner, devices = event.attributes
                if owner != self.sub_owner_address:
                    return
                self._update_devices_list(devices)
                self.hass.async_create_task(UserManager(self.hass).update_users(self.devices_list))
                _LOGGER.debug("Start getting states because of new devices")
                self.hass.async_create_task(self.hass.data[DOMAIN][TELEMETRY_SENDER].send())
        except Exception as e:
            _LOGGER.warning(f"Exception in chain event handler {event.pallet}.{event.name}: {e}")

    async def send_datalog(self, data: str) -> str | None:
        """Record datalog

        :param data: Data for Datalog record

        :return: Extrinsic hash
        """

        _LOGGER.debug("Start creating rws datalog")
        try:
            result = await self.client.datalog.record(
                self.controller_keypair, data, subscription_owner=self.sub_owner_address
            )
        except TransactionError as e:
            _LOGGER.warning(f"Datalog was not recorded: {e}")
            return None
        except RobonomicsError as e:
            _LOGGER.warning(f"Datalog sending exception: {e}")
            return None
        _LOGGER.debug(f"Datalog created with hash: {result.extrinsic_hash}")
        return result.extrinsic_hash

    async def send_datalog_states(self, data: str) -> str | None:
        """Record datalog from sub admin using subscription

        :param data: Data to record

        :return: Extrinsic hash
        """

        _LOGGER.debug(f"Send datalog states request, another datalog: {self.sending_states}")
        if self.sending_states:
            _LOGGER.debug("Another datalog is sending. Wait...")
            self.on_queue += 1
            on_queue = self.on_queue
            wait_count = 0
            while self.sending_states:
                await asyncio.sleep(5)
                if on_queue < self.on_queue:
                    _LOGGER.debug("Stop waiting to send datalog")
                    return None
                if wait_count > 12:
                    break
                wait_count += 1
            self.sending_states = True
            self.on_queue = 0
            await asyncio.sleep(10)
        else:
            self.sending_states = True
            self.on_queue = 0
        try:
            return await self.send_datalog(data)
        finally:
            self.sending_states = False

    def _update_devices_list(self, devices_list: list[str]) -> None:
        self.devices_list = [
            device for device in devices_list
            if device != self.controller_address and check_if_address_is_ed(device)
        ]
        _LOGGER.debug(f"New devices list: {self.devices_list}")

    async def get_devices_list(self) -> list[str]:
        """Return devices list for sub owner account

        :return: List of devices
        """

        _LOGGER.debug("Start getting devices list")
        try:
            devices = await self.client.rws.devices(self.sub_owner_address)
        except RobonomicsError as e:
            _LOGGER.error(f"Error while getting rws devices list: {e}")
            return self.devices_list
        _LOGGER.debug(f"Got devices list: {devices}")
        self._update_devices_list(devices)
        return self.devices_list

    async def get_last_digital_twin(self, account: str | None = None) -> int | None:
        """Find the last digital twin belonging to the given account

        :param account: Address of the account that own the Digital Twin

        :return: The last Twin id belonging to the account
        """
        account = account or self.controller_address
        try:
            twins = [
                keys[0]
                async for keys, owner in self.client.query_map("DigitalTwin", "Owner")
                if owner == account
            ]
        except RobonomicsError as e:
            _LOGGER.error(f"Exception in looking for the last digital twin: {e}")
            return None
        _LOGGER.debug(f"Digital twins belonging to {account}: {twins}")
        return max(twins) if twins else None
