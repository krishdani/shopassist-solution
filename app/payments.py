"""Bonus: Razorpay refunds in test mode. Optional: without keys, refunds are recorded as 'simulated'."""
import hashlib, hmac, os
import httpx

KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "")
KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "")
WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")


def enabled():
    if KEY_ID and not KEY_ID.startswith("rzp_test_"):
        raise RuntimeError("Only Razorpay TEST keys are allowed (rzp_test_...).")
    return bool(KEY_ID and KEY_SECRET)


def refund(cur, order_id, amount_inr):
    """Returns (status, razorpay_refund_id). The order id is the idempotency key on Razorpay's side too."""
    if not enabled():
        return "simulated", None
    cur.execute("select razorpay_payment_id from orders where order_id=%s", (order_id,))
    pay_id = cur.fetchone()[0]
    if not pay_id:
        return "failed", None            # cash on delivery: refunded by bank transfer, handled by a human
    r = httpx.post(f"https://api.razorpay.com/v1/payments/{pay_id}/refund", auth=(KEY_ID, KEY_SECRET), timeout=15,
                   json={"amount": amount_inr * 100, "receipt": order_id, "notes": {"order_id": order_id}},
                   headers={"X-Refund-Idempotency": order_id})
    if r.status_code >= 400:
        return "failed", None
    return "processing", r.json().get("id")


def verify_webhook(body: bytes, signature: str) -> bool:
    if not WEBHOOK_SECRET:
        return False
    expected = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")
