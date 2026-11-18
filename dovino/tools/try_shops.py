"""Try the generic shop importers (Shopify, WooCommerce, PrestaShop) on census results.

Usage: python tools/try_shops.py out/census_roma.json out/roma_shops_try.json
"""
import json, signal, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dovino.shops import SHOP_FETCHERS, SHOP_IMPORTERS  # noqa: E402

TRIES = {"shopify": ["shopify_vendor", "shopify_title_dash"], "woocommerce": ["woo_store"], "prestashop": ["prestashop"]}


class Timeout(Exception):
    pass


def _alarm(*_):
    raise Timeout()


def main(src: str, dst: str) -> None:
    signal.signal(signal.SIGALRM, _alarm)
    out = {}
    for r in json.loads(Path(src).read_text()):
        shop = r.get("shop")
        if shop not in TRIES:
            continue
        url = r["website"] if shop == "shopify" else (r.get("list_hint") or r["website"])
        best = None
        try:
            signal.alarm(240)
            raw = SHOP_FETCHERS[TRIES[shop][0]](url)
            signal.alarm(0)
            for imp in TRIES[shop]:
                rows = SHOP_IMPORTERS[imp]("x", raw)
                stats = (imp, len(rows), sum(1 for x in rows if x.producer), sum(1 for x in rows if x.price_bottle or x.price_glass),
                         [f"{x.wine} | {x.producer} | {x.vintage} | {x.price_bottle}" for x in rows[:3]])
                if not best or stats[1] > best[1]:
                    best = stats
        except Exception as e:  # noqa: BLE001 - report and move on
            signal.alarm(0)
            best = ("ERR", 0, 0, 0, [str(e)[:120]])
        out[r["name"]] = {"shop": shop, "url": url, "importer": best[0], "rows": best[1], "producer": best[2],
                          "priced": best[3], "sample": best[4], "address": r.get("address"), "type": r.get("type"),
                          "website": r["website"]}
        print(r["name"][:30].ljust(30), shop.ljust(11), best[0].ljust(18), best[1], best[2], best[3], "|",
              (best[4] or [""])[0][:90], flush=True)
        Path(dst).write_text(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
