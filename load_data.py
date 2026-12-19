"""Load the VoltKart CSVs and documents into Postgres. Safe to run again: nothing is duplicated.

    python load_data.py /path/to/voltkart_sample_data
"""
import csv, hashlib, re, sys
from pathlib import Path

from pypdf import PdfReader
from app.db import connect
from app.llm import embed

CHUNK_CHARS = 1200      # ~300 tokens: small enough to send only a few, big enough to keep a spec row whole
OVERLAP = 150


def load_csvs(cur, data: Path):
    rows = lambda f: list(csv.DictReader(open(data / f, encoding="utf-8")))
    for r in rows("customers.csv"):
        cur.execute("""insert into customers values (%(customer_id)s,%(full_name)s,lower(%(email)s),%(phone)s,%(city)s,%(created_at)s)
                       on conflict (customer_id) do update set email=excluded.email, full_name=excluded.full_name""", r)
    for r in rows("products.csv"):
        r["returnable"] = r["returnable"] == "true"
        r["manual_file"] = r["manual_file"] or None
        cur.execute("""insert into products values (%(product_id)s,%(name)s,%(brand)s,%(category)s,%(price_inr)s,%(mrp_inr)s,
                       %(warranty_months)s,%(returnable)s,%(stock)s,%(manual_file)s)
                       on conflict (product_id) do update set price_inr=excluded.price_inr, stock=excluded.stock""", r)
    for r in rows("orders.csv"):
        r["delivered_at"] = r["delivered_at"] or None
        r["razorpay_payment_id"] = r["razorpay_payment_id"] or None
        cur.execute("""insert into orders values (%(order_id)s,%(customer_id)s,%(order_date)s,%(status)s,%(delivered_at)s,
                       %(total_inr)s,%(payment_method)s,%(razorpay_payment_id)s,%(shipping_city)s)
                       on conflict (order_id) do update set status=excluded.status, delivered_at=excluded.delivered_at""", r)
    for r in rows("order_items.csv"):
        cur.execute("""insert into order_items values (%(order_id)s,%(line_no)s,%(product_id)s,%(quantity)s,%(unit_price_inr)s)
                       on conflict do nothing""", r)
    for r in rows("shipments.csv"):
        r["eta"] = r["eta"] or None
        cur.execute("""insert into shipments values (%(tracking_id)s,%(order_id)s,%(carrier)s,%(status)s,%(last_update)s,%(eta)s)
                       on conflict (tracking_id) do update set status=excluded.status, last_update=excluded.last_update""", r)


def split(text):
    text = re.sub(r"[ \t]+", " ", text).strip()
    out, i = [], 0
    while i < len(text):
        out.append(text[i:i + CHUNK_CHARS])
        i += CHUNK_CHARS - OVERLAP
    return [c for c in out if len(c.strip()) > 40]


def pdf_chunks(path: Path, doc: str):
    """One PDF -> chunks with page and section. A damaged file yields whatever pages can be read."""
    try:
        reader = PdfReader(str(path), strict=False)
        pages = reader.pages
        n = len(pages)
    except Exception as e:                      # e.g. the truncated Kestrel Band 5 manual
        print(f"  ! {doc}: unreadable ({type(e).__name__}); skipped, flagged for re-upload")
        return []
    section = ""
    for i in range(n):
        try:
            text = pages[i].extract_text() or ""
        except Exception as e:
            print(f"  ! {doc} page {i + 1}: {type(e).__name__}, skipped")
            continue
        # The footer of each page names the current section: "<title> · <section>  Page N"
        m = re.search(r"·\s*(.+?)\s*Page \d+\s*$", text.strip())
        if m:
            section = m.group(1)
        for c in split(text):
            yield dict(document=doc, page=i + 1, section=section, content=c)


def md_chunks(path: Path, doc: str):
    for block in re.split(r"\n(?=## )", path.read_text()):
        head = block.splitlines()[0].lstrip("# ").strip()
        for c in split(block):
            yield dict(document=doc, page=None, section=head, content=c)


def load_docs(cur, data: Path):
    cur.execute("select manual_file, product_id from products where manual_file is not null")
    by_file = dict(cur.fetchall())
    chunks = []
    for p in sorted((data / "manuals").glob("*.pdf")):
        doc = f"manuals/{p.name}"
        for c in pdf_chunks(p, doc):
            c["product_id"] = by_file.get(doc)
            chunks.append(c)
    for p in sorted((data / "policies").glob("*.md")):
        for c in md_chunks(p, f"policies/{p.name}"):
            c["product_id"] = None
            chunks.append(c)
    for c in chunks:
        c["content_hash"] = hashlib.sha256(f"{c['document']}|{c['page']}|{c['content']}".encode()).hexdigest()
    cur.execute("select content_hash from doc_chunks")
    have = {r[0] for r in cur.fetchall()}
    new = [c for c in chunks if c["content_hash"] not in have]
    print(f"  chunks: {len(chunks)} total, {len(new)} new")
    for i in range(0, len(new), 100):                    # embed only new chunks: re-runs cost nothing
        batch = new[i:i + 100]
        vecs = embed([f"{c['document']} | {c['section']}\n{c['content']}" for c in batch])
        for c, v in zip(batch, vecs):
            cur.execute("""insert into doc_chunks (document, product_id, section, page, content, content_hash, embedding)
                           values (%s,%s,%s,%s,%s,%s,%s) on conflict (content_hash) do nothing""",
                        (c["document"], c["product_id"], c["section"], c["page"], c["content"], c["content_hash"], v))


if __name__ == "__main__":
    data = Path(sys.argv[1] if len(sys.argv) > 1 else "../voltkart-shopassist/data")
    with connect() as conn, conn.cursor() as cur:
        cur.execute(open(Path(__file__).with_name("schema.sql")).read())
        print("loading CSVs"); load_csvs(cur, data)
        print("loading documents"); load_docs(cur, data)
        for t in ["customers", "products", "orders", "order_items", "shipments", "doc_chunks"]:
            cur.execute(f"select count(*) from {t}"); print(f"  {t}: {cur.fetchone()[0]}")
