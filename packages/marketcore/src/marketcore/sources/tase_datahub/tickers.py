"""TASE security number (or ISIN) -> the tickers Twelve Data and Yahoo recognise.

Built live from the TASE Data Hub on every run (with a short cache), never from a
hand-kept table. A hand-kept table goes stale and, as Fund 10's showed in December
2026, can hold wrong tickers that look verified.

How it works: the Data Hub's index-components route gives, for every member, its
security number, ISIN and English symbol (with `accept-language: en-US`). The same
symbol is what both price sources use:

* Twelve Data: `symbol=LUMI` with `exchange=TASE`
* Yahoo: `LUMI.TA`

A security that is in none of the lookup indices cannot be converted, and the lookup
says so loudly (`TaseTickerError`) instead of guessing.

What the lookup can reach: the "Indices - Basic" Data Hub product covers index
members only. ETFs, bonds and foreign shares held at a broker are not members of any
share index, so they stay unmapped unless a securities route is configured
(`TASE_DATAHUB_SECURITIES_PATH`, for a Data Hub product that lists all traded
securities). That route is off by default because it has not been checked against
the live hub.

Settings (environment / central secrets file, all optional):

* `TASE_DATAHUB_LOOKUP_INDICES` - comma-separated index names or numbers. The first
  one must load; the others widen the lookup and are skipped (and named in any error)
  if the hub can't give them. Default `TA-125,TA-SME60,TA-All Share`.
* `TASE_DATAHUB_SECURITIES_PATH` - optional route listing all securities; `{date}`,
  `{year}`, `{month}`, `{day}` are filled in.
* `TASE_DATAHUB_LOOKUP_CACHE_HOURS` - how long a built lookup is reused, default 6
  (0 turns the cache off). Kept under `cache_dir()/tase_datahub/`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from marketcore.config import cache_dir, load_secrets
from marketcore.sources.tase_datahub.client import (
    _ISIN_FIELDS,
    _SEC_NAME_FIELDS,
    _SECURITY_ID_FIELDS,
    _SYMBOL_FIELDS,
    TaseDataHubClient,
    TaseDataHubError,
    _field,
    _records,
    _shape,
    last_completed_trading_day,
)

logger = logging.getLogger(__name__)

DEFAULT_LOOKUP_INDICES = ("TA-125", "TA-SME60", "TA-All Share")
DEFAULT_CACHE_HOURS = 6.0
TWELVEDATA_EXCHANGE = "TASE"
_CACHE_VERSION = 1

# English TASE symbols: capital letters and digits, sometimes a dot or dash.
_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")


class TaseTicker(BaseModel):
    """One TASE security and the tickers the price sources use for it."""

    model_config = ConfigDict(frozen=True)

    security_id: str
    symbol: str
    isin: str | None = None
    name: str | None = None
    found_in: str = ""

    @property
    def twelvedata_symbol(self) -> str:
        """Pass with `exchange=TASE` (`twelvedata_exchange`)."""
        return self.symbol

    @property
    def twelvedata_exchange(self) -> str:
        return TWELVEDATA_EXCHANGE

    @property
    def yahoo_symbol(self) -> str:
        return f"{self.symbol}.TA"

    @property
    def ticker(self) -> str:
        """The `SYMBOL.TA` form most tools here use (same as Yahoo's)."""
        return self.yahoo_symbol


class TaseTickerError(TaseDataHubError):
    """Some securities could not be converted. Never price them by guesswork."""

    def __init__(self, message: str, unmapped: list[str]):
        super().__init__(message)
        self.unmapped = unmapped


def normalize_security_id(value: Any) -> str:
    """'0604611', 604611 and ' 604611 ' -> '604611'. ISINs are upper-cased."""
    text = str(value).strip()
    if text.isdigit():
        return str(int(text))
    return text.upper()


def _lookup_indices() -> list[str]:
    raw = os.environ.get("TASE_DATAHUB_LOOKUP_INDICES", "")
    names = [part.strip() for part in raw.split(",") if part.strip()]
    return names or list(DEFAULT_LOOKUP_INDICES)


def _cache_hours() -> float:
    raw = os.environ.get("TASE_DATAHUB_LOOKUP_CACHE_HOURS")
    if raw is None or not raw.strip():
        return DEFAULT_CACHE_HOURS
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_CACHE_HOURS


class TaseTickerLookup:
    """Converts TASE security numbers / ISINs to tickers, live from the Data Hub.

    >>> lookup = TaseTickerLookup()
    >>> lookup.resolve(["604611", "1081124"])["604611"].yahoo_symbol
    'LUMI.TA'
    """

    def __init__(
        self,
        client: TaseDataHubClient | None = None,
        *,
        indices: Iterable[str] | None = None,
        cache_hours: float | None = None,
        cache_path: Path | None = None,
        today: date | None = None,
    ):
        load_secrets()
        self._client = client
        self._indices = list(indices) if indices else _lookup_indices()
        self._cache_hours = _cache_hours() if cache_hours is None else cache_hours
        self._cache_path = cache_path
        self._today = today
        self._by_key: dict[str, TaseTicker] | None = None
        self._loaded: list[str] = []
        self._skipped: list[str] = []
        self._problems: list[str] = []

    # --- building ---------------------------------------------------------------

    def _get_client(self) -> TaseDataHubClient:
        if self._client is None:
            self._client = TaseDataHubClient()
        return self._client

    def _cache_file(self) -> Path:
        if self._cache_path is not None:
            return self._cache_path
        label = re.sub(r"[^a-z0-9]+", "-", "_".join(self._indices).lower()).strip("-")
        return cache_dir() / "tase_datahub" / f"tickers-{label}.json"

    def _read_cache(self) -> bool:
        if self._cache_hours <= 0:
            return False
        path = self._cache_file()
        try:
            age_hours = (time.time() - path.stat().st_mtime) / 3600
            if age_hours > self._cache_hours:
                return False
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if (
            data.get("version") != _CACHE_VERSION
            or data.get("indices") != self._indices
        ):
            return False
        try:
            entries = [TaseTicker(**row) for row in data["entries"]]
        except (KeyError, TypeError, ValueError):
            return False
        self._index(entries)
        self._loaded = list(data.get("loaded", []))
        self._skipped = list(data.get("skipped", []))
        self._problems = list(data.get("problems", []))
        return True

    def _write_cache(self, entries: list[TaseTicker]) -> None:
        if self._cache_hours <= 0:
            return
        path = self._cache_file()
        data = {
            "version": _CACHE_VERSION,
            "indices": self._indices,
            "loaded": self._loaded,
            "skipped": self._skipped,
            "problems": self._problems,
            "entries": [entry.model_dump() for entry in entries],
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            logger.warning("Could not write the ticker lookup cache %s: %s", path, exc)

    def _index(self, entries: list[TaseTicker]) -> None:
        by_key: dict[str, TaseTicker] = {}
        for entry in entries:
            by_key.setdefault(entry.security_id, entry)
            if entry.isin:
                by_key.setdefault(entry.isin.upper(), entry)
        self._by_key = by_key

    def _add(
        self,
        entries: dict[str, TaseTicker],
        security_id: Any,
        symbol: Any,
        isin: Any,
        name: Any,
        found_in: str,
    ) -> None:
        if security_id is None:
            return
        key = normalize_security_id(security_id)
        if key in entries:
            return
        text = "" if symbol is None else str(symbol).strip().upper()
        if not _SYMBOL_RE.match(text):
            # Hebrew or empty symbol: unusable by both price sources. Remember why,
            # so the error for this security says so instead of "not found".
            reason = "no symbol" if not text else "a non-English symbol"
            self._problems.append(f"{key}: the hub sent {reason} ({found_in})")
            return
        entries[key] = TaseTicker(
            security_id=key,
            symbol=text,
            isin=None if not isin else str(isin).strip().upper(),
            name=None if name is None else str(name),
            found_in=found_in,
        )

    def _build(self) -> None:
        client = self._get_client()
        entries: dict[str, TaseTicker] = {}
        self._loaded, self._skipped, self._problems = [], [], []
        for position, index in enumerate(self._indices):
            try:
                composition = client.index_components(
                    index, as_of=last_completed_trading_day(self._today)
                )
            except TaseDataHubError as exc:
                if position == 0:
                    raise TaseDataHubError(
                        f"Could not build the TASE ticker lookup from {index}: {exc}"
                    ) from exc
                self._skipped.append(f"{index} ({exc})")
                logger.warning("Ticker lookup: skipped %s: %s", index, exc)
                continue
            label = f"{composition.index_name} {composition.trade_date or ''}".strip()
            self._loaded.append(label)
            for member in composition.components:
                self._add(
                    entries,
                    member.security_id,
                    member.symbol,
                    member.isin,
                    member.name,
                    composition.index_name,
                )

        securities_path = os.environ.get("TASE_DATAHUB_SECURITIES_PATH")
        if securities_path:
            self._add_securities(client, securities_path, entries)

        found = list(entries.values())
        self._index(found)
        self._write_cache(found)

    def _add_securities(
        self, client: TaseDataHubClient, template: str, entries: dict[str, TaseTicker]
    ) -> None:
        day = last_completed_trading_day(self._today)
        try:
            path = template.format(
                date=day.isoformat(), year=day.year, month=day.month, day=day.day
            )
            body = client.get_json(path)
        except (TaseDataHubError, KeyError, IndexError) as exc:
            self._skipped.append(f"securities list ({exc})")
            return
        rows = _records(body)
        if not rows:
            self._skipped.append(f"securities list (no rows; got {_shape(body)})")
            return
        self._loaded.append(f"securities list {day.isoformat()}")
        for row in rows:
            self._add(
                entries,
                _field(row, _SECURITY_ID_FIELDS),
                _field(row, _SYMBOL_FIELDS),
                _field(row, _ISIN_FIELDS),
                _field(row, _SEC_NAME_FIELDS),
                "securities list",
            )

    def _ensure(self, refresh: bool = False) -> dict[str, TaseTicker]:
        if refresh or self._by_key is None:
            if refresh or not self._read_cache():
                self._build()
        assert self._by_key is not None
        return self._by_key

    # --- public -----------------------------------------------------------------

    @property
    def sources(self) -> list[str]:
        """What the lookup was built from (index name and trade date per entry)."""
        self._ensure()
        return list(self._loaded)

    def get(self, security: Any) -> TaseTicker | None:
        """The ticker for one security number or ISIN, or `None` if not found."""
        return self._ensure().get(normalize_security_id(security))

    def resolve(
        self, securities: Iterable[Any], *, refresh: bool = False
    ) -> dict[str, TaseTicker]:
        """Tickers for every security; raises `TaseTickerError` naming any it can't map.

        Keys of the result are the inputs as given (stripped).
        """
        by_key = self._ensure(refresh=refresh)
        wanted = [str(s).strip() for s in securities if str(s).strip()]
        found: dict[str, TaseTicker] = {}
        missing: list[str] = []
        for raw in wanted:
            entry = by_key.get(normalize_security_id(raw))
            if entry is None:
                missing.append(raw)
            else:
                found[raw] = entry

        if missing and not refresh and self._cache_hours > 0:
            # A cached lookup may predate an index change: rebuild once, live.
            return self.resolve(wanted, refresh=True)

        if missing:
            raise TaseTickerError(self._explain(missing), missing)
        return found

    def _explain(self, missing: list[str]) -> str:
        problems = {
            line.split(":", 1)[0]: line
            for line in self._problems
            if line.split(":", 1)[0] in {normalize_security_id(m) for m in missing}
        }
        lines = [
            f"{len(missing)} TASE securities could not be converted to a ticker: "
            + ", ".join(missing)
            + ".",
            "Looked in: " + ("; ".join(self._loaded) or "nothing") + ".",
        ]
        if problems:
            lines.append("The hub had them but: " + "; ".join(problems.values()) + ".")
        if self._skipped:
            lines.append("Could not load: " + "; ".join(self._skipped) + ".")
        lines.append(
            "A security outside these indices (an ETF, a bond, a foreign share, or a "
            "share that left the index) is not covered by the 'Indices - Basic' "
            "product. Check the security number, or widen "
            "TASE_DATAHUB_LOOKUP_INDICES / set TASE_DATAHUB_SECURITIES_PATH."
        )
        return " ".join(lines)
