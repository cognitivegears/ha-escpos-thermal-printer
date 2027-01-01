"""Built-in profiles for raster printers using Bluetooth LE."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
import json
from pathlib import Path
import re
from typing import Literal

CRAFTSCO_4777_DIALECT = "craftsco_4777"
FICHERO_A4_DIALECT = "fichero_a4"
_CRAFTSCO_4777_LEGACY = "crafts&co|4777"
_CRAFTSCO_4777_AIYIN = "crafts&co_4777"
type CraftsCo4777Variant = Literal["compressed", "lujiang", "aiyin"]


def is_craftsco_4777_name(name: str) -> bool:
    """Recognize both Bluetooth names shipped under article 4777."""
    return name.casefold().startswith((_CRAFTSCO_4777_LEGACY, _CRAFTSCO_4777_AIYIN))


_ADDRESS = re.compile(r"[0-9a-f]{2}([:-][0-9a-f]{2}){5}", re.IGNORECASE)


def is_unknown_name(name: str) -> bool:
    """Whether ``name`` is empty or only the address a Bluetooth stack falls back to.

    BlueZ writes that address with dashes.
    """
    return not name.strip() or _ADDRESS.fullmatch(name.strip()) is not None


def craftsco_4777_variant(name: str, model: str) -> CraftsCo4777Variant | None:
    """Resolve firmware as the Fichero app does for the two 4777 advertisements."""
    advertised = (name if is_craftsco_4777_name(name) else model).casefold()
    if advertised.startswith(_CRAFTSCO_4777_AIYIN):
        return "aiyin"
    if model.upper().startswith("D1_LJ20C_"):
        return "lujiang"
    if advertised.startswith(_CRAFTSCO_4777_LEGACY):
        return "compressed"
    if is_unknown_name(name) and not any(
        profile.model_names and profile.matches_model(model)
        for profile in get_ble_profiles().values()
    ):
        # Some units advertise no usable name at all. Whoever picked the 4777
        # profile for such a printer most likely owns the common legacy model.
        return "compressed"
    return None


def _model_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


@dataclass(frozen=True, slots=True)
class BlePrinterProfile:
    """Geometry, advertisement names, and command family of a BLE printer."""

    name: str
    width: int
    dialect: str
    label_rows: int = 0
    dpi: int = 203
    tear_feed: int = 80  # dots fed after a receipt so it can be torn off
    advertisement_prefixes: tuple[str, ...] = ()
    model_names: tuple[str, ...] = ()
    preferred_write_uuid: str | None = None
    max_density: int = 2

    def scaled(self, dots: int) -> int:
        """Convert a 203 dpi dot count so it prints at the same physical size."""
        return round(dots * self.dpi / 203)

    @property
    def columns(self) -> int:
        """Characters of standard text that fit on one line."""
        return self.width * 203 // (self.dpi * 12)

    def matches_advertisement(self, name: str) -> bool:
        """Return whether the advertised name suggests this profile."""
        return name.casefold().startswith(tuple(n.casefold() for n in self.advertisement_prefixes))

    def matches_model(self, name: str) -> bool:
        """Match the printer's response to the model query."""
        return not self.model_names or _model_key(name) in {
            _model_key(model) for model in self.model_names
        }


@cache
def get_ble_profiles() -> dict[str, BlePrinterProfile]:
    """Read the bundled BLE profiles (call in an executor)."""
    profiles = {
        "luckprinter_384": BlePrinterProfile(
            name="LuckPrinter (384 dots, continuous paper)", width=384, dialect="lujiang"
        ),
    }
    for path in sorted(Path(__file__).with_name("ble_profiles").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        profiles[path.stem] = BlePrinterProfile(
            name=data["name"],
            width=data["width"],
            dialect=data["dialect"],
            label_rows=data.get("label_rows", 0),
            max_density=data.get("max_density", 2),
            dpi=data.get("dpi", 203),
            tear_feed=data.get("tear_feed", 80),
            advertisement_prefixes=tuple(data.get("advertisement_prefixes", ())),
            model_names=tuple(data.get("model_names", ())),
            preferred_write_uuid=data.get("preferred_write_uuid"),
        )
    return profiles
