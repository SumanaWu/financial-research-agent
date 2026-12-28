"""Backward-compatible re-export — use ``data_source`` instead."""

from .data_source import MarketBridgeDataSource as MarketBridgeDataPriceProvider  # noqa: F401

__all__ = ["MarketBridgeDataPriceProvider"]
