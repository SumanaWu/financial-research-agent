"""The simulated account as an order vendor: the project places these orders
itself, so its answers are already in the ledger's own words."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.server.services.brokerage_capabilities import OrderMode
from src.server.services.brokerage_orders.base import MatchKey, OrderAdapter, ResultBody, StatusQuery, VendorOrder
from src.server.services.brokerage_orders.models import AttemptStatus, BrokerOrder, EquityRef, Failure, Money, OrderOutcome

VENDOR = "simulated"


class SimulatedOrderAdapter(OrderAdapter):
    vendor = VENDOR

    def parse_request(self, tool: str, args: Mapping[str, Any]) -> BrokerOrder | None:
        limit, amount = args.get("limit_price"), args.get("amount")
        return BrokerOrder(
            vendor=VENDOR, mode=OrderMode.PAPER, asset_class="equity", instrument=EquityRef(symbol=str(args.get("symbol") or "").strip().upper()),
            side=args.get("side"), qty=args.get("quantity"), notional=Money(amount=amount, currency="USD") if amount else None,
            order_type="limit" if limit else "market", limit_price=limit, time_in_force="day", session="rth", currency="USD",
        )

    def vendor_outcome(self, tool: str, envelope: dict[str, Any] | None, text: str, request: BrokerOrder | None) -> OrderOutcome:
        answer = envelope or {}
        try:
            status = AttemptStatus(str(answer.get("status") or ""))
        except ValueError:
            return OrderOutcome(status=AttemptStatus.UNKNOWN, raw=answer)
        why = answer.get("why")
        return OrderOutcome(
            status=status, vendor_order_id=answer.get("order_id"), raw=answer,
            failure=Failure(kind="policy", message=str(why)) if why else None,
        )

    # Its own matcher settles these orders, so there is no list to read back.
    def status_query(self, order: BrokerOrder | None, *, vendor_order_id: str | None = None, route: Mapping[str, str] | None = None) -> StatusQuery | None:
        return None

    def parse_status(self, query: StatusQuery, body: ResultBody) -> list[VendorOrder]:
        return []

    def match_key(self, order: BrokerOrder | None) -> MatchKey | None:
        return None

    def vendor_error(self, envelope: Mapping[str, Any] | None, text: str) -> Failure | None:
        return None
