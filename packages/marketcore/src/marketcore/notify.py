"""Mail a short alert when an unattended run fails.

Cron on the home server has no mail handler, so a failed run only lands in a log
file nobody reads. This sends one plain-text mail over Gmail SMTP with the app
password the Portfolio Dashboard already uses for IMAP, read from the central
keys file (see marketcore.config):

    IMAP_USER, IMAP_APP_PASSWORD   required
    NOTIFY_TO                      optional, defaults to IMAP_USER
    SMTP_HOST, SMTP_PORT           optional, default smtp.gmail.com:587

`send` never raises: an alert that fails must not change the run's own result.

CLI (used by cron wrappers):
    python -m marketcore.notify --subject "Fund 10: run failed" --log-file run.log
"""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

from marketcore.config import load_secrets

logger = logging.getLogger(__name__)

LOG_TAIL_LINES = 60


def is_configured() -> bool:
    load_secrets()
    return bool(os.environ.get("IMAP_USER") and os.environ.get("IMAP_APP_PASSWORD"))


def send(subject: str, body: str) -> bool:
    """Send one alert. Returns True if the mail server accepted it."""
    load_secrets()
    user = os.environ.get("IMAP_USER", "").strip()
    password = os.environ.get("IMAP_APP_PASSWORD", "").strip()
    to = os.environ.get("NOTIFY_TO", "").strip() or user
    if not (user and password and to):
        logger.warning(
            "alert not sent: IMAP_USER / IMAP_APP_PASSWORD not in the keys file"
        )
        return False
    host = os.environ.get("SMTP_HOST", "").strip() or "smtp.gmail.com"
    try:
        port = int(os.environ.get("SMTP_PORT", "").strip() or 587)
    except ValueError:
        port = 587

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to
    msg.set_content(body)
    try:
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(msg)
    except Exception as exc:  # noqa: BLE001 - an alert must never crash the caller
        # The exception text from smtplib never contains the password.
        logger.warning("alert not sent: %s", type(exc).__name__)
        return False
    logger.info("alert sent")
    return True


def log_tail(path: Path, lines: int = LOG_TAIL_LINES) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"(could not read {path}: {type(exc).__name__})"
    return "\n".join(text.splitlines()[-lines:])


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m marketcore.notify")
    parser.add_argument("--subject", required=True)
    parser.add_argument("--body", default="")
    parser.add_argument(
        "--log-file", type=Path, help="append the last lines of this log"
    )
    args = parser.parse_args(argv)
    body = args.body
    if args.log_file:
        body = f"{body}\n\nLast lines of {args.log_file}:\n{log_tail(args.log_file)}".strip()
    return 0 if send(args.subject, body) else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
