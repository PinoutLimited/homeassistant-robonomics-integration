from homeassistant import config_entries

DOMAIN = "loadgen"


class LoadgenFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """The stand seeds the entry into .storage; this exists so HA can load it."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        return self.async_create_entry(title="loadgen", data={})
