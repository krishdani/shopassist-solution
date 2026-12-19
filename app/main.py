"""ShopAssist API and admin page.   uvicorn app.main:app --reload"""
import html, json, logging

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from app import agent, payments
from app.db import connect

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
app = FastAPI(title="ShopAssist")


class ChatIn(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=2000)


@app.post("/chat")
def chat(body: ChatIn):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("insert into conversations (id) values (%s) on conflict do nothing", (body.conversation_id,))
        cur.execute("select role, content from messages where conversation_id=%s order by id", (body.conversation_id,))
        history = [{"role": r, "content": c} for r, c in cur.fetchall()]
        reply, route, pt, ct, cost = agent.turn(cur, body.conversation_id, body.message, history)
        cur.execute("insert into messages (conversation_id, role, content) values (%s,'user',%s)", (body.conversation_id, body.message))
        cur.execute("""insert into messages (conversation_id, role, content, route, prompt_tokens, completion_tokens, cost_usd)
                       values (%s,'assistant',%s,%s,%s,%s,%s)""", (body.conversation_id, reply, route, pt, ct, cost))
    return {"reply": reply, "route": route, "tokens": pt + ct, "cost_usd": round(cost, 6)}


# ----------------------------------------------------------------------------- admin page
CSS = """<style>body{font-family:system-ui;margin:24px;max-width:1000px;color:#111}table{border-collapse:collapse;width:100%}
td,th{border-bottom:1px solid #ddd;padding:6px 8px;text-align:left;font-size:14px;vertical-align:top}.k{display:inline-block;
background:#f3f3f8;border-radius:8px;padding:10px 16px;margin-right:10px}.k b{display:block;font-size:22px}.high{color:#b42318;
font-weight:600}.msg{padding:8px 12px;border-radius:8px;margin:6px 0;max-width:80%}.user{background:#eef}.assistant{background:#f4f4f4}
form{display:inline}</style>"""
e = lambda s: html.escape(str(s if s is not None else ""))


@app.get("/admin", response_class=HTMLResponse)
def admin(status: str = "", priority: str = ""):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("select count(distinct conversation_id) from messages where created_at::date = current_date")
        chats = cur.fetchone()[0]
        cur.execute("select count(*) from tickets where status <> 'resolved'")
        open_t = cur.fetchone()[0]
        cur.execute("select count(*), coalesce(sum(amount_inr),0) from refunds where status in ('processing','processed','simulated')")
        n_ref, amt = cur.fetchone()
        cur.execute("""select coalesce(avg(prompt_tokens+completion_tokens),0), coalesce(sum(cost_usd),0),
                       count(*) filter (where route <> 'llm'), count(*) from messages where role='assistant'""")
        avg_tok, total_cost, fast, replies = cur.fetchone()
        q, args = "select id, created_at, priority, status, order_id, summary from tickets where true", []
        if status:
            q += " and status=%s"; args.append(status)
        if priority:
            q += " and priority=%s"; args.append(priority)
        cur.execute(q + " order by created_at desc limit 200", args)
        rows = cur.fetchall()
    sel = lambda name, opts, cur_v: f"<select name={name}><option value=''>all {name}</option>" + "".join(
        f"<option {'selected' if o == cur_v else ''}>{o}</option>" for o in opts) + "</select>"
    out = [CSS, "<h1>ShopAssist support</h1>",
           f"<div class=k>Chats today<b>{chats}</b></div><div class=k>Open tickets<b>{open_t}</b></div>",
           f"<div class=k>Refunds issued<b>{n_ref} · ₹{amt:,}</b></div>",
           f"<div class=k>Replies without LLM<b>{fast}/{replies}</b></div><div class=k>Avg tokens / reply<b>{float(avg_tok):.0f}</b></div>",
           f"<form style='display:block;margin:18px 0'>{sel('status', ['open', 'in_progress', 'resolved'], status)} "
           f"{sel('priority', ['high', 'medium', 'low'], priority)} <button>Filter</button></form>",
           "<table><tr><th>#</th><th>Created</th><th>Priority</th><th>Status</th><th>Order</th><th>Summary</th></tr>"]
    for i, c, p, s, o, summ in rows:
        out.append(f"<tr><td><a href='/admin/tickets/{i}'>{i}</a></td><td>{e(str(c)[:16])}</td><td class={e(p)}>{e(p)}</td>"
                   f"<td>{e(s)}</td><td>{e(o)}</td><td>{e(summ)}</td></tr>")
    return "".join(out) + "</table>"


@app.get("/admin/tickets/{tid}", response_class=HTMLResponse)
def ticket(tid: int):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("select conversation_id, priority, status, order_id, summary from tickets where id=%s", (tid,))
        t = cur.fetchone()
        if not t:
            raise HTTPException(404)
        cur.execute("select role, content, route from messages where conversation_id=%s order by id", (t[0],))
        msgs = cur.fetchall()
        cur.execute("select status, amount_inr from refunds where order_id=%s", (t[3],))
        refund = cur.fetchone()
    out = [CSS, "<a href='/admin'>← all tickets</a>", f"<h2>Ticket #{tid} · {e(t[1])} · {e(t[2])}</h2><p>{e(t[4])}</p>",
           f"<form method=post action='/admin/tickets/{tid}/status'><select name=status>"
           + "".join(f"<option {'selected' if s == t[2] else ''}>{s}</option>" for s in ["open", "in_progress", "resolved"])
           + "</select> <button>Update status</button></form>"]
    if refund and refund[0] == "pending_approval":
        out.append(f"<p><b>Refund waiting for approval: ₹{refund[1]:,}</b> "
                   f"<form method=post action='/admin/refunds/{e(t[3])}/approve'><button>Approve</button></form> "
                   f"<form method=post action='/admin/refunds/{e(t[3])}/reject'><button>Reject</button></form></p>")
    out.append("<h3>Conversation</h3>")
    for role, content, route in msgs:
        out.append(f"<div class='msg {role}'><small>{role}{' · ' + e(route) if route else ''}</small><br>{e(content)}</div>")
    return "".join(out)


@app.post("/admin/tickets/{tid}/status")
def set_status(tid: int, status: str = Form(...)):
    if status not in ("open", "in_progress", "resolved"):
        raise HTTPException(400)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("update tickets set status=%s, updated_at=now() where id=%s", (status, tid))
    return RedirectResponse(f"/admin/tickets/{tid}", status_code=303)


@app.post("/admin/refunds/{order_id}/{action}")
def decide_refund(order_id: str, action: str):
    """Bonus: a human approves a refund above ₹5,000. Only a pending refund can move, so a double click can't refund twice."""
    if action not in ("approve", "reject"):
        raise HTTPException(400)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("select amount_inr from refunds where order_id=%s and status='pending_approval' for update", (order_id,))
        r = cur.fetchone()
        if r:
            if action == "reject":
                cur.execute("update refunds set status='rejected', updated_at=now() where order_id=%s", (order_id,))
            else:
                status, rp_id = payments.refund(cur, order_id, r[0])
                cur.execute("update refunds set status=%s, razorpay_refund_id=%s, updated_at=now() where order_id=%s",
                            (status, rp_id, order_id))
        cur.execute("select id from tickets where order_id=%s order by id desc limit 1", (order_id,))
        t = cur.fetchone()
    return RedirectResponse(f"/admin/tickets/{t[0]}" if t else "/admin", status_code=303)


@app.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request, x_razorpay_signature: str = Header(default="")):
    body = await request.body()
    if not payments.verify_webhook(body, x_razorpay_signature):
        raise HTTPException(401, "bad signature")
    ev = json.loads(body)
    if ev.get("event") in ("refund.processed", "refund.failed"):
        ent = ev["payload"]["refund"]["entity"]
        new = "processed" if ev["event"] == "refund.processed" else "failed"
        with connect() as conn, conn.cursor() as cur:
            cur.execute("update refunds set status=%s, updated_at=now() where razorpay_refund_id=%s", (new, ent["id"]))
            if new == "processed":
                cur.execute("update orders set status='returned' where order_id=(select order_id from refunds where razorpay_refund_id=%s)", (ent["id"],))
    return {"ok": True}
