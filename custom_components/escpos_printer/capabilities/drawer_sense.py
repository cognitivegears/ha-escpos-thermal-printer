"""Known drawer-kick sense-pin support per printer profile.

Hardware-verified entries only (see
docs/superpowers/specs/2026-11-30-geek-port-findings.md). "push" means the
printer sends an ASB block when pin 3 changes (and also answers polls);
"poll" means it answers DLE EOT 1 but does not push pin-3 changes.
Unknown printers fall back to polling, which every tested printer supports.
"""

from __future__ import annotations

from ..const import DRAWER_SENSE_POLL, DRAWER_SENSE_PUSH
from .aliases import canonical_profile_key

# Keyed by canonical profile key (aliases resolve to these).
_KNOWN_DRAWER_SENSE: dict[str, str] = {
    # Epson TM-T20II, Ethernet: polls and pushes (one block per change).
    "TM-T20II": DRAWER_SENSE_PUSH,
    "TM-T20II-42col": DRAWER_SENSE_PUSH,
    # Rongta RP850 (announces itself as RP820), Ethernet: polls; ASB only
    # reports cover/paper changes (each block sent twice).
    "RP820": DRAWER_SENSE_POLL,
}


def known_drawer_sense_method(profile_key: str | None) -> str | None:
    """Return the verified sense method for a profile, or None if unknown."""
    method = _KNOWN_DRAWER_SENSE.get(canonical_profile_key(profile_key) or "")
    if method == DRAWER_SENSE_PUSH and profile_key not in _KNOWN_DRAWER_SENSE:
        # Aliases share a print profile, not this: nobody has tested theirs.
        return None
    return method


def resolve_drawer_sense_method(mode: str, profile_key: str | None) -> str:
    """Pick the delivery method for an enabled sense input.

    An explicit poll / push choice wins. "auto" uses the known-printer
    table and falls back to poll, which every tested printer supports
    (push on a printer that doesn't push pin-3 changes would only ever
    update on the 60 s health check).
    """
    if mode in (DRAWER_SENSE_POLL, DRAWER_SENSE_PUSH):
        return mode
    return known_drawer_sense_method(profile_key) or DRAWER_SENSE_POLL
