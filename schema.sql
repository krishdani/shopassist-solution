-- ShopAssist schema. Safe to run more than once.
create extension if not exists vector;

create table if not exists customers (
  customer_id text primary key,
  full_name   text not null,
  email       text not null unique,          -- login identity; unique index used by the identity check
  phone       text,
  city        text,
  created_at  date
);

create table if not exists products (
  product_id      text primary key,
  name            text not null,
  brand           text,
  category        text,
  price_inr       integer not null check (price_inr >= 0),
  mrp_inr         integer,
  warranty_months integer,
  returnable      boolean not null default true,
  stock           integer,
  manual_file     text
);
-- Product lookups by name ("AeroBook 14 Lite") use a case-insensitive prefix/contains search.
create index if not exists products_name_lower_idx on products (lower(name));

create table if not exists orders (
  order_id            text primary key,
  customer_id         text not null references customers(customer_id),
  order_date          date not null,
  status              text not null check (status in ('placed','packed','shipped','out_for_delivery','delivered','cancelled','returned')),
  delivered_at        date,
  total_inr           integer not null,
  payment_method      text not null,
  razorpay_payment_id text,
  shipping_city       text
);
-- "All orders for this customer" (and the admin page) filter by customer.
create index if not exists orders_customer_idx on orders (customer_id);

create table if not exists order_items (
  order_id       text not null references orders(order_id) on delete cascade,
  line_no        integer not null,
  product_id     text not null references products(product_id),
  quantity       integer not null check (quantity > 0),
  unit_price_inr integer not null,
  primary key (order_id, line_no)
);

create table if not exists shipments (
  tracking_id text primary key,
  order_id    text not null unique references orders(order_id),   -- one shipment per order; unique doubles as the lookup index
  carrier     text,
  status      text not null,
  last_update timestamptz,
  eta         date
);

create table if not exists doc_chunks (
  id          bigserial primary key,
  document    text not null,              -- e.g. manuals/voltra_aerobook_14_manual.pdf
  product_id  text references products(product_id),
  section     text,
  page        integer,                    -- null for Markdown policies
  content     text not null,
  content_hash text not null unique,      -- makes re-ingestion idempotent (insert ... on conflict do nothing)
  embedding   vector(1536)
);
-- Approximate nearest-neighbour search for retrieval (cosine distance).
create index if not exists doc_chunks_embedding_idx on doc_chunks using hnsw (embedding vector_cosine_ops);

create table if not exists conversations (
  id                    text primary key,
  verified_customer_id  text references customers(customer_id),   -- set only by code after an order id + email match
  verified_order_ids    text[] not null default '{}',
  created_at            timestamptz not null default now()
);

create table if not exists messages (
  id              bigserial primary key,
  conversation_id text not null references conversations(id) on delete cascade,
  role            text not null check (role in ('user','assistant')),
  content         text not null,
  route           text,                   -- which path answered: llm, cache, order_fast_path, ...
  prompt_tokens   integer default 0,
  completion_tokens integer default 0,
  cost_usd        numeric(10,6) default 0,
  created_at      timestamptz not null default now()
);
-- Loading a conversation's history in order.
create index if not exists messages_conv_idx on messages (conversation_id, id);

create table if not exists tickets (
  id              bigserial primary key,
  conversation_id text references conversations(id),
  order_id        text references orders(order_id),
  summary         text not null,
  priority        text not null check (priority in ('low','medium','high')),
  status          text not null default 'open' check (status in ('open','in_progress','resolved')),
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);
-- The admin page filters by status and sorts by newest.
create index if not exists tickets_status_idx on tickets (status, created_at desc);

-- Answer cache for repeated document questions (token saving).
create table if not exists answer_cache (
  question_key text primary key,          -- normalised question text
  answer       text not null,
  hits         integer not null default 0,
  created_at   timestamptz not null default now()
);

-- Bonus: refunds. One refund per order is enforced by the unique key, so retries never refund twice.
create table if not exists refunds (
  id            bigserial primary key,
  order_id      text not null unique references orders(order_id),
  amount_inr    integer not null,
  status        text not null check (status in ('pending_approval','processing','processed','failed','rejected','simulated')),
  razorpay_refund_id text,
  reason        text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

-- Keyword search next to vector search: exact things like error codes ("E-087") and model names
-- are matched by words, not by meaning. GIN index makes the full-text match fast.
alter table doc_chunks add column if not exists tsv tsvector
  generated always as (to_tsvector('simple', coalesce(section,'') || ' ' || content)) stored;
create index if not exists doc_chunks_tsv_idx on doc_chunks using gin (tsv);
