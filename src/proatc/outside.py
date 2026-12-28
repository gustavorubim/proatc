"""What comes from outside the app: the network, a language model, the page, a file another program may have written."""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any


def read_json(text: str | bytes) -> Any:
    """`json.loads`, which raises ValueError whatever is wrong with the text: brackets opened a hundred thousand times
    over are a RecursionError otherwise, which nobody who reads JSON is ready for."""
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("nested too deeply") from None


def number(value: Any) -> float | None:
    """The number it is, or that is written in it; None when that is none, or without end."""
    try:
        found = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return found if math.isfinite(found) else None
