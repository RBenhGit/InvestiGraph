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


def key_report() -> list[tuple[str, bool]]:
    """Which known keys are set (name, is_set). Never returns values."""
    load_secrets()
    return [(name, bool(os.environ.get(name))) for name in KNOWN_KEYS]


def main() -> int:
    """`python -m marketcore.config`: show the central file and which keys are set."""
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
    return 0 if loaded else 1


if __name__ == "__main__":
    raise SystemExit(main())
