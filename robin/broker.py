"""Robinhood MCP connector.

Connects to Robinhood's Agentic Trading MCP server via Streamable HTTP
with OAuth 2.1 authentication (browser-based on first run, then reuses token).

On first connect, discovers the agentic account number and available tools.
Injects account_number into all subsequent tool calls automatically.
"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from robin.auth import create_oauth_provider
from robin.config import AppConfig, Secrets, get_config, get_secrets

logger = logging.getLogger(__name__)

# The Robinhood MCP server returns 400 on session DELETE — harmless, silence it.
logging.getLogger("mcp.client.streamable_http").setLevel(logging.ERROR)


@dataclass
class Position:
    ticker: str
    quantity: float
    avg_cost: float
    current_price: float
    market_value: float
    unrealized_pl: float
    unrealized_pl_pct: float


@dataclass
class Portfolio:
    equity: float
    buying_power: float
    positions: list[Position] = field(default_factory=list)


@dataclass
class Order:
    id: str
    ticker: str
    side: str  # buy | sell
    quantity: float
    price: float | None
    status: str
    created_at: str


@dataclass
class OrderPreview:
    ticker: str
    side: str
    quantity: float
    estimated_price: float
    estimated_total: float
    warnings: list[str] = field(default_factory=list)


class RobinhoodMCP:
    """Async client for Robinhood's agentic trading MCP server."""

    def __init__(self, cfg: AppConfig | None = None, secrets: Secrets | None = None):
        self._cfg = cfg or get_config()
        self._secrets = secrets or get_secrets()
        self._mcp_url = self._cfg.robinhood.mcp_url
        self._account_number: str | None = None
        self._available_tools: list[str] = []

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ClientSession]:
        """Open an authenticated MCP session.

        Note: Robinhood returns 400 on session termination — the MCP SDK prints
        'Session termination failed: 400' on cleanup. This is harmless.
        """
        oauth_provider = create_oauth_provider(self._mcp_url)
        async with streamablehttp_client(url=self._mcp_url, auth=oauth_provider) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                yield session

    async def _call_tool(self, name: str, arguments: dict[str, Any] | None = None, inject_account: bool = True) -> Any:
        """Call an MCP tool, auto-injecting account_number (unless inject_account=False)."""
        args = dict(arguments) if arguments else {}

        # Inject account_number if we have it and the call doesn't already include one
        if inject_account and self._account_number and "account_number" not in args:
            args["account_number"] = self._account_number

        async with self._session() as session:
            result = await session.call_tool(name, args)
            return result

    # -----------------------------------------------------------------------
    # Discovery & Connection
    # -----------------------------------------------------------------------

    async def connect(self) -> None:
        """Connect, discover tools, and find the agentic account number."""
        async with self._session() as session:
            # Discover available tools
            tools_result = await session.list_tools()
            if hasattr(tools_result, "tools"):
                self._available_tools = [t.name for t in tools_result.tools]
                logger.debug("[broker] Available tools: %s", ', '.join(self._available_tools))

            # Get accounts to find the agentic account number
            result = await session.call_tool("get_accounts", {})
            data = _extract_data(result)
            logger.debug("[broker] Accounts response: %s", json.dumps(data, indent=2)[:2000])

            # Try to extract account number from various response shapes
            self._account_number = _find_account_number(data)
            if self._account_number:
                logger.debug("[broker] Using account: %s", self._account_number)
            else:
                logger.warning("[broker] Warning: could not auto-detect account number")

    # -----------------------------------------------------------------------
    # Portfolio & Positions
    # -----------------------------------------------------------------------

    async def get_portfolio(self) -> Portfolio:
        """Get full portfolio overview including positions."""
        if not self._account_number:
            await self.connect()

        result = await self._call_tool("get_portfolio")
        data = _extract_data(result)

        # Robinhood's get_portfolio returns total_value + a nested buying_power
        # object; positions are NOT included here (they live in get_equity_positions).
        equity = float(data.get("total_value", data.get("equity", 0)) or 0)
        bp = data.get("buying_power", 0)
        if isinstance(bp, dict):
            bp = bp.get("buying_power", bp.get("unleveraged_buying_power", 0))
        buying_power = float(bp or 0)

        positions = await self.get_equity_positions()

        return Portfolio(
            equity=equity,
            buying_power=buying_power,
            positions=positions,
        )

    async def get_buying_power(self) -> float:
        """Return current buying power from the agentic account."""
        if not self._account_number:
            await self.connect()
        result = await self._call_tool("get_portfolio")
        data = _extract_data(result)
        bp = data.get("buying_power", 0)
        if isinstance(bp, dict):
            bp = bp.get("buying_power", bp.get("unleveraged_buying_power", 0))
        return float(bp or 0)

    async def get_equity_positions(self) -> list[Position]:
        result = await self._call_tool("get_equity_positions")
        data = _extract_data(result)
        raw = data if isinstance(data, list) else data.get("positions", [])

        # Robinhood's positions endpoint omits current price — fetch quotes to
        # compute market value and unrealized P&L.
        symbols = [p.get("symbol", "") for p in raw if p.get("symbol")]
        quotes: dict[str, float] = {}
        if symbols:
            try:
                quotes = await self.get_quotes(list(dict.fromkeys(symbols)))
            except Exception:
                pass

        positions = []
        for p in raw:
            ticker = p.get("symbol", "")
            quantity = float(p.get("quantity", 0))
            avg_cost = float(p.get("average_buy_price", 0) or 0)
            current_price = quotes.get(ticker, 0.0)
            market_value = quantity * current_price
            cost_basis = quantity * avg_cost
            unrealized_pl = market_value - cost_basis
            unrealized_pl_pct = (unrealized_pl / cost_basis) if cost_basis > 0 else 0.0
            positions.append(Position(
                ticker=ticker,
                quantity=quantity,
                avg_cost=avg_cost,
                current_price=current_price,
                market_value=market_value,
                unrealized_pl=unrealized_pl,
                unrealized_pl_pct=unrealized_pl_pct,
            ))
        return positions

    # -----------------------------------------------------------------------
    # Orders
    # -----------------------------------------------------------------------

    async def get_order_history(self, limit: int = 20) -> list[Order]:
        result = await self._call_tool("get_equity_orders")
        data = _extract_data(result)
        orders = []
        items = data if isinstance(data, list) else data.get("orders", [])
        for o in items[:limit]:
            orders.append(Order(
                id=o.get("id", ""),
                ticker=o.get("symbol", ""),
                side=o.get("side", ""),
                quantity=float(o.get("quantity", 0)),
                price=float(o["price"]) if o.get("price") else None,
                status=o.get("state", o.get("status", "")),
                created_at=o.get("created_at", ""),
            ))
        return orders

    async def review_order(
        self, ticker: str, side: str, quantity: float
    ) -> OrderPreview:
        """Simulate an order and get pre-trade warnings."""
        result = await self._call_tool("review_equity_order", {
            "symbol": ticker,
            "side": side,
            "quantity": str(quantity),  # MCP expects string, not number
        })
        data = _extract_data(result)
        return OrderPreview(
            ticker=ticker,
            side=side,
            quantity=quantity,
            estimated_price=float(data.get("estimated_price", 0)),
            estimated_total=float(data.get("estimated_total", 0)),
            warnings=data.get("warnings", []),
        )

    async def place_order(
        self,
        ticker: str,
        side: str,
        quantity: float | str,
        order_type: str = "market",
        limit_price: float | None = None,
    ) -> Order:
        """Place an equity order in the agentic account."""
        args: dict[str, Any] = {
            "symbol": ticker,
            "side": side,
            "quantity": str(quantity),  # MCP expects string, not number
            "type": order_type,
        }
        if limit_price is not None:
            args["limit_price"] = limit_price

        result = await self._call_tool("place_equity_order", args)
        data = _extract_data(result)
        # Detect API errors disguised as text responses
        raw = data.get("raw", "")
        if raw:
            if "API error" in raw or "error" in raw.lower():
                raise RuntimeError(f"Robinhood order rejected: {raw.split(chr(10))[0][:120]}")
        return Order(
            id=data.get("id", ""),
            ticker=ticker,
            side=side,
            quantity=quantity,
            price=float(data["price"]) if data.get("price") else limit_price,
            status=data.get("state", data.get("status", "submitted")),
            created_at=data.get("created_at", ""),
        )

    async def cancel_order(self, order_id: str) -> bool:
        result = await self._call_tool("cancel_equity_order", {"order_id": order_id})
        return True

    # -----------------------------------------------------------------------
    # Quotes & Research
    # -----------------------------------------------------------------------

    async def get_quotes(self, tickers: list[str]) -> dict[str, float]:
        """Get current prices for a list of tickers."""
        result = await self._call_tool("get_equity_quotes", {"symbols": tickers}, inject_account=False)
        data = _extract_data(result)
        quotes = {}
        # Response: {data: {results: [{quote: {symbol, last_trade_price, ...}}]}}
        items = data if isinstance(data, list) else data.get("results", data.get("quotes", []))
        for item in items:
            q = item.get("quote", item) if isinstance(item, dict) else item
            symbol = q.get("symbol", "")
            price = float(q.get("last_trade_price", q.get("price", 0)))
            if symbol:
                quotes[symbol] = price
        return quotes

    async def get_analyst_notes(self, ticker: str | None = None) -> list[dict]:
        """Get analyst notes — optionally filtered by ticker."""
        args: dict[str, Any] = {}
        if ticker:
            args["symbol"] = ticker
        result = await self._call_tool("search", args)
        data = _extract_data(result)
        notes = data if isinstance(data, list) else data.get("notes", [])
        return notes

    # -----------------------------------------------------------------------
    # Watchlist
    # -----------------------------------------------------------------------

    async def get_watchlists(self) -> list[dict]:
        result = await self._call_tool("get_watchlists")
        return _extract_data(result)

    async def add_to_watchlist(self, ticker: str) -> bool:
        await self._call_tool("add_to_watchlist", {"symbol": ticker})
        return True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract_data(result: Any) -> Any:
    """Extract data from MCP tool result, handling various response formats.

    Robinhood's MCP wraps every payload as {"data": <payload>, "guide": "..."}.
    We unwrap the `data` envelope so callers see the actual payload directly.
    """
    payload: Any = result
    if hasattr(result, "content"):
        for block in result.content:
            if hasattr(block, "text"):
                try:
                    payload = json.loads(block.text)
                except (json.JSONDecodeError, TypeError):
                    return {"raw": block.text}
                break

    # Unwrap {"data": ..., "guide": ...} envelope
    if isinstance(payload, dict) and "data" in payload and set(payload) <= {"data", "guide"}:
        payload = payload["data"]

    return payload if isinstance(payload, (dict, list)) else {}


def _find_account_number(data: Any) -> str | None:
    """Extract agentic account number from get_accounts response.

    Robinhood returns: {"data": {"accounts": [...]}}
    We look for the account with agentic_allowed=true.
    If none found, fall back to any account.
    """
    # Unwrap {"data": ...} envelope
    if isinstance(data, dict) and "data" in data:
        data = data["data"]

    # Collect accounts list from various shapes
    accounts: list[dict] = []
    if isinstance(data, dict):
        accounts = data.get("accounts", data.get("results", []))
        if not accounts:
            # Maybe data itself is an account
            for key in ("account_number", "accountNumber", "account_id"):
                if key in data:
                    return str(data[key])
    elif isinstance(data, list):
        accounts = data

    if not accounts:
        return None

    # Prefer the agentic account
    for acc in accounts:
        if isinstance(acc, dict) and acc.get("agentic_allowed"):
            for key in ("account_number", "accountNumber", "account_id"):
                if key in acc:
                    return str(acc[key])

    # Fallback: first account with an account_number
    for acc in accounts:
        if isinstance(acc, dict):
            for key in ("account_number", "accountNumber", "account_id"):
                if key in acc:
                    return str(acc[key])

    return None
