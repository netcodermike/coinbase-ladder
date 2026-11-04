"""Exchange-neutral capabilities and registry.

Trading implementations stay isolated behind an adapter. Coinbase is the only
enabled adapter today; adding an exchange should not change the web contract.
"""
from dataclasses import asdict, dataclass
from typing import Protocol


@dataclass(frozen=True)
class ExchangeCapabilities:
    market_orders: bool
    limit_orders: bool
    percentage_sizing: bool
    order_preview: bool
    public_websocket: bool


class ExchangeAdapter(Protocol):
    id: str
    name: str
    capabilities: ExchangeCapabilities

    def public_metadata(self) -> dict: ...


@dataclass(frozen=True)
class CoinbaseAdapter:
    id: str = "coinbase"
    name: str = "Coinbase Advanced"
    capabilities: ExchangeCapabilities = ExchangeCapabilities(
        market_orders=True,
        limit_orders=True,
        percentage_sizing=True,
        order_preview=True,
        public_websocket=True,
    )

    def public_metadata(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "capabilities": asdict(self.capabilities),
            "market_data": {
                "adapter": "coinbase-advanced",
                "websocket_url": "wss://advanced-trade-ws.coinbase.com",
            },
        }


ACTIVE_EXCHANGE: ExchangeAdapter = CoinbaseAdapter()
EXCHANGES: dict[str, ExchangeAdapter] = {ACTIVE_EXCHANGE.id: ACTIVE_EXCHANGE}
