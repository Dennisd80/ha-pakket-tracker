"""Sensor-platform voor Pakket Tracker NL.

Maakt per geconfigureerde vervoerder statussensoren aan voor registered,
transit, delivering, delivered, packages en missed. Alle sensoren van een config entry
worden gegroepeerd onder één device in de HA-UI.
"""

from __future__ import annotations

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CARRIER_NAME,
    CONF_CARRIERS,
    CONF_USERNAME,
    DOMAIN,
    SUMMARY_KEY,
    VERSION,
)

ICONS = {
    "registered": "mdi:package-variant-plus",
    "transit": "mdi:truck-outline",
    "delivering": "mdi:truck-delivery",
    "delivered": "mdi:package-variant",
    "packages": "mdi:package-variant-closed",
    "missed": "mdi:truck-alert",
}

STAT_LABELS = {
    "registered": "Registered",
    "transit": "In Transit",
    "delivering": "Delivering",
    "delivered": "Delivered",
    "packages": "Packages",
    "missed": "Missed",
}

SUMMARY_SENSORS = {
    "active": ("Pakket Tracker Actieve pakketten", "mdi:package-variant-closed"),
    "out_for_delivery": ("Pakket Tracker Vandaag onderweg", "mdi:truck-fast"),
    "delivered_unconfirmed": (
        "Pakket Tracker Bezorgd onbevestigd",
        "mdi:package-check",
    ),
    "problems": ("Pakket Tracker Problemen", "mdi:package-variant-remove"),
    "stale": ("Pakket Tracker Lang ongewijzigd", "mdi:package-clock"),
    "pickup": ("Pakket Tracker Afhaalpunten", "mdi:package-marker"),
    "total": ("Pakket Tracker Totaal open", "mdi:package-variant"),
}

DELIVERY_STAT_PERIODS = {
    "delivered_total": "Bezorgd totaal",
    "delivered_week": "Bezorgd deze week",
    "delivered_month": "Bezorgd deze maand",
    "delivered_year": "Bezorgd dit jaar",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    carriers: dict[str, dict] = entry.options.get(CONF_CARRIERS, {})

    entities: list[CoordinatorEntity] = []
    expected_unique_ids: set[str] = set()
    for carrier_id, rule in carriers.items():
        carrier_name = rule.get(CARRIER_NAME, carrier_id)
        for stat in (
            "registered",
            "transit",
            "delivering",
            "delivered",
            "packages",
            "missed",
        ):
            expected_unique_ids.add(f"{entry.entry_id}_{carrier_id}_{stat}")
            entities.append(
                PakketTrackerSensor(coordinator, entry, carrier_id, carrier_name, stat)
            )
    for period, label in DELIVERY_STAT_PERIODS.items():
        unique_id = f"{entry.entry_id}___all_{period}"
        expected_unique_ids.add(unique_id)
        entities.append(
            PakketTrackerDeliveryStatsSensor(
                coordinator,
                entry,
                "__all__",
                "Alle vervoerders",
                period,
                label,
                unique_id=unique_id,
            )
        )
    for summary_key, (name, icon) in SUMMARY_SENSORS.items():
        expected_unique_ids.add(f"{entry.entry_id}_summary_{summary_key}")
        entities.append(
            PakketTrackerSummarySensor(coordinator, entry, summary_key, name, icon)
        )
    expected_unique_ids.add(f"{entry.entry_id}_scan_health")
    entities.append(PakketTrackerHealthSensor(coordinator, entry))
    for carrier_id, rule in carriers.items():
        carrier_name = rule.get(CARRIER_NAME, carrier_id)
        for period, label in DELIVERY_STAT_PERIODS.items():
            unique_id = f"{entry.entry_id}_{carrier_id}_{period}"
            expected_unique_ids.add(unique_id)
            entities.append(
                PakketTrackerDeliveryStatsSensor(
                    coordinator, entry, carrier_id, carrier_name, period, label
                )
            )
    registry = er.async_get(hass)
    stale = [
        item
        for item in registry.entities.values()
        if item.config_entry_id == entry.entry_id
        and item.domain == "sensor"
        and item.platform == DOMAIN
        and item.unique_id not in expected_unique_ids
    ]
    for item in stale:
        registry.async_remove(item.entity_id)
    async_add_entities(entities)


class _PakketTrackerEntity(CoordinatorEntity):
    """Gedeelde device-groepering voor alle Pakket Tracker-entiteiten."""

    # Subklassen overschrijven dit waar het device-model afwijkt.
    _device_model = "IMAP Pakket Monitor"

    def __init__(self, coordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry_id = entry.entry_id
        self._username = entry.data.get(CONF_USERNAME, "")

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=(
                f"Pakket Tracker ({self._username})"
                if self._username
                else "Pakket Tracker NL"
            ),
            manufacturer="Pakket Tracker Community",
            model=self._device_model,
            sw_version=VERSION,
        )


class _PakketTrackerValueSensor(_PakketTrackerEntity, RestoreSensor):
    """Telsensor die de laatste waarde bewaart tot de eerste scan klaar is.

    De waarde wordt bijgewerkt in _handle_coordinator_update (de canonieke
    CoordinatorEntity-manier), zodat native_value een zuivere property blijft
    zonder neveneffecten.
    """

    _attr_native_unit_of_measurement = "package(s)"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_value: int | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (sensor_data := await self.async_get_last_sensor_data()) is not None:
            self._attr_native_value = sensor_data.native_value
        # Neem een reeds beschikbare coördinatorwaarde direct over, zodat de
        # herstelwaarde niet blijft hangen als er al een scan is geweest.
        self._update_native_value()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_native_value()
        super()._handle_coordinator_update()

    def _update_native_value(self) -> None:
        value = self._read_value()
        if value is not None:
            self._attr_native_value = value

    def _read_value(self) -> int | None:
        raise NotImplementedError


class PakketTrackerSensor(_PakketTrackerValueSensor):
    """Eén statistiek (delivering/delivered/packages/missed) van één vervoerder."""

    def __init__(
        self,
        coordinator,
        entry: ConfigEntry,
        carrier_id: str,
        carrier_name: str,
        stat: str,
    ) -> None:
        super().__init__(coordinator, entry)
        self._carrier_id = carrier_id
        self._stat = stat
        self._attr_unique_id = f"{entry.entry_id}_{carrier_id}_{stat}"
        self._attr_name = f"{carrier_name} {STAT_LABELS[stat]}"
        self._attr_icon = ICONS.get(stat, "mdi:package")

    def _read_value(self) -> int | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.get(self._carrier_id, {}).get(self._stat)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Toon gevonden trackingcodes zonder de bestaande state te wijzigen."""
        data = self.coordinator.data or {}
        carrier = data.get(self._carrier_id, {})
        tracking = carrier.get("tracking", {}).get(self._stat, [])
        return {
            "tracking_codes": tracking,
            "last_scan_success": self.coordinator.last_update_success,
            "scan_error": self.coordinator.last_scan_error,
            "consecutive_scan_failures": self.coordinator.consecutive_scan_failures,
        }


class PakketTrackerSummarySensor(_PakketTrackerValueSensor):
    """Eén centrale sensor over mail- en directe vervoerderbronnen."""

    _device_model = "Unified Parcel Registry"

    def __init__(
        self,
        coordinator,
        entry: ConfigEntry,
        summary_key: str,
        name: str,
        icon: str,
    ) -> None:
        super().__init__(coordinator, entry)
        self._summary_key = summary_key
        self._attr_unique_id = f"{entry.entry_id}_summary_{summary_key}"
        self._attr_name = name
        self._attr_icon = icon

    def _read_value(self) -> int | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.get(SUMMARY_KEY, {}).get(self._summary_key)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Lever de canonieke pakketlijst en uitsplitsing per vervoerder."""
        data = self.coordinator.data or {}
        summary = data.get(SUMMARY_KEY, {})
        by_carrier = {
            carrier_id: values.get("packages", 0)
            for carrier_id, values in data.items()
            if carrier_id != SUMMARY_KEY and isinstance(values, dict)
        }
        attributes: dict[str, object] = {
            "by_carrier": by_carrier,
            "last_scan_success": self.coordinator.last_update_success,
            "scan_error": self.coordinator.last_scan_error,
            "consecutive_scan_failures": self.coordinator.consecutive_scan_failures,
        }
        # Eén canonieke lijst voorkomt dat dezelfde grote attributen vijf keer
        # in Recorder terechtkomen. De andere sensoren blijven lichte tellers.
        if self._summary_key == "total":
            attributes["parcels"] = summary.get("parcels", [])
            attributes["delivery_statistics"] = summary.get("delivery_statistics", {})
        return attributes


class PakketTrackerHealthSensor(_PakketTrackerEntity, SensorEntity):
    """Laat de huidige scanstatus zonder mailinhoud zien."""

    _attr_icon = "mdi:email-check-outline"

    def __init__(self, coordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_scan_health"
        self._attr_name = "Pakket Tracker Mailbox status"

    @property
    def available(self) -> bool:
        """Blijf zichtbaar wanneer juist de mailboxscan faalt."""
        return True

    @property
    def native_value(self) -> str:
        if self.coordinator.last_scan_error:
            return "fout"
        if self.coordinator.last_successful_scan:
            return "goed"
        return "wachten"

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        return {
            "last_successful_scan": self.coordinator.last_successful_scan,
            "consecutive_scan_failures": self.coordinator.consecutive_scan_failures,
            "scan_timings_seconds": self.coordinator.scan_timings,
        }


class PakketTrackerDeliveryStatsSensor(_PakketTrackerValueSensor):
    """Persistente bezorgteller per vervoerder en periode."""

    def __init__(
        self,
        coordinator,
        entry,
        carrier_id,
        carrier_name,
        period,
        label,
        unique_id=None,
    ):
        super().__init__(coordinator, entry)
        self._carrier_id = carrier_id
        self._period = period
        self._attr_unique_id = unique_id or f"{entry.entry_id}_{carrier_id}_{period}"
        self._attr_name = f"{carrier_name} {label}"
        self._attr_icon = "mdi:package-check"
        self._attr_state_class = (
            SensorStateClass.TOTAL_INCREASING
            if period == "delivered_total"
            else SensorStateClass.MEASUREMENT
        )

    def _read_value(self) -> int | None:
        data = self.coordinator.data
        if data is None:
            # No successful scan yet: keep the restored value rather than
            # resetting a TOTAL_INCREASING counter to 0 (which registers as a
            # statistics reset). A genuine 0 is only emitted once a scan runs.
            return None
        stats = data.get(SUMMARY_KEY, {}).get("delivery_statistics", {})
        return stats.get(self._carrier_id, {}).get(self._period, 0)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        return {
            "last_scan_success": self.coordinator.last_update_success,
            "scan_error": self.coordinator.last_scan_error,
        }
