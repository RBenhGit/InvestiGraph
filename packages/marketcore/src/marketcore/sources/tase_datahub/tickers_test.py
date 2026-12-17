import os
from datetime import date
from unittest.mock import patch

import pytest

from marketcore import config
from marketcore.sources.tase_datahub import (
    TaseDataHubClient,
    TaseDataHubError,
    TaseTickerError,
    TaseTickerLookup,
    normalize_security_id,
)
from marketcore.sources.tase_datahub.__main__ import main as cli_main

KEY = "test-hub-key-456"
TODAY = date(2026, 12, 17)

INDICES = {
    "result": [
        {"indexId": 142, "indexNameEn": "TA-35"},
        {"indexId": 137, "indexNameEn": "TA-125"},
        {"indexId": 147, "indexNameEn": "TA-SME60"},
    ]
}

TA125 = {
    "result": [
        {
            "securityId": 604611,
            "isin": "IL0006046119",
            "securityName": "Bank Leumi",
            "symbol": "LUMI",
        },
        {
            "securityId": 1081124,
            "isin": "IL0010811243",
            "securityName": "Elbit Systems",
            "symbol": "ESLT",
        },
        {
            "securityId": 1159029,
            "isin": "IL0011590291",
            "securityName": "TASE",
            "symbol": "TASE",
        },
    ]
}

SME60 = {
    "result": [
        {"securityId": 224014, "isin": "IL0002240146", "symbol": "CLIS"},
        {"securityId": 777777, "isin": "IL0007777770", "symbol": "דוגמה"},
    ]
}


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append((url, headers))
        for fragment, response in self.routes.items():
            if fragment in url:
                return response
        return FakeResponse(404, {"message": "not found"})


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    config._reset_for_tests()
    monkeypatch.chdir(tmp_path)
    with patch.dict(
        os.environ,
        {
            "MARKETCORE_ENV_FILE": str(tmp_path / "none.env"),
            "MARKETCORE_CACHE_DIR": str(tmp_path / "cache"),
            "TASE_DATAHUB_API_KEY": KEY,
        },
        clear=True,
    ):
        yield
    config._reset_for_tests()


def _routes(**extra):
    routes = {
        "indices-list": FakeResponse(200, INDICES),
        "indexId=137": FakeResponse(200, TA125),
        "indexId=147": FakeResponse(200, SME60),
    }
    routes.update(extra)
    return routes


def _lookup(routes=None, **kwargs):
    session = FakeSession(routes or _routes())
    client = TaseDataHubClient(session=session)
    kwargs.setdefault("indices", ["TA-125", "TA-SME60"])
    kwargs.setdefault("today", TODAY)
    return TaseTickerLookup(client, **kwargs), session


def test_security_numbers_become_twelvedata_and_yahoo_tickers():
    lookup, session = _lookup()
    found = lookup.resolve(["604611", "1081124"])
    leumi = found["604611"]
    assert leumi.twelvedata_symbol == "LUMI"
    assert leumi.twelvedata_exchange == "TASE"
    assert leumi.yahoo_symbol == "LUMI.TA"
    assert leumi.ticker == "LUMI.TA"
    assert found["1081124"].symbol == "ESLT"
    # asked for the last completed trading day, in English
    component_calls = [u for u, _ in session.calls if "index-components" in u]
    assert all("TradeDate=2026-12-16" in u for u in component_calls)
    assert all(h["accept-language"] == "en-US" for _, h in session.calls)


def test_isin_and_padded_numbers_work_too():
    lookup, _ = _lookup()
    assert lookup.get("IL0006046119").symbol == "LUMI"
    assert lookup.get("il0006046119").symbol == "LUMI"
    assert lookup.get("0604611").symbol == "LUMI"
    assert lookup.get(604611).symbol == "LUMI"
    assert normalize_security_id(" 001159029 ") == "1159029"


def test_member_of_a_wider_index_is_found():
    lookup, _ = _lookup()
    entry = lookup.resolve(["224014"])["224014"]
    assert entry.symbol == "CLIS"
    assert entry.found_in == "TA-SME60"


def test_unknown_security_fails_loudly_and_says_why():
    lookup, _ = _lookup()
    with pytest.raises(TaseTickerError) as info:
        lookup.resolve(["604611", "1144575"])
    text = str(info.value)
    assert info.value.unmapped == ["1144575"]
    assert "1144575" in text
    assert "TA-125" in text and "TA-SME60" in text
    assert "ETF" in text
    assert KEY not in text


def test_non_english_symbol_is_not_used_and_is_explained():
    lookup, _ = _lookup()
    with pytest.raises(TaseTickerError, match="non-English symbol"):
        lookup.resolve(["777777"])


def test_optional_index_that_fails_is_named_in_the_error():
    routes = _routes()
    del routes["indexId=147"]  # SME60 answers 404
    lookup, _ = _lookup(routes)
    assert lookup.resolve(["604611"])["604611"].symbol == "LUMI"
    with pytest.raises(TaseTickerError) as info:
        lookup.resolve(["224014"])
    assert "Could not load: TA-SME60" in str(info.value)


def test_first_index_must_load():
    routes = _routes()
    routes["indexId=137"] = FakeResponse(400, {"message": "bad TradeDate"})
    lookup, _ = _lookup(routes)
    with pytest.raises(TaseDataHubError, match="bad TradeDate"):
        lookup.resolve(["604611"])


def test_unknown_index_name_is_skipped_unless_it_is_the_first():
    lookup, _ = _lookup(indices=["TA-125", "TA-Nothing"])
    assert lookup.resolve(["604611"])
    lookup, _ = _lookup(indices=["TA-Nothing"])
    with pytest.raises(TaseDataHubError, match="TA-Nothing"):
        lookup.resolve(["604611"])


def test_cache_is_reused_then_refreshed_once_for_a_missing_security(tmp_path):
    lookup, first = _lookup()
    lookup.resolve(["604611"])
    calls_after_build = len(first.calls)
    assert (tmp_path / "cache" / "tase_datahub").is_dir()

    # A second run within the cache time makes no hub calls for known securities.
    second_lookup, second = _lookup()
    assert second_lookup.resolve(["1081124"])["1081124"].symbol == "ESLT"
    assert second.calls == []

    # A security missing from the cache triggers one live rebuild, then fails.
    with pytest.raises(TaseTickerError):
        second_lookup.resolve(["1144575"])
    assert len(second.calls) == calls_after_build


def test_cache_off_and_stale_cache_go_to_the_hub(tmp_path):
    lookup, _ = _lookup(cache_hours=0)
    lookup.resolve(["604611"])
    assert not (tmp_path / "cache" / "tase_datahub").exists()

    _lookup()[0].resolve(["604611"])
    cache_file = next((tmp_path / "cache" / "tase_datahub").iterdir())
    old = cache_file.stat().st_mtime - 7 * 3600
    os.utime(cache_file, (old, old))
    stale, session = _lookup()
    stale.resolve(["604611"])
    assert session.calls  # older than 6 hours: rebuilt


def test_lookup_indices_and_securities_route_from_settings():
    securities = {
        "result": [{"securityId": 1144575, "symbol": "TCH.F85", "isin": "IL0011445751"}]
    }
    with patch.dict(
        os.environ,
        {
            "TASE_DATAHUB_LOOKUP_INDICES": "TA-125",
            "TASE_DATAHUB_SECURITIES_PATH": "/api/v1/securities/{date}",
        },
    ):
        session = FakeSession(
            _routes(**{"/api/v1/securities/2026-12-16": FakeResponse(200, securities)})
        )
        lookup = TaseTickerLookup(
            TaseDataHubClient(session=session), today=TODAY, cache_hours=0
        )
        entry = lookup.resolve(["1144575"])["1144575"]
    assert entry.yahoo_symbol == "TCH.F85.TA"
    assert entry.found_in == "securities list"
    assert not any("indexId=147" in u for u, _ in session.calls)


def test_cli_prints_tickers_and_never_the_key(capsys):
    session = FakeSession(_routes())
    with patch(
        "marketcore.sources.tase_datahub.tickers.TaseDataHubClient",
        lambda: TaseDataHubClient(session=session),
    ):
        assert cli_main(["tickers", "604611", "--refresh"]) == 0
        out = capsys.readouterr().out
        assert "604611: LUMI  twelvedata=LUMI exchange=TASE  yahoo=LUMI.TA" in out
        assert cli_main(["tickers", "999999"]) == 1
        out += capsys.readouterr().out
    assert "FAIL" in out
    assert KEY not in out
