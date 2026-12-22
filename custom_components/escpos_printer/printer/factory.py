"""Factory function for creating printer adapters."""

from __future__ import annotations

from .base_adapter import EscposPrinterAdapterBase
from .bluetooth_adapter import BluetoothPrinterAdapter
from .config import (
    BluetoothPrinterConfig,
    PrinterConfigTypes,
    SerialPrinterConfig,
    UsbPrinterConfig,
)
from .network_adapter import NetworkPrinterAdapter
from .serial_adapter import SerialPrinterAdapter
from .usb_adapter import UsbPrinterAdapter


def create_printer_adapter(config: PrinterConfigTypes) -> EscposPrinterAdapterBase:
    """Factory function to create the appropriate printer adapter based on configuration."""
    if isinstance(config, UsbPrinterConfig):
        return UsbPrinterAdapter(config)
    if isinstance(config, BluetoothPrinterConfig):
        if config.ble_profile is not None:
            # Imported here so a missing bleak only breaks BLE printers.
            from .ble_adapter import BlePrinterAdapter  # noqa: PLC0415

            return BlePrinterAdapter(config, config.ble_profile)
        return BluetoothPrinterAdapter(config)
    if isinstance(config, SerialPrinterConfig):
        return SerialPrinterAdapter(config)
    return NetworkPrinterAdapter(config)
