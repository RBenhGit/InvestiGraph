"""Check the TASE Data Hub setup without printing any key.

    python -m marketcore.sources.tase_datahub probe TA-35 TA-125
    python -m marketcore.sources.tase_datahub tickers 604611 1081124

Prints, for each call: the route, whether it worked, the shape of the answer (field
names and counts, never the key) and, for components, how many members and the first
few symbols. Exit code 0 only if every index resolved and returned members.
"""

from __future__ import annotations

import argparse
import sys

from marketcore.config import env_file_path, load_secrets
from marketcore.sources.base import MissingCredentials
from marketcore.sources.tase_datahub.client import (
    TaseDataHubClient,
    TaseDataHubError,
    _records,
    _shape,
)


def probe(index_names: list[str]) -> int:
    loaded = load_secrets()
    print(
        f"central secrets file: {env_file_path()} ({'loaded' if loaded else 'not found'})"
    )
    try:
        client = TaseDataHubClient()
    except MissingCredentials as exc:
        print(f"FAIL: {exc}")
        return 2

    ok = True
    try:
        indices = client.indices_list()
        print(f"indices-list: OK, {len(indices)} indices")
        ta = [i for i in indices if "125" in i.name or "35" in i.name]
        for info in ta[:12]:
            print(f"  {info.index_id}: {info.name}")
    except TaseDataHubError as exc:
        print(f"indices-list: FAIL: {exc}")
        return 1

    for name in index_names:
        try:
            comp = client.index_components(name)
        except TaseDataHubError as exc:
            print(f"{name}: FAIL: {exc}")
            ok = False
            continue
        symbols = ", ".join(
            c.symbol or c.security_id or "?" for c in comp.components[:5]
        )
        weights = [c.weight for c in comp.components if c.weight is not None]
        total = f", weights sum {sum(weights):.2f}" if weights else ""
        print(
            f"{name}: OK, index {comp.index_id} '{comp.index_name}', "
            f"{len(comp.components)} members, trade date {comp.trade_date}{total}; "
            f"first: {symbols}"
        )
        missing_symbol = sum(1 for c in comp.components if not c.symbol)
        if missing_symbol:
            print(f"  note: {missing_symbol} members have no symbol field")
    return 0 if ok else 1


def shape(path: str) -> int:
    client = TaseDataHubClient()
    try:
        body = client.get_json(path)
    except TaseDataHubError as exc:
        print(f"FAIL: {exc}")
        return 1
    rows = _records(body)
    print(f"shape: {_shape(body)}")
    if rows:
        print(f"record keys: {sorted(map(str, rows[0].keys()))}")
    return 0


def tickers(securities: list[str], refresh: bool) -> int:
    """Print the Twelve Data and Yahoo tickers for security numbers or ISINs."""
    from marketcore.sources.tase_datahub.tickers import (
        TaseTickerError,
        TaseTickerLookup,
    )

    try:
        lookup = TaseTickerLookup()
        found = lookup.resolve(securities, refresh=refresh)
    except TaseTickerError as exc:
        print(f"FAIL: {exc}")
        return 1
    except (TaseDataHubError, MissingCredentials) as exc:
        print(f"FAIL: {exc}")
        return 2
    print("built from: " + "; ".join(lookup.sources))
    for raw, entry in found.items():
        print(
            f"{raw}: {entry.symbol}  twelvedata={entry.twelvedata_symbol} "
            f"exchange={entry.twelvedata_exchange}  yahoo={entry.yahoo_symbol}  "
            f"({entry.name or '-'}, {entry.found_in})"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m marketcore.sources.tase_datahub")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("probe", help="check indices-list and index components")
    p.add_argument("indices", nargs="*", default=["TA-35", "TA-125"])
    s = sub.add_parser("shape", help="show field names of one route (no values)")
    s.add_argument("path", help="route, e.g. /api/v2/basic-indices/indices-list")
    t = sub.add_parser("tickers", help="security number or ISIN -> tickers")
    t.add_argument("securities", nargs="+")
    t.add_argument("--refresh", action="store_true", help="ignore the cache")
    args = parser.parse_args(argv)
    if args.command == "probe":
        return probe(args.indices)
    if args.command == "tickers":
        return tickers(args.securities, args.refresh)
    return shape(args.path)


if __name__ == "__main__":
    sys.exit(main())
