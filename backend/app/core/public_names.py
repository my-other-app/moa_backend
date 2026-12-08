"""How a person is named on a public board (batch 4): first name and the
last name's initial ("Asha K."), never the full name; nothing at all when
they turned leaderboards off in their profile (users.leaderboard_hidden).
"""
from __future__ import annotations

from typing import Optional


def first_and_initial(full_name: Optional[str], fallback: str = "A guest") -> str:
    parts = (full_name or "").split()
    if not parts:
        return fallback
    if len(parts) == 1:
        return parts[0][:24]
    return f"{parts[0][:24]} {parts[-1][0].upper()}."


def board_name(full_name: Optional[str], hidden: bool, fallback: str = "A guest") -> str:
    return fallback if hidden else first_and_initial(full_name, fallback)
