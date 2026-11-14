"""Measures extraction quality without a hand-labelled ground truth.

- Grounding (precision proxy): every extracted row must be traceable to the
  source text: wine words, producer words and price must all appear there.
- Coverage (recall proxy): price tokens found in the source vs rows extracted.
"""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from .importers import pdf_to_text
from .textutil import norm_tokens, strip_accents


def source_text(raw: bytes, is_pdf: bool, scope_id: str | None = None, keep_scripts: bool = False) -> str:
    if is_pdf:
        return pdf_to_text(raw)
    if keep_scripts:            # data embedded in a <script> (EnoWeb, Minerale)
        return raw.decode("utf-8", errors="replace")
    s = BeautifulSoup(raw.decode("utf-8", errors="replace"), "lxml")
    for t in s(["script", "style", "noscript"]):
        t.decompose()
    if scope_id and s.find(id=scope_id):
        s = s.find(id=scope_id)
    return s.get_text(" ")


def _fmt_prices(p: float) -> list[str]:
    i = int(p)
    out = [f"{p:.2f}".replace(".", ","), f"{p:.2f}", f"{p:g}"]
    if p == i:
        out.append(str(i))
        if i >= 1000:                       # "1.245 €" (Italian thousands separator)
            out.append(f"{i:,}".replace(",", "."))
    return out


def grounding(rows: list[dict], text: str) -> dict:
    norm = " ".join(norm_tokens(text))
    plain = strip_accents(text.lower())
    ok, bad = 0, []
    for r in rows:
        missing = []
        for fld in ("wine", "producer"):
            toks = norm_tokens(r.get(fld) or "")
            if toks and not all(t in norm for t in toks):
                missing.append(fld)
        price = r["price_bottle"] or r["price_glass"]
        if price is not None and not any(re.search(rf"(?<![\d,.]){re.escape(x)}(?![\d])", plain)
                                         for x in _fmt_prices(price)):
            missing.append("price")
        if missing:
            bad.append({"row": r["raw"], "missing": missing})
        else:
            ok += 1
    return {"rows": len(rows), "grounded": ok, "ungrounded": bad}


def coverage(rows: list[dict], text: str, is_pdf: bool) -> dict:
    if is_pdf:
        expected = len(re.findall(r"€\s*\d", text))
    else:
        expected = None   # HTML: counted from structural price elements by the importer itself
    return {"rows": len(rows), "price_tokens_in_source": expected}
