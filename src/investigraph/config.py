import os

from marketcore.config import load_secrets

# Central keys file first (~/.config/marketcore/.env), then this repo's .env fills gaps.
load_secrets()

DEFAULT_RANGE = "5y"
DEFAULT_CHART_SET = "fundamentals"


def data_source_name() -> str:
    return os.environ.get("DATA_SOURCE", "twelvedata").strip()
