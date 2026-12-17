from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict


class IndexInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    index_id: str
    name: str
    names: list[str] = []


class IndexComponent(BaseModel):
    model_config = ConfigDict(frozen=True)

    security_id: str | None = None
    symbol: str | None = None
    name: str | None = None
    isin: str | None = None
    weight: float | None = None

    @property
    def ticker(self) -> str | None:
        """Yahoo/Twelve Data style ticker (`LUMI.TA`), if the Data Hub gave a symbol."""
        return f"{self.symbol}.TA" if self.symbol else None


class IndexComposition(BaseModel):
    model_config = ConfigDict(frozen=True)

    index_id: str
    index_name: str
    requested_for: date
    trade_date: str | None = None
    components: list[IndexComponent]
    source: str = "tase_datahub"

    def trade_day(self) -> date | None:
        """`trade_date` as a date when it is in a known format, else `None`."""
        if not self.trade_date:
            return None
        text = self.trade_date.strip()
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%d/%m/%Y", "%Y%m%d"):
            try:
                return datetime.strptime(
                    text[: len(datetime.now().strftime(fmt))], fmt
                ).date()
            except ValueError:
                continue
        return None
