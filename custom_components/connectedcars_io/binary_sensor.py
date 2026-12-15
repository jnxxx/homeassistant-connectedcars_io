"""Support for connectedcars.io / Min Volkswagen integration."""

from datetime import timedelta
import logging
import traceback

from homeassistant import config_entries, core
from homeassistant.components.binary_sensor import BinarySensorEntity

# ,  BinarySensorEntityDescription
from homeassistant.exceptions import PlatformNotReady

from .const import CONF_HEALTH_SENSITIVITY, DOMAIN

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=1)


async def async_setup_entry(
    hass: core.HomeAssistant,
    config_entry: config_entries.ConfigEntry,
    async_add_entities,
):
    """Set up the Connectedcars_io binary_sensor platform."""
    config = hass.data[DOMAIN][config_entry.entry_id]

    _connectedcarsclient = config["connectedcarsclient"]

    try:
        sensors = []
        data = await _connectedcarsclient.get_vehicle_instances()
        for vehicle in data:
            if "Ignition" in vehicle["has"]:
                sensors.append(
                    CcBinaryEntity(
                        vehicle, "Ignition", "", "moving", True, _connectedcarsclient
                    )
                )
            if "Health" in vehicle["has"]:
                sensors.append(
                    CcBinaryEntity(
                        vehicle,
                        "Health",
                        "",
                        "problem",
                        True,
                        _connectedcarsclient,
                        config[CONF_HEALTH_SENSITIVITY],
                    )
                )
            if "EVIsCharging" in vehicle["has"]:
                sensors.append(
                    CcBinaryEntity(
                        vehicle,
                        "Charging",
                        "",
                        "battery_charging",
                        True,
                        _connectedcarsclient,
                    )
                )
            if "MainPowerDisconnected" in vehicle["has"]:
                sensors.append(
                    CcBinaryEntity(
                        vehicle,
                        "PowerDisconnected",
                        "",
                        "problem",
                        False,
                        _connectedcarsclient,
                    )
                )
            for lampState in vehicle["lampStates"]:
                sensors.append(
                    CcBinaryEntity(
                        vehicle,
                        "Lamp",
                        lampState,
                        "problem",
                        False,
                        _connectedcarsclient,
                    )
                )
        async_add_entities(sensors)

    except Exception as err:
        _LOGGER.warning("Failed to add sensors: %s", err)
        _LOGGER.debug("%s", traceback.format_exc())
        raise PlatformNotReady from err


class CcBinaryEntity(BinarySensorEntity):
    """Representation of a BinaryEntity."""

    async def async_added_to_hass(self) -> None:
        """Fetch the first data in the background so setup does not wait."""
        await super().async_added_to_hass()
        self.platform.config_entry.async_create_background_task(
            self.hass,
            self.async_update_ha_state(True),
            f"connectedcars_io first update {self.entity_id}",
            eager_start=False,
        )

    def __init__(
        self,
        vehicle,
        itemName,
        subitemName,
        device_class,
        entity_registry_enabled_default,
        connectedcarsclient,
        sensitivity=None,
    ) -> None:
        """Initialize the sensor."""
        self._vehicle = vehicle
        self._itemName = itemName
        self._subitemName = subitemName
        # self._icon = "mdi:map"
        self._name = f"{self._vehicle['make']} {self._vehicle['model']} {self._itemName}{self._subitemName.capitalize()}"
        self._unique_id = f"{DOMAIN}-{self._vehicle['vin']}-{self._itemName}{self._subitemName.capitalize()}"
        self._device_class = device_class
        self._connectedcarsclient = connectedcarsclient
        self._sensitivity = sensitivity
        self._is_on = None
        self._entity_registry_enabled_default = entity_registry_enabled_default
        self._dict = {}
        self._updated = None
        _LOGGER.debug("Adding sensor: %s", self._unique_id)

    @property
    def device_info(self):
        """Device info."""
        return {
            "identifiers": {(DOMAIN, self._vehicle["vin"])},
            "name": f"{self._vehicle['make']} {self._vehicle['model']}",  # self._vehicle["name"],
            "manufacturer": self._vehicle["make"],
            "model": self._vehicle["name"]
            .removeprefix("VW")
            .removeprefix("Skoda")
            .removeprefix("Seat")
            .removeprefix("Audi")
            .strip(),
            "sw_version": self._vehicle["licensePlate"],
        }

    @property
    def name(self):
        """Return the name of the sensor."""
        return self._name

    @property
    def entity_registry_enabled_default(self):
        """Enabled by default."""
        return self._entity_registry_enabled_default

    # @property
    # def entity_description(self):
    #     _LOGGER.debug(f"entity_description")
    #     ret =   BinarySensorEntityDescription(key="desc_key", name="desc_name")
    #     return (ret)

    # @property
    # def icon(self):
    #     return self._icon

    @property
    def unique_id(self):
        """The unique id of the sensor."""
        return self._unique_id

    @property
    def is_on(self):
        """State."""
        return self._is_on

    @property
    def available(self):
        """Availability."""
        return self._is_on is not None

    @property
    def device_class(self):
        """Device class."""
        return self._device_class

    @property
    def extra_state_attributes(self):
        """Return state attributes."""
        attributes = {}
        if self._updated is not None:
            attributes["Updated"] = self._updated
        attributes.update(self._dict)
        return attributes

    async def async_update(self):
        """Update data."""
        previous_is_on = self._is_on
        self._is_on = None
        try:
            if self._itemName == "Ignition":
                self._is_on = (
                    str(
                        await self._connectedcarsclient.get_value(
                            self._vehicle["id"], ["ignition", "on"]
                        )
                    ).lower()
                    == "true"
                )
                self._updated = await self._connectedcarsclient.get_value(
                    self._vehicle["id"], ["ignition", "time"]
                )
            elif self._itemName == "Health":
                # self._is_on = (
                #     str(
                #         await self._connectedcarsclient.get_value(
                #             self._vehicle["id"], ["health", "ok"]
                #         )
                #     ).lower()
                #     != "true"
                # )
                self._dict["Leads"] = await self._connectedcarsclient.get_leads(
                    self._vehicle["id"]
                )
                self._is_on = self.evaluate_health()

            elif self._itemName == "Charging":
                self._is_on = (
                    str(
                        await self._connectedcarsclient.get_value(
                            self._vehicle["id"], ["isCharging"]
                        )
                    ).lower()
                    == "true"
                )
                # previous_is_on is None on the first update after (re)start,
                # so a restart never fires a spurious event.
                if (
                    previous_is_on is not None
                    and self._is_on != previous_is_on
                    and self.hass is not None
                ):
                    event_data = {
                        "type": "charging_started"
                        if self._is_on
                        else "charging_stopped",
                        "vin": self._vehicle["vin"],
                        "make": self._vehicle["make"],
                        "model": self._vehicle["model"],
                        "license_plate": self._vehicle["licensePlate"],
                        "charge_percentage": await self._connectedcarsclient.get_value(
                            self._vehicle["id"], ["chargePercentage", "pct"]
                        ),
                    }
                    _LOGGER.debug("Firing event %s_event: %s", DOMAIN, event_data)
                    self.hass.bus.async_fire(f"{DOMAIN}_event", event_data)

            elif self._itemName == "PowerDisconnected":
                self._is_on = (
                    str(
                        await self._connectedcarsclient.get_value(
                            self._vehicle["id"], ["isMainPowerDisconnected"]
                        )
                    ).lower()
                    == "true"
                )

            elif self._itemName == "Lamp":
                enabled, self._updated = await self._connectedcarsclient.get_lampstatus(
                    self._vehicle["id"], self._subitemName
                )
                self._is_on = str(enabled).lower() == "true"

        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.debug("Unable to get binary state: %s", err)

    def evaluate_health(self):
        """Evaluate health."""
        ret = False
        for lead in self._dict["Leads"]:
            if "type" in lead and lead["type"] is not None:
                t = lead["type"]
                if self._sensitivity == "high" and t in (
                    "error_code_high",
                    "lamp_engine_lamp",
                ):
                    ret = True
                elif self._sensitivity == "medium" and (
                    t
                    in (
                        "error_code_high",
                        "error_code_medium",
                        "poor_battery",
                    )
                    or t.startswith("lamp_")
                ):
                    ret = True
                elif self._sensitivity == "low" and (
                    t
                    in (
                        "error_code_high",
                        "error_code_medium",
                        "error_code",
                        "poor_battery",
                    )
                    or t.startswith("lamp_")
                ):
                    ret = True
                elif self._sensitivity == "all":
                    ret = True
        return ret
