from unittest import mock

import pytest

from marketcore import config, notify


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in config.NOTIFY_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MARKETCORE_ENV_FILE", str(tmp_path / "none.env"))
    config._reset_for_tests()
    yield
    config._reset_for_tests()


def test_send_without_credentials_returns_false_and_sends_nothing():
    with mock.patch("smtplib.SMTP") as smtp:
        assert notify.send("s", "b") is False
    smtp.assert_not_called()


def test_send_uses_keys_file_settings(monkeypatch):
    monkeypatch.setenv("IMAP_USER", "me@example.com")
    monkeypatch.setenv("IMAP_APP_PASSWORD", "pw")
    with mock.patch("smtplib.SMTP") as smtp:
        assert notify.send("Fund 10 failed", "details") is True
    smtp.assert_called_once_with("smtp.gmail.com", 587, timeout=30)
    conn = smtp.return_value.__enter__.return_value
    conn.starttls.assert_called_once()
    conn.login.assert_called_once_with("me@example.com", "pw")
    msg = conn.send_message.call_args.args[0]
    assert msg["To"] == "me@example.com"
    assert msg["Subject"] == "Fund 10 failed"


def test_notify_to_and_custom_server(monkeypatch):
    monkeypatch.setenv("IMAP_USER", "me@example.com")
    monkeypatch.setenv("IMAP_APP_PASSWORD", "pw")
    monkeypatch.setenv("NOTIFY_TO", "other@example.com")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "2525")
    with mock.patch("smtplib.SMTP") as smtp:
        assert notify.send("s", "b") is True
    smtp.assert_called_once_with("smtp.example.com", 2525, timeout=30)
    msg = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
    assert msg["To"] == "other@example.com"


def test_smtp_failure_never_raises_or_logs_password(monkeypatch, caplog):
    monkeypatch.setenv("IMAP_USER", "me@example.com")
    monkeypatch.setenv("IMAP_APP_PASSWORD", "very-secret-pw")
    with mock.patch("smtplib.SMTP", side_effect=OSError("very-secret-pw refused")):
        assert notify.send("s", "b") is False
    assert "very-secret-pw" not in caplog.text


def test_cli_appends_log_tail(monkeypatch, tmp_path):
    log = tmp_path / "run.log"
    log.write_text("\n".join(f"line {i}" for i in range(100)), encoding="utf-8")
    sent = {}
    monkeypatch.setattr(notify, "send", lambda s, b: sent.update(s=s, b=b) or True)
    assert (
        notify.main(["--subject", "x", "--body", "run failed", "--log-file", str(log)])
        == 0
    )
    assert sent["b"].startswith("run failed")
    assert "line 99" in sent["b"] and "line 39" not in sent["b"]


def test_migrate_picks_up_mail_settings(tmp_path):
    src = tmp_path / "app.env"
    src.write_text(
        "IMAP_USER=me@example.com\nIMAP_APP_PASSWORD=pw\nDEBUG=1\n", encoding="utf-8"
    )
    target = tmp_path / "central.env"
    config.migrate([src], target)
    text = target.read_text(encoding="utf-8")
    assert "IMAP_USER=" in text and "IMAP_APP_PASSWORD=" in text
    assert "DEBUG" not in text
