"""Common row format: every importer produces a list of WineRow."""
from __future__ import annotations

from dataclasses import dataclass, asdict, field


@dataclass
class WineRow:
    venue_id: str
    section: str            # e.g. "Rossi", "Bollicine"
    wine: str               # denomination + label as written
    producer: str | None
    vintage: int | None
    format_ml: int          # 750 unless stated otherwise
    price_bottle: float | None = None   # on-site bottle price
    price_glass: float | None = None
    region: str | None = None
    grapes: str | None = None
    raw: str = ""           # source text the row came from (for audits)
    flags: list[str] = field(default_factory=list)

    def key(self) -> tuple:
        """Identity of a row inside one venue's list (used for diffs)."""
        return (self.wine.lower(), (self.producer or "").lower(), self.vintage, self.format_ml)

    def to_dict(self) -> dict:
        return asdict(self)
