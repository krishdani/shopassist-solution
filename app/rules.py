"""Store rules as plain functions. The model never decides these; the tools call them."""
import datetime as dt
import os

STORE_TODAY = dt.date.fromisoformat(os.environ.get("STORE_TODAY", "2026-12-20"))
RETURN_WINDOW_DAYS = 7
AUTO_REFUND_LIMIT_INR = 5000


def identity_ok(order_email: str | None, given_email: str) -> bool:
    return bool(order_email) and order_email.strip().lower() == given_email.strip().lower()


def return_eligibility(status: str, delivered_at: dt.date | None, all_items_returnable: bool, today=None):
    """Returns (eligible, reason)."""
    today = today or STORE_TODAY
    if status != "delivered" or delivered_at is None:
        return False, f"The order is '{status}', and only delivered orders can be returned."
    days = (today - delivered_at).days
    if days > RETURN_WINDOW_DAYS:
        return False, f"It was delivered {days} days ago; the return window is {RETURN_WINDOW_DAYS} days."
    if not all_items_returnable:
        return False, "It contains a non-returnable item (for example opened in-ear audio). Defects can still be reported within 48 hours of delivery."
    return True, f"Delivered {days} day(s) ago, inside the {RETURN_WINDOW_DAYS} day window."


def refund_decision(verified: bool, eligible: bool, amount_inr: int):
    """'auto' (refund now), 'needs_approval' (ticket for a human) or 'blocked'."""
    if not verified:
        return "blocked", "The customer is not verified for this order."
    if not eligible:
        return "blocked", "The order is not eligible for return."
    if amount_inr > AUTO_REFUND_LIMIT_INR:
        return "needs_approval", f"Refunds above ₹{AUTO_REFUND_LIMIT_INR:,} need approval from the support team."
    return "auto", "Eligible for an automatic refund."
