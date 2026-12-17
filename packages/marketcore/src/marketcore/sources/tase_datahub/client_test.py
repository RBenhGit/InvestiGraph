import os
from datetime import date
from unittest.mock import patch

import pytest

from marketcore import config
from marketcore.sources.base import MissingCredentials, SourceUnavailable
from marketcore.sources.tase_datahub import (
    TaseDataHubAuthError,
    TaseDataHubClient,
    TaseDataHubError,
    normalize_index_name,
)
from marketcore.sources.tase_datahub.__main__ import main as cli_main

KEY = "test-hub-key-123"

INDICES = {
    "indicesList": {
        "result": [
            {"indexId": 142, "indexName": 'ת"א-35', "indexNameEn": "TA-35"},
            {"indexId": 137, "indexName": 'ת"א-125', "indexNameEn": "TA-125"},
            {"indexId": 166, "indexName": 'ת"א-125 דולרי', "indexNameEn": "TA-125 USD"},
        ],
        "total": 3,
    }
}

COMPONENTS = {
    "indexComponents": {
        "result": [
            {
                "tradeDate": "2026-12-16T00:00:00",
                "securityId": 604611,
                "symbol": "LUMI",
                "securityName": "לאומי",
                "isin": "IL0006046119",
                "weight": 7.81,
            },
            {
                "tradeDate": "2026-12-16T00:00:00",
                "securityId": 662577,
                "symbol": "POLI",
                "securityName": "פועלים",
                "isin": "IL0006625771",
                "weight": "6.40",
            },
        ]
    }
}


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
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
        return FakeResponse(404, {})


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    config._reset_for_tests()
    monkeypatch.chdir(tmp_path)
    with patch.dict(
        os.environ,
        {
            "MARKETCORE_ENV_FILE": str(tmp_path / "none.env"),
            "TASE_DATAHUB_API_KEY": KEY,
        },
        clear=True,
    ):
        yield
    config._reset_for_tests()


def _client(routes):
    session = FakeSession(routes)
    return TaseDataHubClient(session=session), session


def _ok():
    return {
        "indices-list": FakeResponse(200, INDICES),
        "index-components-basic": FakeResponse(200, COMPONENTS),
    }


@pytest.mark.parametrize(
    "name", ["TA-125", "TA125", "ta 125", 'ת"א-125', "ת״א 125", "Tel Aviv 125"]
)
def test_normalize_index_name_variants(name):
    assert normalize_index_name(name) == "ta125"


def test_components_by_name_resolves_id_from_indices_list():
    client, session = _client(_ok())
    comp = client.index_components("TA-125")
    assert comp.index_id == "137"
    assert comp.index_name == "TA-125"
    assert [c.symbol for c in comp.components] == ["LUMI", "POLI"]
    assert comp.components[0].ticker == "LUMI.TA"
    assert comp.components[1].weight == 6.40
    assert comp.trade_day() == date(2026, 12, 16)
    assert "indexId=137" in session.calls[-1][0]


def test_hebrew_name_and_numeric_id_resolve_to_the_same_index():
    client, _ = _client(_ok())
    assert client.resolve_index('ת"א-35').index_id == "142"
    assert client.resolve_index(142).name == "TA-35"
    assert client.resolve_index("142").index_id == "142"


def test_sends_key_in_apikey_header_only():
    client, session = _client(_ok())
    client.indices_list()
    url, headers = session.calls[0]
    assert headers["apikey"] == KEY
    assert KEY not in url
    assert url == "https://datawise.tase.co.il/api/v2/basic-indices/indices-list"


def test_auth_prefix_and_routes_are_configurable():
    with patch.dict(
        os.environ,
        {
            "TASE_DATAHUB_AUTH_PREFIX": "Apikey ",
            "TASE_DATAHUB_BASE_URL": "https://hub.example",
            "TASE_DATAHUB_COMPONENTS_PATH": "/v1/c/{index_id}/{year}/{month}/{day}",
        },
    ):
        client, session = _client(
            {
                "indices-list": FakeResponse(200, INDICES),
                "/v1/c/": FakeResponse(200, COMPONENTS),
            }
        )
        client.index_components("TA-35", as_of=date(2026, 12, 17))
    url, headers = session.calls[-1]
    assert url == "https://hub.example/v1/c/142/2026/12/17"
    assert headers["apikey"] == f"Apikey {KEY}"


def test_full_url_in_path_setting_is_refused():
    with patch.dict(
        os.environ, {"TASE_DATAHUB_INDICES_PATH": "https://datawise.tase.co.il/x"}
    ):
        client, _ = _client(_ok())
        with pytest.raises(TaseDataHubError, match="not a full URL"):
            client.indices_list()


@pytest.mark.parametrize("status", [401, 403])
def test_refused_key_raises_auth_error_without_the_key(status):
    client, _ = _client({"indices-list": FakeResponse(status, {"message": "no"})})
    with pytest.raises(TaseDataHubAuthError) as info:
        client.index_components("TA-125")
    assert str(status) in str(info.value)
    assert KEY not in str(info.value)
    assert isinstance(info.value, MissingCredentials)
    assert isinstance(info.value, SourceUnavailable)


def test_empty_components_fail_loudly():
    client, _ = _client(
        {
            "indices-list": FakeResponse(200, INDICES),
            "index-components-basic": FakeResponse(
                200, {"indexComponents": {"result": []}}
            ),
        }
    )
    with pytest.raises(TaseDataHubError, match="no components"):
        client.index_components("TA-125")


def test_unknown_index_lists_available_names():
    client, _ = _client(_ok())
    with pytest.raises(TaseDataHubError, match="TA-35"):
        client.index_components("TA-90")


def test_rows_without_id_or_symbol_report_keys_not_values():
    body = {"items": [{"foo": "secret-ish", "bar": 1}]}
    client, _ = _client(
        {
            "indices-list": FakeResponse(200, INDICES),
            "index-components-basic": FakeResponse(200, body),
        }
    )
    with pytest.raises(TaseDataHubError) as info:
        client.index_components("TA-125")
    assert "['bar', 'foo']" in str(info.value)
    assert "secret-ish" not in str(info.value)


def test_server_error_and_bad_json_fail_loudly():
    client, _ = _client({"indices-list": FakeResponse(500, {})})
    with pytest.raises(TaseDataHubError, match="HTTP 500"):
        client.indices_list()
    client, _ = _client({"indices-list": FakeResponse(200, ValueError("x"))})
    with pytest.raises(TaseDataHubError, match="non-JSON"):
        client.indices_list()


def test_network_error_message_has_no_key():
    import requests

    class Boom(FakeSession):
        def get(self, url, headers, timeout):
            raise requests.ConnectionError(f"failed with {headers['apikey']}")

    client = TaseDataHubClient(session=Boom({}))
    with pytest.raises(TaseDataHubError) as info:
        client.indices_list()
    assert KEY not in str(info.value)


def test_missing_key_raises_missing_credentials():
    with patch.dict(os.environ, {}, clear=False):
        del os.environ["TASE_DATAHUB_API_KEY"]
        with pytest.raises(MissingCredentials, match="TASE_DATAHUB_API_KEY"):
            TaseDataHubClient(session=FakeSession({}))


def test_probe_cli_prints_counts_and_never_the_key(capsys):
    session = FakeSession(_ok())
    with patch(
        "marketcore.sources.tase_datahub.__main__.TaseDataHubClient",
        lambda: TaseDataHubClient(session=session),
    ):
        assert cli_main(["probe", "TA-125"]) == 0
    out = capsys.readouterr().out
    assert "TA-125: OK, index 137" in out
    assert "2 members" in out
    assert KEY not in out


# --- trade date, language, error text (live hub facts of 2026-12-17) ----------


def test_last_completed_trading_day_skips_the_weekend():
    from marketcore.sources.tase_datahub import last_completed_trading_day

    assert last_completed_trading_day(date(2026, 12, 17)) == date(2026, 12, 16)
    # Monday -> the Friday before; Sunday and Saturday -> Friday too
    assert last_completed_trading_day(date(2026, 12, 21)) == date(2026, 12, 18)
    assert last_completed_trading_day(date(2026, 12, 20)) == date(2026, 12, 18)
    assert last_completed_trading_day(date(2026, 12, 19)) == date(2026, 12, 18)


def test_default_route_sends_trade_date_and_asks_for_english():
    client, session = _client(_ok())
    client.index_components("TA-125", as_of=date(2026, 12, 16))
    url, headers = session.calls[-1]
    assert url == (
        "https://datawise.tase.co.il/api/v2/basic-indices/index-components-basic"
        "?indexId=137&TradeDate=2026-12-16"
    )
    assert headers["accept-language"] == "en-US"


def test_without_as_of_the_last_completed_weekday_is_asked_for():
    from marketcore.sources.tase_datahub import last_completed_trading_day

    client, session = _client(_ok())
    client.index_components("TA-125")
    expected = last_completed_trading_day().isoformat()
    assert f"TradeDate={expected}" in session.calls[-1][0]


def test_language_is_configurable():
    with patch.dict(os.environ, {"TASE_DATAHUB_LANGUAGE": "he-IL"}):
        client, session = _client(_ok())
        client.indices_list()
    assert session.calls[0][1]["accept-language"] == "he-IL"


def test_a_day_without_data_steps_back_to_the_previous_weekday():
    empty = FakeResponse(200, {"indexComponents": {"result": []}})
    client, session = _client(
        {
            "indices-list": FakeResponse(200, INDICES),
            "TradeDate=2026-12-21": empty,  # Monday: a holiday here
            "TradeDate=2026-12-18": FakeResponse(200, COMPONENTS),  # Friday
        }
    )
    comp = client.index_components("TA-125", as_of=date(2026, 12, 21))
    assert len(comp.components) == 2
    assert comp.requested_for == date(2026, 12, 21)
    dates = [u.split("TradeDate=")[1] for u, _ in session.calls if "TradeDate" in u]
    assert dates == ["2026-12-21", "2026-12-18"]


def test_no_data_on_any_day_fails_and_names_the_days():
    empty = FakeResponse(200, {"indexComponents": {"result": []}})
    client, _ = _client(
        {"indices-list": FakeResponse(200, INDICES), "index-components-basic": empty}
    )
    with pytest.raises(TaseDataHubError, match="2026-12-16, 2026-12-15"):
        client.index_components("TA-125", as_of=date(2026, 12, 16))


def test_trade_date_falls_back_to_the_day_used_when_rows_have_none():
    body = {"result": [{"securityId": 604611, "symbol": "LUMI"}]}
    client, _ = _client(
        {
            "indices-list": FakeResponse(200, INDICES),
            "index-components-basic": FakeResponse(200, body),
        }
    )
    comp = client.index_components("TA-125", as_of=date(2026, 12, 16))
    assert comp.trade_day() == date(2026, 12, 16)


def test_error_keeps_the_hubs_explanation_but_not_the_key():
    body = {"message": f"TradeDate must be greater than 1.1.0001 (key {KEY})"}
    client, _ = _client(
        {
            "indices-list": FakeResponse(200, INDICES),
            "index-components-basic": FakeResponse(400, body),
        }
    )
    with pytest.raises(TaseDataHubError) as info:
        client.index_components("TA-125", as_of=date(2026, 12, 16))
    text = str(info.value)
    assert "HTTP 400" in text
    assert "TradeDate must be greater than 1.1.0001" in text
    assert KEY not in text


def test_long_or_non_json_error_bodies_are_shortened():
    class TextResponse(FakeResponse):
        text = "x" * 5000

    client, _ = _client({"indices-list": TextResponse(502, ValueError("html"))})
    with pytest.raises(TaseDataHubError) as info:
        client.indices_list()
    assert "HTTP 502" in str(info.value)
    assert len(str(info.value)) < 500
