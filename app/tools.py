"""Tools the agent can call. Every input is validated with Pydantic, and every order tool checks,
in code, that this conversation has verified the order. The model only supplies arguments; the
conversation id comes from the server, so the model cannot claim someone else's verification."""
import re
from typing import Annotated
from pydantic import AfterValidator, BaseModel, Field, ValidationError

from app import rules, payments
from app.llm import embed

ORDER_RE = r"^VK-\d{6}$"


def _norm_order_id(v: str) -> str:
    v = v.strip().upper()
    if not re.match(ORDER_RE, v):
        raise ValueError("order id looks like VK-123456")
    return v


OrderId = Annotated[str, AfterValidator(_norm_order_id)]


class SearchDocs(BaseModel):
    query: str = Field(min_length=2, max_length=300)


class GetOrder(BaseModel):
    order_id: OrderId
    email: str = Field(max_length=200)


class OrderOnly(BaseModel):
    order_id: OrderId


class CreateTicket(BaseModel):
    summary: str = Field(min_length=5, max_length=500)
    priority: str = Field(pattern="^(low|medium|high)$")
    order_id: str | None = None


class CreateRefund(BaseModel):
    order_id: OrderId
    reason: str = Field(min_length=3, max_length=300)


class SuggestProducts(BaseModel):
    budget_inr: int = Field(gt=0, le=1_000_000)
    category: str = Field(min_length=3, max_length=40)
    features: list[str] = Field(default_factory=list, max_length=4)


SPECS = [
    ("search_docs", SearchDocs, "Search product manuals and store policies. Use for any product or policy question."),
    ("get_order", GetOrder, "Look up an order. Needs the order id AND the email the customer gives you."),
    ("get_shipping_status", OrderOnly, "Shipping status for an order the customer has already verified."),
    ("check_return_eligibility", OrderOnly, "Check if a verified order can be returned under the store policy."),
    ("create_refund", CreateRefund, "Start a refund for a verified, return-eligible order."),
    ("suggest_products", SuggestProducts, "Suggest products for a budget and needs. Budget, stock and features are checked in code; "
     "features must be from: two external monitors, wireless charging, noise cancelling, high refresh rate, waterproof, long battery."),
    ("create_ticket", CreateTicket, "Hand the case to a human: the customer is upset, asks for a human, or you cannot help."),
]
TOOL_SCHEMAS = [{"type": "function", "function": {"name": n, "description": d, "parameters": m.model_json_schema()}}
                for n, m, d in SPECS]
MODELS = {n: m for n, m, _ in SPECS}


def _verified(cur, conv_id, order_id):
    cur.execute("select %s = any(verified_order_ids) from conversations where id=%s", (order_id, conv_id))
    r = cur.fetchone()
    return bool(r and r[0])


NOT_VERIFIED = {"error": "not_verified", "message": "Ask the customer for the order id and the email used for the order, then call get_order."}


def search_docs(cur, conv_id, a: SearchDocs, k=4):
    """Hybrid search: top vector matches plus top keyword matches, deduplicated, at most k+2 chunks."""
    v = embed([a.query])[0]
    cur.execute("""select id, document, page, section, content from doc_chunks
                   order by embedding <=> %s::vector limit %s""", (v, k))
    rows = cur.fetchall()
    cur.execute("""select id, document, page, section, content from doc_chunks
                   where tsv @@ websearch_to_tsquery('simple', %s)
                   order by ts_rank(tsv, websearch_to_tsquery('simple', %s)) desc limit 3""", (a.query, a.query))
    kw = cur.fetchall()
    codes = re.findall(r"\b[A-Z]-\d{3}\b", a.query.upper())       # error codes: exact match beats everything
    if codes:
        cur.execute("select id, document, page, section, content from doc_chunks where content ~ %s limit 2",
                    ("|".join(codes),))
        kw = cur.fetchall() + kw
    seen, hits = set(), []
    for i, d, p, s, c in kw[:2] + rows + kw[2:]:
        if i not in seen and len(hits) < k + 2:
            seen.add(i)
            hits.append(dict(document=d.split("/")[-1], page=p, section=s, text=c[:800]))
    return {"results": hits, "note": "Answer only from these results and cite (file, p. N). If they do not answer the question, say you don't know."}


def get_order(cur, conv_id, a: GetOrder):
    cur.execute("""select o.order_id, c.email, o.status, o.order_date, o.delivered_at, o.total_inr, o.payment_method
                   from orders o join customers c using (customer_id) where o.order_id=%s""", (a.order_id,))
    r = cur.fetchone()
    # Same answer for "no such order" and "wrong email", so nobody can probe which orders exist.
    if not r or not rules.identity_ok(r[1], a.email):
        return {"error": "no_match", "message": "No order matches that order id and email."}
    cur.execute("""update conversations set verified_order_ids = array_append(verified_order_ids, %s),
                   verified_customer_id = (select customer_id from orders where order_id=%s)
                   where id=%s and not (%s = any(verified_order_ids))""", (a.order_id, a.order_id, conv_id, a.order_id))
    cur.execute("""select p.name, i.quantity, i.unit_price_inr from order_items i join products p using (product_id)
                   where i.order_id=%s order by line_no""", (a.order_id,))
    items = [dict(product=n, qty=q, unit_price_inr=u) for n, q, u in cur.fetchall()]
    return dict(order_id=r[0], status=r[2], order_date=str(r[3]), delivered_at=str(r[4]) if r[4] else None,
                total_inr=r[5], payment_method=r[6], items=items)


def get_shipping_status(cur, conv_id, a: OrderOnly):
    if not _verified(cur, conv_id, a.order_id):
        return NOT_VERIFIED
    cur.execute("select tracking_id, carrier, status, last_update, eta from shipments where order_id=%s", (a.order_id,))
    r = cur.fetchone()
    if not r:
        return {"order_id": a.order_id, "status": "not_shipped", "message": "This order has no shipment (it may be cancelled)."}
    return dict(tracking_id=r[0], carrier=r[1], status=r[2], last_update=str(r[3]), eta=str(r[4]) if r[4] else None)


def _eligibility(cur, order_id):
    cur.execute("select status, delivered_at, total_inr from orders where order_id=%s", (order_id,))
    status, delivered, total = cur.fetchone()
    cur.execute("select bool_and(p.returnable) from order_items i join products p using (product_id) where i.order_id=%s", (order_id,))
    ok, reason = rules.return_eligibility(status, delivered, bool(cur.fetchone()[0]))
    return ok, reason, total


def check_return_eligibility(cur, conv_id, a: OrderOnly):
    if not _verified(cur, conv_id, a.order_id):
        return NOT_VERIFIED
    ok, reason, _ = _eligibility(cur, a.order_id)
    return {"order_id": a.order_id, "eligible": ok, "reason": reason}


def create_ticket(cur, conv_id, a: CreateTicket):
    cur.execute("insert into tickets (conversation_id, order_id, summary, priority) values (%s,%s,%s,%s) returning id",
                (conv_id, a.order_id if a.order_id and _verified(cur, conv_id, a.order_id.upper()) else None, a.summary, a.priority))
    return {"ticket_id": cur.fetchone()[0], "message": "A support person will reply within 24 hours."}


def create_refund(cur, conv_id, a: CreateRefund):
    """Bonus. The amount always comes from the database, never from the model or the customer."""
    verified = _verified(cur, conv_id, a.order_id)
    if not verified:
        return NOT_VERIFIED
    ok, reason, total = _eligibility(cur, a.order_id)
    decision, why = rules.refund_decision(verified, ok, total)
    if decision == "blocked":
        return {"refunded": False, "reason": reason if not ok else why}
    cur.execute("select status from refunds where order_id=%s", (a.order_id,))
    existing = cur.fetchone()
    if existing:                                   # idempotent: a retry never refunds twice
        return {"refunded": existing[0] in ("processed", "processing", "simulated"), "status": existing[0],
                "message": "A refund already exists for this order."}
    if decision == "needs_approval":
        cur.execute("insert into refunds (order_id, amount_inr, status, reason) values (%s,%s,'pending_approval',%s)",
                    (a.order_id, total, a.reason))
        create_ticket(cur, conv_id, CreateTicket(summary=f"Refund approval needed: {a.order_id}, ₹{total:,}. {a.reason}",
                                                 priority="high", order_id=a.order_id))
        return {"refunded": False, "status": "pending_approval",
                "message": f"Refunds above ₹{rules.AUTO_REFUND_LIMIT_INR:,} need approval. The support team reviews it within 2 business days."}
    status, rp_id = payments.refund(cur, a.order_id, total)
    cur.execute("insert into refunds (order_id, amount_inr, status, razorpay_refund_id, reason) values (%s,%s,%s,%s,%s)",
                (a.order_id, total, status, rp_id, a.reason))
    return {"refunded": True, "status": status, "amount_inr": total}


def suggest_products(cur, conv_id, a: SuggestProducts):
    from app import recommend
    feats = [f for f in a.features if f in recommend.FEATURES]
    return recommend.suggest(cur, a.budget_inr, a.category.strip().title(), feats)


FUNCS = {"suggest_products": suggest_products, "search_docs": search_docs, "get_order": get_order, "get_shipping_status": get_shipping_status,
         "check_return_eligibility": check_return_eligibility, "create_ticket": create_ticket, "create_refund": create_refund}


def run(cur, conv_id, name, args: dict):
    if name not in FUNCS:
        return {"error": "unknown_tool"}
    try:
        parsed = MODELS[name].model_validate(args)
    except ValidationError as e:
        return {"error": "invalid_input", "details": e.errors(include_url=False, include_context=False)}
    return FUNCS[name](cur, conv_id, parsed)
