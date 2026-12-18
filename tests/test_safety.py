"""Versie 0.1 is een simulatie: de code mag niets sturen."""

import re
from pathlib import Path

SOURCE = Path(__file__).parent.parent / "custom_components" / "slim_starten"

FORBIDDEN = [
    r"services\.async_call",
    r"services\.call",
    r"async_set\(",
    r"states\.set\(",
    r"bus\.async_fire",
    r"persistent_notification",
    r"notify\.",
]


def test_no_actions_in_simulation_version():
    for path in SOURCE.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pattern in FORBIDDEN:
            assert not re.search(pattern, text), f"{pattern} in {path.name}"
