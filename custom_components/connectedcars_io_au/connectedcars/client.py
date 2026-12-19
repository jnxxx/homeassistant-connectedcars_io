"""Wrapper for connectedcars.io."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
import logging
import traceback

import aiohttp
from dateutil.relativedelta import relativedelta

# import hashlib

# Test
# import random

_LOGGER = logging.getLogger(__name__)

# Fields fetched per trip. The counters and profilings require the
# `can_see_profiling` permission; without it they come back null and the
# rest of the trip still resolves.
TRIP_FIELDS = """
      startTime, endTime, duration, idleTime, mileage,
      startAddressString, endAddressString,
      startLatitude, startLongitude, endLatitude, endLongitude,
      startOdometer, endOdometer,
      fuelUsed, electricityUsed,
      accelerationHigh, accelerationMedium, accelerationLow,
      brakeHigh, brakeMedium, brakeLow,
      turnHigh, turnMedium, turnLow,
      tripType, note"""
TRIP_EVENT_FIELDS = ",\n      profilings{type, time, gForce}"
TRIP_POSITION_FIELDS = ",\n      positions{latitude, longitude, time}"


class RateLimitError(Exception):
    """The API answered HTTP 429, or a wait it asked for is still running."""


class ConnectedCarsClient:
    """Primary exported interface for connectedcars.io API wrapper."""

    def __init__(self, email, password, namespace) -> None:
        """Initialize."""
        self._email = email
        self._password = password
        self._namespace = namespace
        self._base_url_auth = "https://auth-api.au1.connectedcars.io/"
        self._base_url_graph = "https://api.au1.connectedcars.io/"
        self._accesstoken = None
        self._at_expires = None
        self._data = None
        self._data_expires = None
        self._lock_update = asyncio.Lock()
        self._retry_after = None

    def _check_backoff(self) -> None:
        """Do not send requests while the API has asked us to wait."""
        if self._retry_after is not None and datetime.now(UTC) < self._retry_after:
            raise RateLimitError("Connected Cars API rate limit, waiting to retry")

    def _check_rate_limit(self, response) -> None:
        """Record the wait asked for by a 429 response."""
        if response.status != 429:
            return
        try:
            wait = max(int(response.headers.get("Retry-After", 60)), 1)
        except ValueError:
            wait = 60
        self._retry_after = datetime.now(UTC) + timedelta(seconds=wait)
        _LOGGER.warning(
            "Connected Cars API rate limit hit, pausing requests for %s seconds", wait
        )
        raise RateLimitError("Connected Cars API rate limit, waiting to retry")

    async def get_next_service_data_predicted(self, vehicle_id):
        """Calculate number of days until next service. Prodicted."""
        ret = None
        date_str = await self.get_value(vehicle_id, ["service", "predictedDate"])

        if date_str is not None:
            ret = datetime.strptime(date_str, "%Y-%m-%d").date()
            # ret = (date - datetime.now().date()).days
            # if ret < 0:
            #  ret = 0
        return ret

    async def api_request(self, req_param):
        """Make an API request for data."""
        ret = None

        try:
            async with self._lock_update:
                self._check_backoff()
                headers = {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "x-organization-namespace": self._namespace,
                    "User-Agent": "ConnectedCars/29402459 CFNetwork/3860.300.31 Darwin/25.2.0",
                    "Authorization": f"Bearer {await self._get_access_token()}",
                }

                req_body = {"query": req_param}
                req_url = self._base_url_graph + "graphql"

                async with (
                    aiohttp.ClientSession() as session,
                    session.post(req_url, json=req_body, headers=headers) as response,
                ):
                    self._check_rate_limit(response)
                    if response.ok:
                        ret = await response.json()
                    else:
                        _LOGGER.warning(
                            "Unexpected response: %s", await response.read()
                        )

                # async with aiohttp.ClientSession() as session:
                #     async with session.post(
                #         req_url, json=req_body, headers=headers
                #     ) as response:
                #         if response.ok:
                #             ret = await response.json()
                #         else:
                #             _LOGGER.warning(
                #                 "Unexpected response: %s", await response.read()
                #             )

        except RateLimitError as err:
            _LOGGER.debug("%s", err)
        except aiohttp.ClientConnectionError as err:
            _LOGGER.warning("Connection error: %s", str(err))
            _LOGGER.debug("%s", traceback.format_exc())

        return ret

    async def get_latest_years_mileage(self, vehicle_id, latest_month):
        """Get mileage for latest year or month."""
        ret = None
        att = {}

        req_param = """query YearlyMileage {
  vehicle(id: %s) {

    totalTripStatistics(period: {first: "%s", last: "%s"} ) {mileageInKm, driveDurationInMinutes, numberTrips, longestMileageInKm}
  }
}
        """

        date = datetime.now(UTC)  # datetime.utcnow()
        time_delta = relativedelta(years=-1)
        if latest_month:
            time_delta = relativedelta(months=-1)

        req_param = req_param % (
            vehicle_id,
            (date + time_delta)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            date.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        )

        vehicle_data = await self.api_request(req_param)
        ret = self._get_vehicle_value(
            vehicle_data, ["data", "vehicle", "totalTripStatistics", "mileageInKm"]
        )
        if ret is not None:
            ret = round(ret, 1)

        value = self._get_vehicle_value(
            vehicle_data,
            ["data", "vehicle", "totalTripStatistics", "driveDurationInMinutes"],
        )
        if value is not None:
            value = round(value)
        att["Duration in minutes"] = value

        att["Trips"] = self._get_vehicle_value(
            vehicle_data, ["data", "vehicle", "totalTripStatistics", "numberTrips"]
        )

        value = self._get_vehicle_value(
            vehicle_data,
            ["data", "vehicle", "totalTripStatistics", "longestMileageInKm"],
        )
        if value is not None:
            value = round(value, 1)
        att["Longest trip in km"] = value

        return ret, att

    #     async def get_mileage_since_refuel(self, vehicle_id):
    #         """Calculate distance since last refuel event."""
    #         _LOGGER.warning("get_mileage_since_refuel...")
    #         ret = None
    #         att = dict()

    #         req_param = """query fuel {
    #   vehicle(id: %s) {
    #     refuelEvents(limit: 1) {
    #       time
    #     }
    #     serverCalcGpsOdometers(limit: 1, order: DESC){odometer time}
    #   }
    # }
    #         """
    #         req_param = req_param % (vehicle_id)

    #         vehicle_data = await self.api_request(req_param)

    #         fuelevent = self._get_vehicle_value(
    #             vehicle_data, ["data", "vehicle", "refuelEvents"]
    #         )
    #         odometers = self._get_vehicle_value(
    #             vehicle_data, ["data", "vehicle", "serverCalcGpsOdometers"]
    #         )

    #         if (
    #             fuelevent is not None
    #             and len(fuelevent) == 1
    #             and fuelevent[0]["time"] is not None
    #             and odometers is not None
    #             and len(odometers) == 1
    #             and odometers[0]["odometer"] is not None
    #         ):

    #             odometer_current = odometers[0]["odometer"]
    #             fuel_time = fuelevent[0]["time"]
    #             att["Refueled at"] = fuel_time

    #             odometer_fuel_time = await self.get_odometer_at_time(vehicle_id, fuel_time)
    #             if odometer_fuel_time is not None:
    #                 ret = odometer_current - odometer_fuel_time
    #             else:
    #                 ret = 0

    #         return ret, att

    async def get_latest_trip(self, vehicle_id):
        """Get the latest completed trip, incl. detected driving events."""
        trips = await self.get_trips(vehicle_id, limit=1, include_events=True)
        return trips[0] if trips else None

    async def get_trips(
        self,
        vehicle_id,
        from_iso=None,
        to_iso=None,
        limit=20,
        include_events=False,
        include_positions=False,
    ):
        """Get completed trips, newest first.

        fromTime/toTime filter per the schema: trips ending on or after
        fromTime, starting on or before toTime.
        """
        filters = [f"last: {int(limit)}", "ignoreEmpty: true"]
        if from_iso is not None:
            filters.append(f'fromTime: "{from_iso}"')
        if to_iso is not None:
            filters.append(f'toTime: "{to_iso}"')
        fields = (
            TRIP_FIELDS
            + (TRIP_EVENT_FIELDS if include_events else "")
            + (TRIP_POSITION_FIELDS if include_positions else "")
        )

        req_param = """query Trips {
  vehicle(id: %s) {
    trips(%s) {items{%s
    }}
  }}
        """ % (vehicle_id, ", ".join(filters), fields)

        vehicle_data = await self.api_request(req_param)
        trips = self._get_vehicle_value(
            vehicle_data, ["data", "vehicle", "trips", "items"]
        )
        if trips is None:
            return None
        # Items come back in chronological order; newest first is more useful.
        return list(reversed(trips))

    async def get_trip_at_time(self, vehicle_id, isotime):
        """Get trip at a specific time."""
        trip = None

        req_param = """query fuel {
  vehicle(id: %s) {
    trips(fromTime: "%s", first: 1 ){items{mileage, gpsMileage, odometerMileage, startOdometer, endOdometer, startTime, endTime, time}}
  }}
        """
        req_param = req_param % (vehicle_id, isotime)
        # _LOGGER.warning("req_param: %s", req_param)

        vehicle_data = await self.api_request(req_param)
        # _LOGGER.warning("vehicle_data: %s", vehicle_data)

        trip = self._get_vehicle_value(
            vehicle_data, ["data", "vehicle", "trips", "items", 0]
        )

        return trip

    #     async def get_odometer_at_time(self, vehicle_id, isotime):
    #         """Get calculated odometer value at a specific time"""
    #         odometer = None

    #         req_param = """query fuel {
    #   vehicle(id: %s) {
    #     serverCalcGpsOdometers(first: "%s", limit: 1, order: ASC){odometer time}
    #   }
    # }
    #         """
    #         req_param = req_param % (vehicle_id, isotime)
    #         # _LOGGER.warning("req_param: %s", req_param)

    #         vehicle_data = await self.api_request(req_param)
    #         # _LOGGER.warning("vehicle_data: %s", vehicle_data)

    #         odometers = self._get_vehicle_value(
    #             vehicle_data, ["data", "vehicle", "serverCalcGpsOdometers"]
    #         )

    #         if (
    #             odometers is not None
    #             and len(odometers) == 1
    #             and odometers[0]["odometer"] is not None
    #         ):
    #             odometer = odometers[0]["odometer"]

    #         return odometer

    #     async def get_fuel_economy(self, vehicle_id):
    #         """Calculate distance driven per liter of fuel."""
    #         ret = None
    #         att = dict()

    #         req_param = """query fuel {
    #   vehicle(id: %s) {
    #     refuelEvents(limit: 2, order: DESC) {
    #       litersAfter
    #       litersBefore
    #       time
    #     }
    #     fuelLevel {
    #       time
    #       liter
    #     }
    #   }
    # }
    #         """
    #         req_param = req_param % (vehicle_id)

    #         vehicle_data = await self.api_request(req_param)

    #         fuelevents = self._get_vehicle_value(
    #             vehicle_data, ["data", "vehicle", "refuelEvents"]
    #         )
    #         fuellevel = self._get_vehicle_value(
    #             vehicle_data, ["data", "vehicle", "fuelLevel"]
    #         )

    #         if fuelevents is not None and len(fuelevents) >= 2 and fuellevel is not None:

    #             fuel_used = 0
    #             fuel_used += fuelevents[1]["litersAfter"] - fuelevents[0]["litersBefore"]
    #             fuel_used += fuelevents[0]["litersAfter"] - fuellevel["liter"]
    #             att["Fuel used"] = fuel_used

    #             # Request distance
    #             time_start = fuelevents[1]["time"]
    #             time_end = fuellevel["time"]

    #             req_param = """query fuelDistance {
    #   vehicle(id: %s) {
    #     totalTripStatistics(period: {first: "%s", last: "%s"} ) { mileageInKm }
    #   }
    # }
    #             """
    #             req_param = req_param % (
    #                 vehicle_id,
    #                 time_start,
    #                 time_end,
    #             )

    #             vehicle_data = await self.api_request(req_param)
    #             distance = self._get_vehicle_value(
    #                 vehicle_data, ["data", "vehicle", "totalTripStatistics", "mileageInKm"]
    #             )

    #             if distance is not None:
    #                 att["distance"] = distance
    #                 ret = round(distance / fuel_used, 1)

    #         return ret, att

    def has_value(self, obj, key) -> bool:
        """Check if object has key."""
        return key in obj and obj[key] is not None

    def obj_copy_attributes(self, obj_src, obj_dst, keys):
        """Copy attributes."""
        if obj_src is not None and obj_dst is not None:
            for key in keys:
                if self.has_value(obj_src, key):
                    # obj_dst[keys[key]] = obj_src[key]
                    obj_dst[key] = obj_src[key]
        return obj_dst

    async def get_leads(self, vehicle_id):
        """Find vehicle."""
        ret = []
        data = await self._get_vehicle_data()
        for item in data["data"]["viewer"]["vehicles"]:
            vehicle = item["vehicle"]
            if vehicle["id"] == vehicle_id:
                # j = 0
                for lead in vehicle["leads"]:
                    try:
                        # Basic info
                        element = {
                            "type": lead["type"],
                            "createdTime": lead["createdTime"],
                        }
                        # Optional info
                        element = self.obj_copy_attributes(
                            lead,
                            element,
                            [
                                "updatedTime",
                                "bookingTime",
                                "lastContactedTime",
                                "severityScore",
                            ],
                        )
                        # Value
                        if self.has_value(lead, "value"):
                            element["value"] = (
                                f"{lead['value']['amount']} {lead['value']['currency']}"
                            )

                        # Context - Type specific info
                        if self.has_value(lead, "context"):
                            # Type: service_reminder
                            if lead["type"] == "service_reminder":
                                element["context"] = self.obj_copy_attributes(
                                    lead["context"],
                                    {},
                                    ["serviceDate", "oilEstimateUncertain"],
                                )
                                if lead["context"]["sourceData"] is not None:
                                    for data in lead["context"]["sourceData"]:
                                        if (
                                            data is not None
                                            and data["type"] is not None
                                            and data["value"] is not None
                                        ):
                                            element["context"][data["type"]] = data[
                                                "value"
                                            ]
                            else:
                                if self.has_value(lead, "context"):
                                    element["context"] = lead["context"]

                            # Remove emply values in context
                            remove_keys = []
                            if element["context"] is not None:
                                for key in element["context"]:
                                    if element["context"][key] is None:
                                        _LOGGER.debug("Key to remove: %s", key)
                                        remove_keys.append(key)
                            for key in remove_keys:
                                element["context"].pop(key)

                        ret.append(element)

                        # j = j + 1
                        # if j >= 5:
                        #     break

                    except Exception as err:  # pylint: disable=broad-except
                        _LOGGER.error("Failed to handle lead: %s\n%s", lead, err)

        return ret

    async def get_value_float(self, vehicle_id, selector):
        """Extract a float value from read data."""
        ret = None
        data = await self.get_value(vehicle_id, selector)
        if isinstance(data, str):  # type(data) == str
            ret = float(data)
        if isinstance(data, (float, int)):
            ret = data
        return ret

    async def get_value(self, vehicle_id, selector):
        """Find vehicle."""
        ret = None
        data = await self._get_vehicle_data()
        # vehicles = []
        for item in data["data"]["viewer"]["vehicles"]:
            vehicle = item["vehicle"]
            if vehicle["id"] == vehicle_id:
                ret = self._get_vehicle_value(vehicle, selector)
        return ret

    def _get_vehicle_value(self, vehicle, selector):
        """Get selected attribures in vehicle data."""
        obj = vehicle
        for sel in selector:
            if (obj is not None) and (
                sel in obj or (isinstance(obj, list) and sel < len(obj))
            ):
                # print(obj)
                # print(sel)
                obj = obj[sel]
            else:
                # Object does not have specified selector(s)
                obj = None
                break
        return obj

    async def get_lampstatus(self, vehicle_id, lamptype) -> tuple[str, str]:
        """Get status of warning lamps."""
        ret = None
        time = None
        data = await self._get_vehicle_data()
        # vehicles = []
        for item in data["data"]["viewer"]["vehicles"]:
            vehicle = item["vehicle"]
            if vehicle["id"] == vehicle_id:
                obj = vehicle
                for lamp in obj["lampStates"]:
                    # print(lamp)
                    if lamp["type"] == lamptype:
                        ret = lamp["enabled"]
                        time = lamp["time"]
                        break
        return ret, time

    async def _get_voltage(self, vehicle_id):
        ret = None
        data = await self._get_vehicle_data()
        for item in data["data"]["viewer"]["vehicles"]:
            vehicle = item["vehicle"]
            if vehicle["id"] == vehicle_id:
                ret = vehicle["latestBatteryVoltage"]["voltage"]
        return ret

    async def get_vehicle_instances(self, include_additional_parameters=False):
        """Get vehicle instances and sensor data available."""
        data = await self._get_vehicle_data()
        vehicles = []
        for item in data["data"]["viewer"]["vehicles"]:
            vehicle = item["vehicle"]
            vehicle_id = vehicle["id"]

            # Find lamps for this vehicle
            lampstates = [lamp["type"] for lamp in vehicle["lampStates"]]
            # for lamp in vehicle["lampStates"]:
            #    lampstates.append(lamp["type"])

            # Find data availability for sensors
            has = []
            if (
                self._get_vehicle_value(vehicle, ["outdoorTemperatures", 0, "celsius"])
                is not None
            ):
                has.append("outdoorTemperature")
            if (
                self._get_vehicle_value(vehicle, ["latestBatteryVoltage", "voltage"])
                is not None
            ):
                has.append("BatteryVoltage")
            if (
                self._get_vehicle_value(vehicle, ["fuelPercentage", "percent"])
                is not None
            ):
                has.append("fuelPercentage")
            if self._get_vehicle_value(vehicle, ["fuelLevel", "liter"]) is not None:
                has.append("fuelLevel")
            if self._get_vehicle_value(vehicle, ["fuelEconomy"]) is not None:
                has.append("fuelEconomy")
            if self._get_vehicle_value(vehicle, ["odometer", "odometer"]) is not None:
                has.append("odometer")
            if await self.get_next_service_data_predicted(vehicle_id) is not None:
                has.append("NextServicePredicted")
            if (
                self._get_vehicle_value(vehicle, ["chargePercentage", "pct"])
                is not None
            ):
                has.append("EVchargePercentage")
            if (
                self._get_vehicle_value(
                    vehicle, ["highVoltageBatteryTemperature", "celsius"]
                )
                is not None
            ):
                has.append("EVHVBattTemp")
            if self._get_vehicle_value(vehicle, ["rangeTotalKm", "km"]) is not None:
                has.append("RangeTotal")
            if (
                self._get_vehicle_value(vehicle, ["adblueRemainingKm", 0, "km"])
                is not None
            ):
                has.append("AdBlueRange")
            if self._get_vehicle_value(vehicle, ["isCharging"]) is not None:
                has.append("EVIsCharging")
            if (
                self._get_vehicle_value(
                    vehicle, ["estimatedUsableBatteryCapacityInKwh", "usableCapacityKwh"]
                )
                is not None
                or self._get_vehicle_value(
                    vehicle, ["highVoltageBatteryUsableCapacityKwh", "kwh"]
                )
                is not None
                or self._get_vehicle_value(
                    vehicle, ["factoryBatteryCapacity", "usableCapacityKwh"]
                )
                is not None
            ):
                has.append("EVBatteryCapacity")
            if (
                self._get_vehicle_value(
                    vehicle, ["highVoltageBatteryHealth", "relativeUsableCapacity"]
                )
                is not None
            ):
                has.append("EVBatteryHealth")
            if (
                self._get_vehicle_value(
                    vehicle,
                    ["averageBatteryConsumptionInKwhPer100Km", "efficiencyKwhPer100Km"],
                )
                is not None
                or self._get_vehicle_value(vehicle, ["batteryEfficiencyKmPerKwh"])
                is not None
            ):
                has.append("EVEfficiency")
            if self._get_vehicle_value(vehicle, ["isMainPowerDisconnected"]) is not None:
                has.append("MainPowerDisconnected")
            if (
                self._get_vehicle_value(vehicle, ["driverScore", "driverScore"])
                is not None
            ):
                has.append("DriverScore")

            if self._get_vehicle_value(vehicle, ["ignition", "on"]) is not None:
                has.append("Ignition")
            if self._get_vehicle_value(vehicle, ["health", "ok"]) is not None:
                has.append("Health")

            if (
                self._get_vehicle_value(vehicle, ["position", "latitude"]) is not None
                and self._get_vehicle_value(vehicle, ["position", "longitude"])
                is not None
            ):
                has.append("GeoLocation")

            if self._get_vehicle_value(vehicle, ["position", "speed"]) is not None:
                has.append("Speed")

            if (
                self._get_vehicle_value(vehicle, ["refuelEvents", 0, "time"])
                is not None
            ):
                has.append("refuelEvents")

            # Request additional parameters
            if include_additional_parameters:
                req_param = """query AdditionalParameters {
vehicle(id: %s) {
    totalTripStatistics(period: {first: "%s", last: "%s"}) {mileageInKm, driveDurationInMinutes, numberTrips, longestMileageInKm}
    serverCalcGpsOdometers(limit: 1, order: DESC){odometer, time}
    trips(last: 1){items{mileage, gpsMileage, odometerMileage, startOdometer, endOdometer, startTime, endTime, time}}
}}
                """
                #     refuelEvents(limit: 1) {time, litersAfter, litersBefore}

                date = datetime.now(UTC)  # datetime.utcnow()

                req_param = req_param % (
                    vehicle_id,
                    (date + relativedelta(months=-2))
                    .isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z"),
                    date.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                )

                vehicle_data = await self.api_request(req_param)
                if vehicle_data is None:
                    # Limited: fail setup so it is retried with all sensors.
                    self._check_backoff()
                if (
                    self._get_vehicle_value(
                        vehicle_data,
                        ["data", "vehicle", "totalTripStatistics", "mileageInKm"],
                    )
                    is not None
                ):
                    has.append("totalTripStatistics")

                if (
                    self._get_vehicle_value(
                        vehicle_data,
                        ["data", "vehicle", "serverCalcGpsOdometers", 0, "odometer"],
                    )
                    is not None
                ):
                    has.append("serverCalcGpsOdometers")

                if (
                    self._get_vehicle_value(
                        vehicle_data, ["data", "vehicle", "trips", "items", 0, "time"]
                    )
                    is not None
                ):
                    has.append("trips")

            # Add vehicle to array
            vehicles.append(
                {
                    "id": vehicle_id,
                    "vin": vehicle["vin"],
                    "name": vehicle["name"],
                    "make": vehicle["make"],
                    "model": vehicle["model"],
                    "licensePlate": vehicle["licensePlate"],
                    "lampStates": lampstates,
                    "has": has,
                }
            )

        return vehicles

    async def _get_vehicle_data(self):
        """Read data from API, keeping the last good data while rate limited."""
        try:
            return await self._refresh_vehicle_data()
        except RateLimitError:
            if self._data is None:
                raise  # Nothing to fall back on; the caller retries later.
            return self._data

    async def _refresh_vehicle_data(self):
        """Request new data from the API when the cached data has expired."""

        async with self._lock_update:
            if (
                self._data_expires is None
                or self._data is None
                or datetime.now(UTC) > self._data_expires
            ):
                self._data_expires = None

                req_param = """query User {
  viewer {
    vehicles {
      primary
      vehicle {
        odometer {
          odometer
          time
        }
        odometerOffset
        id
        vin
        licensePlate
        name
        brand
        make
        model
        year
        engineSize
        avgCO2EmissionKm
        fuelEconomy
        fuelType
        fuelLevel {
          time
          liter
        }
        refuelEvents(limit: 1) {
          litersAfter
          time
        }
        fuelTankSize(limit: 1)
        fuelPercentage {
          percent
          time
        }
        adblueRemainingKm(limit: 1) {
          km
        }
        chargePercentage {
          pct
          time
        }
        isCharging
        chargingStatus {
          startChargePercentage
          startTime
          endedAt
          chargedPercentage
          averageChargeSpeed
          chargeInKwhIncrease
          rangeIncrease
          timeUntil80PercentCharge
          showSummaryForChargeEnded
        }
        factoryBatteryCapacity {
          usableCapacityKwh
          totalCapacityKwh
        }
        estimatedUsableBatteryCapacityInKwh {
          usableCapacityKwh
          date
        }
        highVoltageBatteryTotalCapacityKwh {
          kwh
          time
        }
        highVoltageBatteryUsableCapacityKwh {
          kwh
          time
        }
        highVoltageBatteryHealth {
          relativeUsableCapacity
          predictedRelativeUsableCapacity
          cycles
          time
        }
        averageBatteryConsumptionInKwhPer100Km {
          date
          efficiencyKwhPer100Km
        }
        batteryEfficiencyKmPerKwh
        isMainPowerDisconnected
        driverScore {
          driverScore
          previousDriverScore
        }
        highVoltageBatteryTemperature {
          celsius
          time
        }
        rangeTotalKm { km time }
        ignition {
          time
          on
        }
        lampStates {
          type
          time
          enabled
          lampDetails {
            title
            subtitle
          }
        }
        outdoorTemperatures(limit: 1) {
          celsius
          time
        }
        position {
          latitude
          longitude
          speed
          direction
          time
        }
        service {
          predictedDate
        }
        latestBatteryVoltage {
          voltage
          time
        }
        health { ok }
        leads(statuses: [open], orderBy: {field: created_at, direction: DESC}) {
          type
          status
          interactions{time, channel}
          severityScore
          value{amount, currency}
          createdTime
          updatedTime
          lastActivityTime
          bookingTime
          lastContactedTime
          context {
            ... on LeadErrorCodeContext {
                errorCode, ecu, provider, errorCodeCount, description, severity, firstErrorCodeTime, lastErrorCodeTime
            }
            ... on LeadLowBatteryVoltageContext {
                sourceMedianVoltage { voltage }
            }
            ... on LeadServiceReminderContext {
                serviceDate, oilEstimateUncertain, sourceData { type, value }
            }
            ... on  LeadConnectivityIssueContext{
                latestVehiclePositionRecordTime
            }
            ... on  LeadEngineLampContext{
                lamps { type, color, title, subtitle, recommendationText, descriptionTitle, descriptionText }
            }
            ... on LeadMainPowerDisconnectContext{
                disconnectionEventTime, disconnectionLatitude, disconnectionLongitude, disconnectionPositionTime, unitConnectionState, lastConnectionEventTime, incidentCount
            }
            ... on LeadDefaultContext{
              context
            }
            ... on LeadRapidBatteryDischargeContext{
               time, durationHours, minVoltage, maxVoltage, voltageDrop
            }
            ... on LeadQuoteContext{
				quote{workshop{name},title,price{amount, currency},expirationDate,status}
            }
            ... on UserReportedLampLeadContext{
				type, color, frequency, source
            }
          }
        }

      }
    }
  }
}
          """
                self._check_backoff()
                req_body = {"query": req_param}

                headers = {
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "x-organization-namespace": self._namespace,
                    "User-Agent": "ConnectedCars/29402459 CFNetwork/3860.300.31 Darwin/25.2.0",
                    "Authorization": f"Bearer {await self._get_access_token()}",
                }

                req_url = self._base_url_graph + "graphql"

                # async with aiohttp.ClientSession() as session:
                #     async with session.post(
                #         req_url, json=req_body, headers=headers
                #     ) as response:
                async with (
                    aiohttp.ClientSession() as session,
                    session.post(req_url, json=req_body, headers=headers) as response,
                ):
                    self._check_rate_limit(response)
                    self._data = await response.json()
                    # self._data = json.loads('')
                    _LOGGER.debug("Got vehicle data: %s", json.dumps(self._data))

                    # Does any car have ignition?
                    expire_time = 4.75
                    for item in self._data["data"]["viewer"]["vehicles"]:
                        vehicle = item["vehicle"]
                        # id = vehicle["id"]
                        ignition = self._get_vehicle_value(
                            vehicle, ["ignition", "on"]
                        )  # Preferred to check this only, but it seems to be delayed
                        speed = self._get_vehicle_value(vehicle, ["position", "speed"])
                        speed = speed if speed is not None else 0
                        if bool(ignition) is True or speed > 0:  # ignition == True
                            expire_time = 0.75  # At least one car has ignition/moving
                            break
                    self._data_expires = datetime.now(UTC) + timedelta(
                        minutes=expire_time
                    )

                # result = requests.post(req_url, json = req_body, headers = headers)
                # print(result)
                # result_json = result.json()
                # print(result_json['data']['viewer']['vehicles'])

                # for item in self._data['data']['viewer']['vehicles']:
                #   vehicle = item['vehicle']
                #   print(f"Primary: {item['primary']}")
                #   print(f"Name:    {vehicle['name']}")
                #   print(f"LicPlat: {vehicle['licensePlate']}")

        return self._data

    async def _get_access_token(self):
        """Authenticate to get access token."""

        if (
            self._accesstoken is None
            or self._at_expires is None
            or datetime.now(UTC) > self._at_expires
        ):
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-organization-namespace": self._namespace,
                "User-Agent": "ConnectedCars/29402459 CFNetwork/3860.300.31 Darwin/25.2.0",
            }
            body = {"email": self._email, "password": self._password}

            # Authenticate
            try:
                self._accesstoken = None
                self._at_expires = None
                result_json = None

                self._check_backoff()
                _LOGGER.debug("Getting access token...")

                auth_url = self._base_url_auth + "auth/login/email/password"

                # async with aiohttp.ClientSession() as session:
                #     async with session.post(
                #         auth_url, json=body, headers=headers
                #     ) as response:
                #         result_json = await response.json()
                async with (
                    aiohttp.ClientSession() as session,
                    session.post(auth_url, json=body, headers=headers) as response,
                ):
                    self._check_rate_limit(response)
                    result_json = await response.json()

                # result = await requests.post(auth_url, json = body, headers = headers)
                # result_json = result.json()
                # print(result_json)

                if (
                    result_json is not None
                    and "token" in result_json
                    and "expires" in result_json
                ):
                    self._accesstoken = result_json["token"]
                    self._at_expires = datetime.now(UTC) + timedelta(
                        seconds=int(result_json["expires"]) - 120
                    )
                    _LOGGER.debug("Got access token: %s...", self._accesstoken[:10])
                if (
                    result_json is not None
                    and "error" in result_json
                    and "message" in result_json
                ):
                    raise Exception(result_json["message"])

            except aiohttp.ClientError as client_error:
                _LOGGER.warning("Authentication failed. %s", client_error)
            # except requests.exceptions.Timeout:
            #     _LOGGER.warn("Authentication failed. Timeout")
            # except requests.exceptions.HTTPError as e:
            #     _LOGGER.warn(f"Authentication failed. HTTP error: {e}.")
            # except requests.exceptions.RequestException as e:
            #     _LOGGER.warn(f"Authentication failed: {e}.")

        # print(self._at_expires)

        return self._accesstoken
