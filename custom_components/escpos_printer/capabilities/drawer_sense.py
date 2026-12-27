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
    key = canonical_profile_key(profile_key)
    if not key:
        return None
    return _KNOWN_DRAWER_SENSE.get(key)


def resolve_drawer_sense_method(mode: str, profile_key: str | None) -> str:
    """Pick the delivery method for an enabled sense input.

    ``mode`` is the user's choice (auto / poll). Push is not implemented
    yet, so every path currently resolves to poll; the known-printer table
    is consulted so "auto" picks push automatically once it exists.
    """
    if mode == DRAWER_SENSE_PUSH:  # pragma: no cover - not offered yet
        return DRAWER_SENSE_POLL
    if mode == DRAWER_SENSE_POLL:
        return DRAWER_SENSE_POLL
    known = known_drawer_sense_method(profile_key)
    if known == DRAWER_SENSE_PUSH:
        # ponytail: push not implemented yet; poll works on every known printer.
        return DRAWER_SENSE_POLL
    return known or DRAWER_SENSE_POLL
