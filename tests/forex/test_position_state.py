from decimal import Decimal

from freqtrade.forex.state import OandaPosition


def test_oanda_position_reads_margin_used_for_portfolio_allocation() -> None:
    position = OandaPosition.from_payload(
        {
            "instrument": "EUR_USD",
            "long": {"units": "1200", "averagePrice": "1.1000"},
            "short": {"units": "0"},
            "unrealizedPL": "12.50",
            "marginUsed": "24.00",
        }
    )

    assert position.net_units == Decimal("1200")
    assert position.unrealized_pl == Decimal("12.50")
    assert position.margin_used == Decimal("24.00")
