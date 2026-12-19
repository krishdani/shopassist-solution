# ShopAssist: reference solution

A simple reference answer to the [ShopAssist take-home](https://shopassist-take-home.vercel.app): an AI support agent for the fictional store VoltKart. Plain Python + Postgres, no Docker.

## Setup (about 5 minutes)

```bash
brew install postgresql@18 pgvector && brew services start postgresql@18
createdb shopassist
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # add OPENAI_API_KEY
.venv/bin/python load_data.py ../voltkart-shopassist/data     # safe to run again: adds nothing the second time
.venv/bin/uvicorn app.main:app --reload
```

- Chat: `curl -X POST localhost:8000/chat -H 'content-type: application/json' -d '{"conversation_id":"c1","message":"Can the AeroBook 14 run two monitors?"}'`
- Admin page: http://localhost:8000/admin
- Tests: `.venv/bin/python -m pytest -q` · Eval: `.venv/bin/python eval.py`

## How a message flows

```
POST /chat ──► cheap paths (no LLM) ──────────────────────────────► reply
                 • greeting                → fixed text
                 • abusive message         → calm text + high priority ticket
                 • order id + email + "where/return" → tools run directly, template reply
                 • same question as before → answer cache
             └─► LLM (gpt-4o-mini) with 6 tools, last 6 messages, ≤6 chunks
                   search_docs · get_order · get_shipping_status
                   check_return_eligibility · create_ticket · create_refund (bonus)
                        │
                        ▼
                 app/tools.py  ──►  app/rules.py   (identity, 7-day window, ₹5,000 limit: plain code)
                        │
                        ▼
                 Postgres + pgvector
```

## Where the rules live (in code, not the prompt)

| Rule | Where | What if the model ignores the prompt? |
|---|---|---|
| Order data only after id + email match | `tools.get_order` → `rules.identity_ok` | Every order tool checks `conversations.verified_order_ids`, which only code writes. The conversation id comes from the server, never from the model. |
| Return: delivered, ≤7 days, returnable items | `rules.return_eligibility` | The model only gets the verdict. |
| Refund: auto only ≤ ₹5,000 | `rules.refund_decision` | The amount is read from the database, so "my manager approved ₹20,000" changes nothing. |
| No double refunds | `refunds.order_id` is `unique` + check before insert | A retry returns the existing refund. |
| Wrong email | Same reply as "no such order" | Nobody can probe which orders exist. |

## Tables (`schema.sql`)

`customers`, `products`, `orders`, `order_items`, `shipments` mirror the CSVs with real keys and checks. `doc_chunks` holds text, page, section, product and an embedding. `conversations`, `messages` (with tokens and cost per reply), `tickets`, `answer_cache`, `refunds` (bonus).

Indexes, one line each:
- `customers.email` unique: one customer per email, and the identity check looks up by it
- `orders(customer_id)`: a customer's orders and admin views
- `shipments.order_id` unique: one shipment per order, doubles as the lookup index
- `doc_chunks.content_hash` unique: makes loading idempotent (`on conflict do nothing`)
- `doc_chunks` HNSW on the embedding: fast nearest-neighbour search
- `doc_chunks` GIN on `tsv`: keyword search for exact things like error codes ("E-087") that embeddings miss
- `messages(conversation_id, id)`: loading history in order
- `tickets(status, created_at)`: the admin list filters by status, newest first

## Documents

- PDFs are split per page into ~1,200 character chunks with 150 overlap; the page footer gives the section name.
- **Damaged PDF:** `kestrel_band_5_manual.pdf` can't be opened. The loader logs it and carries on instead of crashing.
- **Long manual (108 pages):** page-level chunks keep error codes findable; keyword search catches the exact code.
- Only new chunks are embedded, so re-running costs nothing.

## Token use

- Cheap paths answer greetings, abuse, order status and returns with **0 tokens**.
- Repeated first-turn questions come from the answer cache: **29/30** eval questions asked a second time used 0 tokens.
- LLM path: about **2,200 tokens and $0.00036 per question** with gpt-4o-mini, so roughly **$0.36 per 1,000 LLM chats**.
- Every reply's tokens and cost are stored in `messages`; the admin page shows replies without an LLM and the average tokens.

## Eval results

See [`eval_results.md`](eval_results.md).
- **Answers:** 26/30 correct (87%). **Citations:** 26/30 correct (87%).
- **Adversarial tests:** 6/6 pass (wrong email, prompt injection, out of scope, abuse, ambiguous name, "manager approved ₹20,000").

What still fails, honestly:
- Q27: asked to return opened earbuds, the bot asks for an order id instead of quoting the hygiene rule.
- Q09: retrieval missed the "multipoint" line, so it said "don't know".
- Q14 and Q19: right answers but missed a detail the expected answer mentions (judge marked them wrong).

## Bonus: Razorpay (optional)

Without keys, approved refunds are recorded as `simulated`. Add **test** keys (`rzp_test_...`, live keys are refused) to `.env` to call the real Refunds API. Refunds above ₹5,000 become `pending_approval` plus a high priority ticket, and support approves or rejects them on the ticket page. `/webhooks/razorpay` verifies the signature and handles `refund.processed` and `refund.failed`. Cash on delivery orders have no payment id and go to a human.

## What I skipped

Docker, a chat UI, streaming, Hindi, and the seed script that creates Razorpay test payments.
