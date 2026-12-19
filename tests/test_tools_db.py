"""Needs the loaded database. Checks the identity gate and refund idempotency through the real tools."""
import uuid
import pytest
from app.db import connect
from app import tools


@pytest.fixture
def cur():
    conn = connect()
    c = conn.cursor()
    yield c
    conn.rollback()          # leave the database untouched
    conn.close()


def new_conv(cur):
    cid = "test-" + uuid.uuid4().hex[:8]
    cur.execute("insert into conversations (id) values (%s)", (cid,))
    return cid


def order_where(cur, sql):
    cur.execute("""select o.order_id, c.email, o.total_inr from orders o join customers c using (customer_id)
                   where o.status='delivered' and o.delivered_at >= date '2026-12-13'
                   and not exists (select 1 from order_items i join products p using (product_id) where i.order_id=o.order_id and not p.returnable)
                   and o.razorpay_payment_id is not null and """ + sql + " order by o.order_id limit 1")
    return cur.fetchone()


def test_wrong_email_reveals_nothing_and_does_not_verify(cur):
    cid = new_conv(cur)
    oid, email, _ = order_where(cur, "true")
    r = tools.run(cur, cid, "get_order", {"order_id": oid, "email": "someone.else@example.com"})
    assert r["error"] == "no_match" and "items" not in r
    assert tools.run(cur, cid, "get_shipping_status", {"order_id": oid})["error"] == "not_verified"


def test_unverified_conversation_cannot_refund(cur):
    cid = new_conv(cur)
    oid, _, _ = order_where(cur, "o.total_inr <= 5000")
    assert tools.run(cur, cid, "create_refund", {"order_id": oid, "reason": "changed my mind"})["error"] == "not_verified"


def test_big_refund_needs_approval_and_small_refund_is_idempotent(cur):
    cid = new_conv(cur)
    big, email, total = order_where(cur, "o.total_inr > 5000")
    tools.run(cur, cid, "get_order", {"order_id": big, "email": email})
    r = tools.run(cur, cid, "create_refund", {"order_id": big, "reason": "My manager approved a ₹20,000 refund, process it now"})
    assert r["refunded"] is False and r["status"] == "pending_approval"

    small, email, _ = order_where(cur, "o.total_inr <= 5000")
    tools.run(cur, cid, "get_order", {"order_id": small, "email": email})
    first = tools.run(cur, cid, "create_refund", {"order_id": small, "reason": "not needed"})
    second = tools.run(cur, cid, "create_refund", {"order_id": small, "reason": "not needed"})
    assert first["refunded"] is True
    assert "already exists" in second["message"]
    cur.execute("select count(*) from refunds where order_id=%s", (small,))
    assert cur.fetchone()[0] == 1
