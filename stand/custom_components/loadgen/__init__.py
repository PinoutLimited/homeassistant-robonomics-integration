"""Stand only: COUNT registered sensors on DEVICES devices (about the size of the office HA),
RATE state changes per second, and the event loop lag: a 100 ms timer logs how late it fires.
Set up from a config entry (seeded into .storage), so the sensors have devices."""
import asyncio
import logging
import time

DOMAIN = "loadgen"
_LOGGER = logging.getLogger(__name__)


async def async_setup(hass, config):
    return True


async def async_setup_entry(hass, entry):
    hass.data[DOMAIN] = {"count": 440, "devices": 100, "rate": 2.0}
    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])

    async def lag():
        samples, window = [], time.monotonic()
        while True:
            t = time.monotonic()
            await asyncio.sleep(0.1)
            samples.append((time.monotonic() - t - 0.1) * 1000)
            if time.monotonic() - window >= 10:
                s = sorted(samples)
                _LOGGER.warning("LOOPLAG p50=%.1fms p99=%.1fms max=%.1fms n=%d", s[len(s) // 2], s[int(len(s) * 0.99)], s[-1], len(s))
                samples, window = [], time.monotonic()

    entry.async_create_background_task(hass, lag(), "loadgen lag")
    return True
