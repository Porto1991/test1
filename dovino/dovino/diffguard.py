"""Steps 3-4 of the brief: import only meaningful changes, block suspicious ones."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Diff:
    added: list[dict] = field(default_factory=list)
    removed: list[dict] = field(default_factory=list)
    price_changed: list[tuple[dict, dict]] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.price_changed)

    def summary(self) -> str:
        return f"+{len(self.added)} -{len(self.removed)} ~{len(self.price_changed)} prezzi"


def _key(r: dict) -> tuple:
    return (r["section"], r["wine"].lower(), (r["producer"] or "").lower(), r["vintage"], r["format_ml"])


def diff_rows(old: list[dict], new: list[dict]) -> Diff:
    """Compares extracted rows, not page bytes: a changed nav menu is not a change."""
    o = {_key(r): r for r in old}
    n = {_key(r): r for r in new}
    d = Diff()
    for k, r in n.items():
        if k not in o:
            d.added.append(r)
        elif (r["price_bottle"], r["price_glass"]) != (o[k]["price_bottle"], o[k]["price_glass"]):
            d.price_changed.append((o[k], r))
    d.removed = [r for k, r in o.items() if k not in n]
    return d


def suspicious(old: list[dict], new: list[dict], diff: Diff, labels_only: bool = False) -> str | None:
    """Returns a reason to block the update, or None if it looks sane."""
    if not old:
        return None if new else "prima importazione vuota"
    if not new:
        return f"zero bottiglie (prima {len(old)})"
    if len(new) < 0.5 * len(old):
        return f"bottiglie dimezzate: {len(old)} -> {len(new)}"
    if len(diff.removed) > 0.6 * len(old):
        return f"rimosso il {len(diff.removed) * 100 // len(old)}% della carta"
    priced = [r for r in new if r["price_bottle"] or r["price_glass"]]
    if not labels_only and len(priced) < 0.5 * len(new):
        return "più di metà delle righe senza prezzo"
    return None
