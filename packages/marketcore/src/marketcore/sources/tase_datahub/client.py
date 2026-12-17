"""TASE Data Hub client: the official index lists and index components.

**Not a `DataSource`** (see `sources/base.py`): it never produces a
`CompanyFundamentals` and is not registered in `sources/registry.py`, like
`sources/fx_rate/` and `sources/yahoo_consensus/`.

What it is for: tools that need the *current* members of a TASE index (Fund 10
needs TA-125 on every run). It fails loudly. Every problem raises
`TaseDataHubError` (or `TaseDataHubAuthError` for a refused key); nothing here falls
back to an old list, because a stale list silently builds the wrong fund.

The Data Hub's exact response field names were not visible from where this was
written, so parsing is deliberately tolerant: it finds the first list of records in
the body and reads each field from a short list of likely names. When a required
field is missing, the error names the keys the server *did* send (never values), so
one probe run (`python -m marketcore.sources.tase_datahub probe`) shows what to adjust.

Configuration, all optional, read from the environment / central secrets file:

* `TASE_DATAHUB_API_KEY` (required) - the app key from the Data Hub portal.
* `TASE_DATAHUB_BASE_URL` - default `https://datawise.tase.co.il`.
* `TASE_DATAHUB_INDICES_PATH`, `TASE_DATAHUB_COMPONENTS_PATH`,
  `TASE_DATAHUB_UNIVERSES_PATH` - route templates; `{index_id}`, `{year}`, `{month}`,
  `{day}` and `{date}` are filled in.
* `TASE_DATAHUB_AUTH_PREFIX` - text put before the key in the `apikey` header
  (default none; some Data Hub products expect `Apikey `).
* `TASE_DATAHUB_LANGUAGE` - the `accept-language` header, default `en-US`. In Hebrew
  (`he-IL`) the hub sends Hebrew symbols, which no price source recognises.

Facts checked against the live hub on 2026-12-17: TA-125 is index 137 and TA-35 is
142; the components route needs `TradeDate=YYYY-MM-DD` (without it the hub answers
HTTP 400); component rows carry securityId, isin, securityName and symbol, no weights.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import Any

import requests

from marketcore.config import get_secret, load_secrets
from marketcore.sources.base import MissingCredentials, SourceUnavailable
from marketcore.sources.tase_datahub.models import (
    IndexComponent,
    IndexComposition,
    IndexInfo,
)

DEFAULT_BASE_URL = "https://datawise.tase.co.il"
DEFAULT_INDICES_PATH = "/api/v2/basic-indices/indices-list"
DEFAULT_COMPONENTS_PATH = (
    "/api/v2/basic-indices/index-components-basic?indexId={index_id}&TradeDate={date}"
)
DEFAULT_UNIVERSES_PATH = "/api/v2/basic-indices/universes-list"
API_KEY_NAME = "TASE_DATAHUB_API_KEY"
DEFAULT_LANGUAGE = "en-US"

_TIMEOUT = 30
# How many earlier days to try when a day has no components (weekend, holiday).
_MAX_DAYS_BACK = 10
_ERROR_BODY_CHARS = 300

# Likely field names, compared case-insensitively.
_INDEX_ID_FIELDS = ("indexId", "indexCode", "indexNumber", "id")
_INDEX_NAME_FIELDS = (
    "indexNameEn",
    "indexEnglishName",
    "indexName",
    "nameEn",
    "englishName",
    "indexShortName",
    "name",
    "indexNameHe",
    "indexHebrewName",
    "nameHe",
)
_SECURITY_ID_FIELDS = ("securityId", "securityNumber", "securityNo", "secId", "id")
_SYMBOL_FIELDS = ("symbol", "securitySymbol", "symbolEn", "tickerSymbol", "ticker")
_SEC_NAME_FIELDS = (
    "securityNameEn",
    "securityName",
    "shortName",
    "securityShortName",
    "companyName",
    "name",
    "securityNameHe",
)
_ISIN_FIELDS = ("isin", "isinCode")
_WEIGHT_FIELDS = ("weight", "indexWeight", "weightPct", "weightPercent", "weight%")
_DATE_FIELDS = ("tradeDate", "date", "asOfDate", "indexDate")


class TaseDataHubError(SourceUnavailable):
    """The Data Hub could not give a usable answer. Never fall back on this."""


class TaseDataHubAuthError(TaseDataHubError, MissingCredentials):
    """The Data Hub refused the key (HTTP 401/403)."""


def normalize_index_name(name: str) -> str:
    """`'TA-125'`, `'ת"א-125'`, `'Tel Aviv 125'` and `'TA125'` all -> `'ta125'`."""
    text = name.strip().lower()
    text = text.replace("tel aviv", "ta").replace("tel-aviv", "ta")
    text = re.sub(r"ת[\"'״׳]{0,2}א", "ta", text)
    return re.sub(r"[\s\-_\"'״׳.]", "", text)


def _field(record: Mapping[str, Any], names: Iterable[str]) -> Any:
    lowered = {str(k).lower(): v for k, v in record.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value not in (None, ""):
            return value
    return None


def _records(body: Any, depth: int = 0) -> list[dict]:
    """The first non-empty list of dicts in the body (searched a few levels deep)."""
    if isinstance(body, list):
        if body and all(isinstance(x, dict) for x in body):
            return body
        return []
    if isinstance(body, dict) and depth < 4:
        for value in body.values():
            found = _records(value, depth + 1)
            if found:
                return found
    return []


def _shape(body: Any) -> str:
    """Describe the body's structure (keys and list lengths), never its values."""
    if isinstance(body, list):
        inner = _shape(body[0]) if body else ""
        return f"list[{len(body)}]{(' of ' + inner) if inner else ''}"
    if isinstance(body, dict):
        return "{" + ", ".join(sorted(map(str, body.keys()))) + "}"
    return type(body).__name__


def last_completed_trading_day(today: date | None = None) -> date:
    """The weekday before `today` (TASE trades Monday to Friday since January 2026).

    Holidays are not known here; `index_components` steps back over a day that
    has no data.
    """
    day = (today or date.today()) - timedelta(days=1)
    while day.weekday() >= 5:  # Saturday, Sunday
        day -= timedelta(days=1)
    return day


def _previous_weekday(day: date) -> date:
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _error_detail(response: Any, secret: str | None) -> str:
    """The hub's own explanation, shortened, with the key removed if it echoed it."""
    text = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            for name in ("message", "Message", "error", "title", "detail", "errors"):
                if body.get(name):
                    text = str(body[name])
                    break
        if not text and body:
            text = str(body)
    except Exception:  # noqa: BLE001 - any unreadable body falls back to text
        text = ""
    if not text:
        text = str(getattr(response, "text", "") or "")
    text = " ".join(text.split())
    if secret:
        text = text.replace(secret, "[key]")
    if len(text) > _ERROR_BODY_CHARS:
        text = text[:_ERROR_BODY_CHARS] + "..."
    return f": {text}" if text else ""


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace("%", "").replace(",", ""))
    except ValueError:
        return None


class TaseDataHubClient:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        session: requests.Session | None = None,
    ):
        load_secrets()
        self._api_key = api_key or get_secret(API_KEY_NAME)
        self._base_url = (
            base_url or os.environ.get("TASE_DATAHUB_BASE_URL") or DEFAULT_BASE_URL
        ).rstrip("/")
        self._auth_prefix = os.environ.get("TASE_DATAHUB_AUTH_PREFIX", "")
        self._language = os.environ.get("TASE_DATAHUB_LANGUAGE") or DEFAULT_LANGUAGE
        self._session = session or requests.Session()

    # --- HTTP -----------------------------------------------------------------

    def _path(self, env_name: str, default: str, **values: Any) -> str:
        template = os.environ.get(env_name) or default
        if template.startswith("http"):
            raise TaseDataHubError(
                f"{env_name} must be a path like /api/v2/..., not a full URL "
                "(set TASE_DATAHUB_BASE_URL for the host)"
            )
        return template.format(**values)

    def get_json(self, path: str) -> Any:
        url = f"{self._base_url}{path}"
        headers = {
            "accept": "application/json",
            "accept-language": self._language,
            "apikey": f"{self._auth_prefix}{self._api_key}",
        }
        try:
            response = self._session.get(url, headers=headers, timeout=_TIMEOUT)
        except requests.RequestException as exc:
            raise TaseDataHubError(
                f"TASE Data Hub request failed for {path}: {type(exc).__name__}"
            ) from None
        if response.status_code in (401, 403):
            raise TaseDataHubAuthError(
                f"TASE Data Hub refused the key (HTTP {response.status_code}) for "
                f"{path}{_error_detail(response, self._api_key)}. Check that "
                f"{API_KEY_NAME} is the key of the portal app that is subscribed "
                "to 'Indices - Basic'."
            )
        if response.status_code != 200:
            raise TaseDataHubError(
                f"TASE Data Hub returned HTTP {response.status_code} for {path}"
                f"{_error_detail(response, self._api_key)}"
            )
        try:
            return response.json()
        except ValueError:
            raise TaseDataHubError(
                f"TASE Data Hub sent a non-JSON answer for {path}"
            ) from None

    # --- endpoints ------------------------------------------------------------

    def indices_list(self) -> list[IndexInfo]:
        path = self._path("TASE_DATAHUB_INDICES_PATH", DEFAULT_INDICES_PATH)
        body = self.get_json(path)
        rows = _records(body)
        indices = []
        for row in rows:
            index_id = _field(row, _INDEX_ID_FIELDS)
            name = _field(row, _INDEX_NAME_FIELDS)
            if index_id is None or name is None:
                continue
            names = {
                str(row[k])
                for k in row
                if k.lower() in {n.lower() for n in _INDEX_NAME_FIELDS} and row[k]
            }
            indices.append(
                IndexInfo(index_id=str(index_id), name=str(name), names=sorted(names))
            )
        if not indices:
            raise TaseDataHubError(
                f"TASE Data Hub indices list had no usable rows; got {_shape(body)}"
            )
        return indices

    def universes_list(self) -> list[dict]:
        path = self._path("TASE_DATAHUB_UNIVERSES_PATH", DEFAULT_UNIVERSES_PATH)
        body = self.get_json(path)
        rows = _records(body)
        if not rows:
            raise TaseDataHubError(
                f"TASE Data Hub universes list was empty; got {_shape(body)}"
            )
        return rows

    def resolve_index(self, index: str | int) -> IndexInfo:
        """Find an index by its number or by name ('TA-125', 'ת"א-125', 'TA125')."""
        indices = self.indices_list()
        if isinstance(index, int) or str(index).strip().isdigit():
            wanted_id = str(index).strip()
            for info in indices:
                if info.index_id == wanted_id:
                    return info
            raise TaseDataHubError(f"TASE Data Hub has no index with id {wanted_id}")

        wanted = normalize_index_name(str(index))
        matches = [
            info
            for info in indices
            if any(normalize_index_name(n) == wanted for n in (info.name, *info.names))
        ]
        unique = {info.index_id: info for info in matches}
        if len(unique) == 1:
            return next(iter(unique.values()))
        if not unique:
            sample = ", ".join(sorted(info.name for info in indices)[:40])
            raise TaseDataHubError(
                f"TASE Data Hub has no index named {index!r}. Some names it has: {sample}"
            )
        found = ", ".join(f"{i.name} ({i.index_id})" for i in unique.values())
        raise TaseDataHubError(f"index name {index!r} is ambiguous: {found}")

    def index_components(
        self, index: str | int, as_of: date | None = None
    ) -> IndexComposition:
        """Members of an index on the last completed trading day (or on `as_of`).

        A day with no data (weekend, holiday) steps back one weekday, up to
        ten times. Raises on any other problem; never returns an empty list.
        """
        info = self.resolve_index(index)
        requested = as_of or last_completed_trading_day()
        day = requested
        tried: list[str] = []
        for _ in range(_MAX_DAYS_BACK):
            path = self._path(
                "TASE_DATAHUB_COMPONENTS_PATH",
                DEFAULT_COMPONENTS_PATH,
                index_id=info.index_id,
                year=day.year,
                month=day.month,
                day=day.day,
                date=day.isoformat(),
            )
            body = self.get_json(path)
            rows = _records(body)
            if rows:
                break
            tried.append(day.isoformat())
            day = _previous_weekday(day)
        else:
            raise TaseDataHubError(
                f"TASE Data Hub returned no components for {info.name} "
                f"({info.index_id}) on any of {', '.join(tried)}; "
                f"last answer was {_shape(body)}"
            )

        components = []
        for row in rows:
            security_id = _field(row, _SECURITY_ID_FIELDS)
            symbol = _field(row, _SYMBOL_FIELDS)
            if security_id is None and symbol is None:
                raise TaseDataHubError(
                    "TASE Data Hub component rows have no security number or symbol; "
                    f"row keys: {sorted(map(str, row.keys()))}"
                )
            components.append(
                IndexComponent(
                    security_id=None if security_id is None else str(security_id),
                    symbol=None if symbol is None else str(symbol).strip(),
                    name=_field(row, _SEC_NAME_FIELDS),
                    isin=_field(row, _ISIN_FIELDS),
                    weight=_to_float(_field(row, _WEIGHT_FIELDS)),
                )
            )

        trade_date = _field(rows[0], _DATE_FIELDS)
        if trade_date is None and isinstance(body, dict):
            trade_date = _field(body, _DATE_FIELDS)
        return IndexComposition(
            index_id=info.index_id,
            index_name=info.name,
            requested_for=requested,
            trade_date=day.isoformat() if trade_date is None else str(trade_date),
            components=components,
        )
