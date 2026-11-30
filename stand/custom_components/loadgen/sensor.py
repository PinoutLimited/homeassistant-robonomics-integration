import asyncio
import random

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.device_registry import DeviceInfo

DOMAIN = "loadgen"


class LoadSensor(SensorEntity):
    _attr_should_poll = False
    _attr_native_unit_of_measurement = "ppm"
    _attr_has_entity_name = True

    def __init__(self, i: int, devices: int) -> None:
        d = i % devices
        self._attr_unique_id = f"loadgen_{i:03d}"
        self._attr_name = f"Load sensor {i:03d} in the stand room"
        self._attr_native_value = 0
        self._attr_extra_state_attributes = {"note": "x" * 300, "source": "loadgen", "index": i}
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, f"dev{d:03d}")}, name=f"Stand device {d:03d}",
                                            manufacturer="Stand", model="Loadgen", suggested_area="Stand room")


async def async_setup_entry(hass, entry, async_add_entities):
    conf = hass.data[DOMAIN]
    sensors = [LoadSensor(i, conf["devices"]) for i in range(conf["count"])]
    async_add_entities(sensors)

    async def churn():
        while True:
            await asyncio.sleep(1 / conf["rate"])
            s = random.choice(sensors)
            s._attr_native_value = random.randint(0, 999)
            s.async_write_ha_state()

    entry.async_create_background_task(hass, churn(), "loadgen churn")
