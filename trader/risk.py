"""AUD paper sizing. All monetary operations use Decimal, all quantities whole shares."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation

D = Decimal
ZERO = D(0)
ALLOCATION = D(5000)
LOSS_RATE = D("0.0025")
DAY_RATE = D("0.01")
WEEK_RATE = D("0.03")
SECTOR_RATE = D("0.40")
# Explicit planning assumptions, not a cap on exchange slippage or broker charges.
ROUND_TRIP_USD = D("2")
STOP_SLIPPAGE = D("0.001")


class PaperError(Exception):
    """Operator-visible policy rejection. Never include raw broker content."""


def require(value, reason):
    if not value:
        raise PaperError(reason)


def number(value):
    try:
        n = D(str(value))
    except InvalidOperation:
        raise PaperError("Missing or invalid financial input.") from None
    require(n.is_finite() and abs(n.adjusted()) <= 30, "Invalid financial input.")
    return n


def instant(value):
    try:
        at = datetime.fromisoformat(value)
        require(at.tzinfo is not None, "Timestamp must include a UTC offset.")
        return at
    except (TypeError, ValueError):
        raise PaperError("Missing observation time.") from None


def minutes_to_close(now: datetime) -> float | None:
    from .history import NY, _calendar

    session = now.astimezone(NY).date()
    calendar = _calendar()
    if not calendar.is_session(session):
        return None
    return (calendar.session_close(session).to_pydatetime() - now).total_seconds() / 60


def check_quote(candidate, now):
    age = now - instant(candidate.get("quoted_at"))
    require(timedelta() <= age <= timedelta(seconds=2), "Quote is stale or future dated.")
    require(now < instant(candidate.get("expires_at")), "The signal has expired.")
    ask, bid, stop = (number(candidate.get(field)) for field in ("ask", "bid", "stop"))
    require(ask >= bid > stop > 0, "Invalid spread or protective stop.")
    require(ask % D(".01") == 0 and stop % D(".01") == 0, "Requires cent ticks.")
    sector = candidate.get("sector")
    require(
        isinstance(sector, str) and sector.strip().lower() not in ("", "unknown", "n/a", "none"),
        "Unknown sector.",
    )


def entry_window(now):
    from .history import NY, _calendar

    left = minutes_to_close(now)
    session = now.astimezone(NY).date()
    require(left is not None and left > 30, "Outside entry hours.")
    require(
        now >= _calendar().session_open(session).to_pydatetime() + timedelta(minutes=20),
        "Waiting for opening range confirmation.",
    )


@dataclass(frozen=True)
class Capacity:
    equity: Decimal
    buying_power: Decimal
    day_open: Decimal
    week_open: Decimal
    day_loss: Decimal = ZERO
    week_loss: Decimal = ZERO
    risk: Decimal = ZERO
    gross: Decimal = ZERO
    sector: Decimal = ZERO
    count: int = 0


def size(cap: Capacity, entry: Decimal, stop: Decimal, fx: Decimal, *, forward=False) -> dict:
    require(entry > stop > ZERO and fx > ZERO, "Invalid entry, stop or FX.")
    require(0 <= cap.count < 3, "Position cap reached.")
    require(
        min(cap.risk, cap.gross, cap.sector, cap.day_loss, cap.week_loss) >= 0,
        "Invalid risk ledger.",
    )
    equity = cap.equity if forward else min(ALLOCATION, cap.equity)
    target = equity * LOSS_RATE
    remaining = equity
    for opening, spend, rate in (
        (cap.day_open, cap.day_loss, DAY_RATE),
        (cap.week_open, cap.week_loss, WEEK_RATE),
    ):
        floor = opening * (1 - rate)
        require(equity > floor, "Marked equity breached a loss floor.")
        remaining = min(remaining, opening * rate - spend - cap.risk, equity - floor - cap.risk)
    notional = min(equity - cap.gross, equity * SECTOR_RATE - cap.sector, cap.buying_power)
    fees = ROUND_TRIP_USD * fx
    unit = (entry - stop + stop * STOP_SLIPPAGE) * fx
    # A minimum can exceed the per-entry target in the simulator only. The portfolio
    # loss allowance, buying power and exposure limits stay binding.
    one = (unit + fees).quantize(D(".01"), rounding=ROUND_CEILING)
    if forward and one > target:
        require(one <= remaining, "Minimum share exceeds portfolio loss allowance.")
        require(entry * fx + fees <= notional, "Minimum share exceeds available exposure.")
        return {
            "quantity": 1,
            "risk_aud": str(one),
            "gross_aud": str(entry * fx),
            "floor_override": True,
        }
    loss_limit = min(target, remaining)
    qty = int(min((loss_limit - fees) / unit, (notional - fees) / (entry * fx)))
    require(qty > 0, "No whole share fits risk, sector, allocation and buying power limits.")
    risk = (qty * unit + fees).quantize(D(".01"), rounding=ROUND_CEILING)
    if risk > loss_limit:
        qty -= 1
        require(qty > 0, "Rounded risk exceeds the remaining budget.")
        risk = (qty * unit + fees).quantize(D(".01"), rounding=ROUND_CEILING)
        require(risk <= loss_limit, "Rounded risk exceeds the remaining budget.")
    return {"quantity": qty, "risk_aud": str(risk), "gross_aud": str(qty * entry * fx)}
