import logging
import os
from unittest.mock import patch

import pytest

from marketcore import config
from marketcore.sources.base import MissingCredentials


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    config._reset_for_tests()
    monkeypatch.chdir(tmp_path)  # no stray project .env
    yield
    config._reset_for_tests()


def _write(path, text, mode=0o600):
    path.write_text(text)
    path.chmod(mode)
    return path


def test_loads_central_file_from_env_var(tmp_path):
    central = _write(tmp_path / "central.env", "TWELVEDATA_API_KEY=from-central\n")
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(central)}, clear=True):
        assert config.load_secrets() == central
        assert os.environ["TWELVEDATA_API_KEY"] == "from-central"


def test_process_environment_wins_over_central_file(tmp_path):
    central = _write(tmp_path / "central.env", "TWELVEDATA_API_KEY=from-central\n")
    env = {"MARKETCORE_ENV_FILE": str(central), "TWELVEDATA_API_KEY": "from-process"}
    with patch.dict(os.environ, env, clear=True):
        config.load_secrets()
        assert os.environ["TWELVEDATA_API_KEY"] == "from-process"


def test_central_file_wins_over_project_env(tmp_path):
    central = _write(tmp_path / "central.env", "TWELVEDATA_API_KEY=from-central\n")
    _write(tmp_path / ".env", "TWELVEDATA_API_KEY=from-project\nOTHER=project-only\n")
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(central)}, clear=True):
        config.load_secrets()
        assert os.environ["TWELVEDATA_API_KEY"] == "from-central"
        assert os.environ["OTHER"] == "project-only"


def test_missing_central_file_is_not_an_error(tmp_path):
    with patch.dict(
        os.environ, {"MARKETCORE_ENV_FILE": str(tmp_path / "nope.env")}, clear=True
    ):
        assert config.load_secrets() is None


def test_aliases_fill_both_spellings(tmp_path):
    central = _write(
        tmp_path / "central.env",
        "TWELVE_DATA_API_KEY=td\nTASE_DATA_HUB_API_KEY=hub\n",
    )
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(central)}, clear=True):
        config.load_secrets()
        assert os.environ["TWELVEDATA_API_KEY"] == "td"
        assert os.environ["TASE_DATAHUB_API_KEY"] == "hub"
        assert os.environ["TASE_HUB_API_KEY"] == "hub"


def test_get_secret_error_names_file_but_never_a_value(tmp_path):
    central = _write(tmp_path / "central.env", "FINNHUB_API_KEY=secret-value\n")
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(central)}, clear=True):
        with pytest.raises(MissingCredentials) as info:
            config.get_secret("TWELVEDATA_API_KEY")
    message = str(info.value)
    assert "TWELVEDATA_API_KEY" in message
    assert str(central) in message
    assert "secret-value" not in message


def test_warns_when_file_is_readable_by_others(tmp_path, caplog):
    central = _write(tmp_path / "central.env", "FINNHUB_API_KEY=x\n", mode=0o644)
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(central)}, clear=True):
        with caplog.at_level(logging.WARNING, logger="marketcore.config"):
            config.load_secrets()
    assert "chmod 600" in caplog.text
    assert "=x" not in caplog.text


def test_cache_dir_from_central_file(tmp_path):
    central = _write(
        tmp_path / "central.env", f"MARKETCORE_CACHE_DIR={tmp_path}/shared\n"
    )
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(central)}, clear=True):
        assert config.cache_dir() == tmp_path / "shared"


def test_cache_dir_default_unchanged(tmp_path):
    with patch.dict(
        os.environ, {"MARKETCORE_ENV_FILE": str(tmp_path / "nope.env")}, clear=True
    ):
        assert str(config.cache_dir()) == os.path.join(".cache", "investigraph")


def test_key_report_never_returns_values(tmp_path):
    central = _write(tmp_path / "central.env", "FINNHUB_API_KEY=secret-value\n")
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(central)}, clear=True):
        report = dict(config.key_report())
    assert report["FINNHUB_API_KEY"] is True
    assert report["TWELVEDATA_API_KEY"] is False
    assert "secret-value" not in repr(report)


def test_main_prints_names_not_values(tmp_path, capsys):
    central = _write(tmp_path / "central.env", "TWELVEDATA_API_KEY=secret-value\n")
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(central)}, clear=True):
        assert config.main([]) == 0
    out = capsys.readouterr().out
    assert "TWELVEDATA_API_KEY: set" in out
    assert "secret-value" not in out


def test_migrate_copies_keys_only_and_never_prints_values(tmp_path, capsys):
    a = _write(
        tmp_path / "a.env", "TWELVEDATA_API_KEY=td-1\nPORT=8501\nFINNHUB_API_KEY=fh-1\n"
    )
    b = _write(
        tmp_path / "b.env",
        "TWELVE_DATA_API_KEY=td-1\nTASE_HUB_SECURITIES_BASIC_PATH=/x\n",
    )
    target = tmp_path / "cfg" / "central.env"
    with patch.dict(os.environ, {"MARKETCORE_ENV_FILE": str(target)}, clear=True):
        assert config.migrate([a, b, tmp_path / "missing.env"]) == 0
    from dotenv import dotenv_values

    written = dotenv_values(target)
    assert written == {"FINNHUB_API_KEY": "fh-1", "TWELVEDATA_API_KEY": "td-1"}
    assert oct(target.stat().st_mode & 0o777) == "0o600"
    out = capsys.readouterr().out
    assert "td-1" not in out and "fh-1" not in out
    assert "skip (not found)" in out


def test_migrate_does_not_copy_conflicting_values(tmp_path, capsys):
    a = _write(tmp_path / "a.env", "TASE_HUB_API_KEY=old-a\n")
    b = _write(tmp_path / "b.env", "TASE_DATA_HUB_API_KEY=old-b\n")
    target = tmp_path / "central.env"
    with patch.dict(os.environ, {}, clear=True):
        assert config.migrate([a, b], target) == 1
    out = capsys.readouterr().out
    assert "TASE_DATAHUB_API_KEY: CONFLICT" in out
    assert "old-a" not in out and "old-b" not in out
    assert not target.exists()


def test_migrate_keeps_what_central_file_already_has(tmp_path):
    target = _write(tmp_path / "central.env", "# mine\nTWELVEDATA_API_KEY=keep\n")
    a = _write(tmp_path / "a.env", "TWELVEDATA_API_KEY=other\nEODHD_API_KEY=eo\n")
    config.migrate([a], target)
    text = target.read_text()
    assert text.startswith("# mine\nTWELVEDATA_API_KEY=keep\n")
    assert "EODHD_API_KEY=eo" in text


def test_set_secret_prompts_hidden_and_round_trips_odd_characters(tmp_path, capsys):
    target = tmp_path / "central.env"
    odd = "a b#c'd\"e"
    with patch("getpass.getpass", return_value=odd):
        assert config.set_secret("TASE_DATAHUB_API_KEY", target) == 0
    from dotenv import dotenv_values

    assert dotenv_values(target)["TASE_DATAHUB_API_KEY"] == odd
    assert odd not in capsys.readouterr().out
    assert oct(target.stat().st_mode & 0o777) == "0o600"
