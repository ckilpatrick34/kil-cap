"""What a taker can actually buy right now, and the after-fee breakeven, from Kalshi's top of book.

Kalshi's market listing carries the size resting at the best bid / ask (`yes_bid_size_fp`, `yes_ask_size_fp`).
Buying YES lifts the YES ask; buying NO at 1 - yes_bid hits the YES bid, so its depth is the YES bid size.
Breakeven = price + taker fee (0.07 * p * (1 - p) per contract, before Kalshi's per-order round-up), i.e. the win
probability needed just to get the money back."""
from __future__ import annotations


def taker_fee(p: float) -> float:
    return 0.07 * p * (1 - p)


def exec_info(c: dict, side: str) -> dict | None:
    if side == "yes":
        price, size = c.get("yes_ask"), c.get("yes_ask_size")
    else:
        price = None if c.get("yes_bid") is None else round(1 - c["yes_bid"], 4)
        size = c.get("yes_bid_size")
    if price is None or not 0 < price < 1:
        return None
    be = price + taker_fee(price)
    return {"side": side, "price": price, "breakeven": round(be, 4),
            "depth": None if size is None else float(size),
            "depth_usd": None if size is None else round(float(size) * be, 2)}
