from datetime import date

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from investigraph.charts.base import render_money_bar  # noqa: E402
from marketcore.template.models import (  # noqa: E402
    CompanyFundamentals,
    Currency,
    Market,
    MetricSeries,
    Money,
    Period,
    Point,
    Unit,
)
from marketcore.template.trailing import derive_ttm_fundamentals  # noqa: E402

# Consecutive fiscal quarter-ends with a missing Q3/Q4 2022.
_Q_WITH_GAP = [
    date(2022, 3, 31),
    date(2022, 6, 30),
    date(2023, 3, 31),
    date(2023, 6, 30),
    date(2023, 9, 30),
    date(2023, 12, 31),
]


def test_derive_ttm_fundamentals_gap_point_renders_without_crashing():
    # Regression test for the producer-renderer seam: a gapped flow-metric
    # series out of derive_ttm_fundamentals must be renderable by a real
    # chart, not just internally NaN-consistent. `render_money_bar` reads
    # `p.value.value`, which raises AttributeError if the gap marker were a
    # bare float instead of a Money tagged like every other point.
    # (Moved here from marketcore's trailing_test so marketcore's tests never
    # import from investigraph.)
    fundamentals = CompanyFundamentals(
        ticker="TEST",
        market=Market.US,
        currency=Currency.USD,
        period=Period.QUARTERLY,
        range="5y",
        series={
            "revenue": MetricSeries(
                metric_id="revenue",
                points=[
                    Point(
                        date=d,
                        value=Money(value=10.0, currency=Currency.USD, scale=Unit.ONES),
                    )
                    for d in _Q_WITH_GAP
                ],
                available=True,
            )
        },
    )

    result = derive_ttm_fundamentals(fundamentals)

    fig, ax = plt.subplots()
    render_money_bar(ax, result, "revenue")
    plt.close(fig)
