"""One central place for the API keys every marketcore tool uses.

The keys live in a single dotenv file outside every repository, by default
`~/.config/marketcore/.env` (override with `MARKETCORE_ENV_FILE`). Every app that
uses marketcore, and marketcore's own adapters, read keys through `load_secrets()` /
`get_secret()`, so a key is changed in one file and every tool sees it.

Rules this module keeps:

* It never logs, prints or puts a key's value into an exception message. Only key
  *names* and the file *path* ever appear in output.
* Variables already in the process environment win (`override=False`), so a test or
  a one-off `KEY=... python ...` still works.
* After the central file, a project-local `.env` in the working directory may fill
  keys the central file does not have (old setups keep working during migration).
* A few keys are spelled differently across Ran's apps; `KEY_ALIASES` copies a value
  across spellings so each app finds the name it already reads.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from marketcore.sources.base import MissingCredentials

logger = logging.getLogger("marketcore.config")

ENV_FILE_VAR = "MARKETCORE_ENV_FILE"
DEFAULT_ENV_FILE = Path("~/.config/marketcore/.env")

CACHE_DIR_VAR = "MARKETCORE_CACHE_DIR"
DEFAULT_CACHE_DIR = Path(".cache") / "investigraph"

# canonical name -> other spellings found in Ran's apps
KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "TWELVEDATA_API_KEY": ("TWELVE_DATA_API_KEY",),
    "TASE_DATAHUB_API_KEY": ("TASE_DATA_HUB_API_KEY", "TASE_HUB_API_KEY"),
    "ALPHAVANTAGE_API_KEY": ("ALPHA_VANTAGE_API_KEY",),
}

_loaded_path: Path | None = None
_loaded = False


def env_file_path() -> Path:
    """Where the central secrets file is expected (it may not exist yet)."""
    return Path(os.environ.get(ENV_FILE_VAR) or DEFAULT_ENV_FILE).expanduser()


def _warn_if_readable_by_others(path: Path) -> None:
    try:
        mode = path.stat().st_mode
    except OSError:
        return
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        logger.warning(
            "%s is readable by other users (mode %o); run: chmod 600 %s",
            path,
            stat.S_IMODE(mode),
            path,
        )


def _apply_aliases() -> None:
    for canonical, aliases in KEY_ALIASES.items():
        names = (canonical, *aliases)
        value = next((os.environ[n] for n in names if os.environ.get(n)), None)
        if value is None:
            continue
        for name in names:
            if not os.environ.get(name):
                os.environ[name] = value


def load_secrets(*, local_env: bool = True, force: bool = False) -> Path | None:
    """Load the central secrets file into `os.environ` (once per process).

    Returns the central file's path if it was found and loaded, else `None`.
    """
    global _loaded, _loaded_path
    if _loaded and not force:
        return _loaded_path

    path = env_file_path()
    _loaded_path = None
    if path.is_file():
        _warn_if_readable_by_others(path)
        load_dotenv(path, override=False)
        _loaded_path = path
        logger.debug("loaded central secrets file %s", path)
    else:
        logger.debug("no central secrets file at %s", path)

    if local_env:
        local = find_dotenv(usecwd=True)
        if local and Path(local).resolve() != path.resolve():
            load_dotenv(local, override=False)

    _apply_aliases()
    _loaded = True
    return _loaded_path


def get_secret(name: str) -> str:
    """Return a key's value, or raise `MissingCredentials` naming where to put it."""
    load_secrets()
    value = os.environ.get(name)
    if not value:
        for alias in KEY_ALIASES.get(name, ()):
            value = os.environ.get(alias)
            if value:
                break
    if not value:
        raise MissingCredentials(f"{name} is not set; add it to {env_file_path()}")
    return value


def cache_dir() -> Path:
    """Shared disk cache directory (`MARKETCORE_CACHE_DIR`, else `.cache/investigraph`)."""
    load_secrets()
    configured = os.environ.get(CACHE_DIR_VAR)
    return Path(configured).expanduser() if configured else DEFAULT_CACHE_DIR


def _reset_for_tests() -> None:
    global _loaded, _loaded_path
    _loaded = False
    _loaded_path = None


KNOWN_KEYS = (
    "TWELVEDATA_API_KEY",
    "TASE_DATAHUB_API_KEY",
    "FINNHUB_API_KEY",
    "ALPHAVANTAGE_API_KEY",
    "FMP_API_KEY",
    "EODHD_API_KEY",
    "GEMINI_API_KEY",
)


# Mail settings for run-failure alerts (marketcore.notify). Same names as the
# Portfolio Dashboard's import notifier, so `migrate` picks them up from its .env.
NOTIFY_SETTINGS = (
    "IMAP_USER",
    "IMAP_APP_PASSWORD",
    "NOTIFY_TO",
    "SMTP_HOST",
    "SMTP_PORT",
)


def key_report() -> list[tuple[str, bool]]:
    """Which known keys are set (name, is_set). Never returns values."""
    load_secrets()
    return [(name, bool(os.environ.get(name))) for name in KNOWN_KEYS]


def _canonical(name: str) -> str:
    for canonical, aliases in KEY_ALIASES.items():
        if name in aliases:
            return canonical
    return name


def _is_key_name(name: str) -> bool:
    upper = name.upper()
    return (
        name in KNOWN_KEYS
        or any(name in aliases for aliases in KEY_ALIASES.values())
        or name in NOTIFY_SETTINGS
        or upper.endswith(("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD"))
    )


def _write_env(path: Path, values: dict[str, str]) -> None:
    """Write NAME=value lines with mode 600, keeping other lines and their order."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    lines = path.read_text().splitlines() if path.is_file() else []
    remaining = dict(values)
    out = []
    for line in lines:
        name = line.split("=", 1)[0].strip()
        if name in remaining:
            out.append(f"{name}={_quote(remaining.pop(name))}")
        else:
            out.append(line)
    out.extend(f"{name}={_quote(value)}" for name, value in remaining.items())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write("\n".join(out) + "\n")
    path.chmod(0o600)


def _quote(value: str) -> str:
    if value and all(c.isalnum() or c in "-_.:/+=@" for c in value):
        return value
    return "'" + value.replace("'", "\\'") + "'"


def migrate(sources: list[Path], target: Path | None = None) -> int:
    """Copy API keys from app .env files into the central file. Prints names only.

    A key whose value differs between files is NOT copied; it is reported as a
    conflict for a person to settle. Keys already in the central file are kept.
    The app .env files are not changed.
    """
    from dotenv import dotenv_values

    target = target or env_file_path()
    existing = dotenv_values(target) if target.is_file() else {}
    found: dict[str, dict[str, Path]] = {}
    for source in sources:
        if not source.is_file():
            print(f"skip (not found): {source}")
            continue
        for name, value in dotenv_values(source).items():
            if value and _is_key_name(name):
                found.setdefault(_canonical(name), {})[value] = source

    to_write: dict[str, str] = {}
    conflicts = 0
    for name in sorted(found):
        variants = found[name]
        if existing.get(name):
            print(f"  {name}: already in central file, kept")
        elif len(variants) > 1:
            files = ", ".join(str(p) for p in variants.values())
            print(f"  {name}: CONFLICT, different values in {files}; not copied")
            conflicts += 1
        else:
            to_write[name] = next(iter(variants))
            print(f"  {name}: copied from {next(iter(variants.values()))}")
    if to_write:
        _write_env(target, to_write)
    print(f"central file: {target} (mode 600), {len(to_write)} keys written")
    return 1 if conflicts else 0


def set_secret(name: str, target: Path | None = None) -> int:
    """Prompt for one key without echo and save it in the central file."""
    import getpass

    value = getpass.getpass(f"{name} (input hidden): ").strip()
    if not value:
        print("nothing entered, file unchanged")
        return 1
    target = target or env_file_path()
    _write_env(target, {name: value})
    print(f"{name} saved in {target} (mode 600)")
    return 0


def main(argv: list[str] | None = None) -> int:
    """`python -m marketcore.config [check|migrate FILE...|set NAME]`.

    check (default): show the central file, its permissions and which keys are set.
    Nothing here ever prints a key's value.
    """
    import argparse

    parser = argparse.ArgumentParser(prog="python -m marketcore.config")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check")
    mig = sub.add_parser("migrate", help="copy keys from app .env files")
    mig.add_argument("files", nargs="+", type=Path)
    setp = sub.add_parser("set", help="type one key in, hidden")
    setp.add_argument("name")
    args = parser.parse_args(argv if argv is not None else None)
    if args.command == "migrate":
        return migrate([f.expanduser() for f in args.files])
    if args.command == "set":
        return set_secret(args.name)
    return check()


def check() -> int:
    path = env_file_path()
    loaded = load_secrets()
    print(f"central secrets file: {path} ({'loaded' if loaded else 'NOT FOUND'})")
    if loaded:
        mode = stat.S_IMODE(path.stat().st_mode)
        print(
            f"permissions: {mode:o}{'' if mode & 0o077 == 0 else '  <- should be 600'}"
        )
    print(f"cache dir: {cache_dir()}")
    for name, is_set in key_report():
        print(f"  {name}: {'set' if is_set else 'missing'}")
    alerts = all(os.environ.get(n) for n in ("IMAP_USER", "IMAP_APP_PASSWORD"))
    print(
        f"failure alerts by mail: {'ready' if alerts else 'off (IMAP_USER, IMAP_APP_PASSWORD missing)'}"
    )
    return 0 if loaded else 1


if __name__ == "__main__":
    raise SystemExit(main())
