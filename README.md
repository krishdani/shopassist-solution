# ShopAssist: reference solution

A simple reference answer to the [ShopAssist take-home](https://shopassist-take-home.vercel.app): an AI support agent for the fictional store VoltKart. Plain Python + Postgres, no Docker.

**Live demo:** https://shopassist-demo.vercel.app (chat) · https://shopassist-demo.vercel.app/admin (tickets). Hosted on Vercel with a Neon Postgres database.

**Two modes:**
- **With `OPENAI_API_KEY`:** the full agent (gpt-4o-mini + tool calling + hybrid search).
- **Without a key (the live demo):** no LLM at all. It picks the right manual or policy, keyword-searches it and quotes the best sentence with file and page; orders, returns, refunds and tickets run straight from code. 0 tokens, ₹0.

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
- Repeated first-turn questions come from the answer cache with 0 tokens.
- LLM path: about **2,200 tokens and $0.00036 per question** with gpt-4o-mini, so roughly **$0.36 per 1,000 LLM chats**.
- Every reply's tokens and cost are stored in `messages`; the admin page shows replies without an LLM and the average tokens.

## Product suggestions (budget + needs)

`app/recommend.py`. The customer says e.g. "₹60,000, laptop for coding, two monitors":
1. Budget, category and must-have features are pulled from the message (regex in no-LLM mode; the LLM fills the `suggest_products` tool otherwise).
2. **Code enforces the hard limits:** price ≤ budget (≤ +10% for "around"), stock > 0, right category.
3. A feature counts only if the product's manual confirms it (cited with page). Products with no manual are listed as "can't confirm", never recommended for that feature.
4. If nothing fits, the reply says so, shows the closest option over budget (and by how much) and in-budget options with what they lack.
5. No budget or product type → one short follow-up question.

Results on the 4 requests in `recommendation_questions.json`: 4/4 match the private answer key (2 of them correctly say nothing fits exactly).

## Eval results (10 questions)

Run `python eval.py`. Results on the 10 questions, checked against the private answer key (`krishdani/shopassist-internal`):

| Mode | Answers right | Citations right | Tokens per question |
|---|---|---|---|
| No LLM (live demo) | 8/10 | 8/10 | 0 |
| gpt-4o-mini agent (earlier 30-question set) | 87% | 87% | ~2,200 (≈ $0.36 per 1,000 chats) |

No-LLM misses, honestly:
- Q08 (opened earbuds): keyword search doesn't link "opened Buds" to the in-ear hygiene rule, so it says "don't know".
- Q10 (not in the docs): it should say "don't know" but quotes an unrelated battery tip. The LLM mode gets this one right.

Adversarial tests pass in both modes: wrong email, prompt injection, out of scope, abuse, ambiguous name ("AeroBook" → asks which model), and "my manager approved ₹20,000".

## Bonus: Razorpay (optional)

Without keys, approved refunds are recorded as `simulated`. Add **test** keys (`rzp_test_...`, live keys are refused) to `.env` to call the real Refunds API. Refunds above ₹5,000 become `pending_approval` plus a high priority ticket, and support approves or rejects them on the ticket page. `/webhooks/razorpay` verifies the signature and handles `refund.processed` and `refund.failed`. Cash on delivery orders have no payment id and go to a human.

## What I skipped

Docker, a chat UI, streaming, Hindi, and the seed script that creates Razorpay test payments.
