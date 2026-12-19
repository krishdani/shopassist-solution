"""Product suggestions from a budget and needs.

The hard limits are plain code and SQL: price <= budget, in stock, right category.
A feature counts only if the product's manual says so; products without a manual can't be
recommended for a feature, because nobody can confirm it. Works with or without an LLM:
the LLM path calls the same function through the suggest_products tool.
"""
import re

CATEGORIES = [  # checked in this order, so "laptop ... two monitors" is a laptop request
    ("Laptop", r"\blaptops?|notebooks?|macbook\b"), ("Desktop", r"\bdesktops?|pc\b"),
    ("Smartphone", r"\b(smart ?)?phones?|mobiles?\b"), ("Tablet", r"\btablets?\b"),
    ("Television", r"\btvs?|televisions?\b"), ("Headphones", r"\bheadphones?|headsets?\b"),
    ("Earbuds", r"\bearbuds?|tws\b"), ("Smartwatch", r"\bsmart ?watch(es)?|watch\b"),
    ("Speaker", r"\bspeakers?\b"), ("Soundbar", r"\bsoundbars?\b"), ("Router", r"\brouters?|wi-?fi|mesh\b"),
    ("Keyboard", r"\bkeyboards?\b"), ("Mouse", r"\bmouse|mice\b"), ("Webcam", r"\bwebcams?\b"),
    ("Action camera", r"\baction cam(era)?s?|gopro\b"), ("Power bank", r"\bpower ?banks?\b"),
    ("Monitor", r"\bmonitors?|displays?\b"),
]

# feature name -> (how the customer says it, how to check it in the manual text)
FEATURES = {
    "two external monitors": (r"\b(two|2|dual|multiple)\s+(external\s+)?(monitors?|displays?|screens?)",
                              lambda t: (m := re.search(r"External displays:\s*(?:Up to\s*)?(\d+)", t)) and int(m.group(1)) >= 2),
    "wireless charging": (r"wireless charg", lambda t: re.search(r"\d+ W wireless", t) is not None),
    "noise cancelling": (r"noise[- ]?cancel|\banc\b", lambda t: "active noise cancelling" in t.lower()),
    "high refresh rate": (r"high refresh|gaming|\b1[2-9]\d ?hz|\b2\d\d ?hz",
                          lambda t: any(int(x) >= 120 for x in re.findall(r"(\d{2,3}) Hz", t))),
    "waterproof": (r"waterproof|water ?resistant|swim", lambda t: re.search(r"IP6[78]|5 ATM|waterproof", t, re.I) is not None),
    "long battery": (r"long battery|battery life|all day", lambda t: re.search(r"(1[2-9]|[2-9]\d) (hours|days)", t) is not None),
}
NEEDS_CATEGORY = {"two external monitors": "Laptop"}


def parse_budget(text):
    t = text.lower().replace(",", "")
    m = re.search(r"(?:₹|rs\.?|inr)\s*(\d+(?:\.\d+)?)\s*(k|lakh|lac)?|(\d+(?:\.\d+)?)\s*(k|lakh|lac)\b|(?:under|below|within|budget(?: is| of)?|around|upto|up to|less than|max)\s*(\d{3,7})", t)
    if not m:
        return None
    num = float(m.group(1) or m.group(3) or m.group(5))
    unit = m.group(2) or m.group(4) or ""
    num *= 1000 if unit == "k" else 100000 if unit in ("lakh", "lac") else 1
    return int(num)


def is_flexible(text):
    return re.search(r"\b(around|about|approx|roughly)\b", text, re.I) is not None


def parse(text):
    cat = next((c for c, pat in CATEGORIES if re.search(pat, text, re.I)), None)
    feats = [f for f, (pat, _) in FEATURES.items() if re.search(pat, text, re.I)]
    if not cat:
        cat = next((NEEDS_CATEGORY[f] for f in feats if f in NEEDS_CATEGORY), None)
    return parse_budget(text), cat, feats


def manual_text(cur, product_id):
    cur.execute("select page, content from doc_chunks where product_id=%s order by page, id", (product_id,))
    return cur.fetchall()


def check(cur, product_id, feature):
    """(True/False/None, page). None = no manual, can't confirm."""
    pages = manual_text(cur, product_id)
    if not pages:
        return None, None
    for page, content in pages:
        if FEATURES[feature][1](content):
            return True, page
    return False, None


def suggest(cur, budget, category, features, limit=3, flexible=False):
    """Structured result; the reply text is built from this, never the other way round.
    flexible=True ("around ₹30,000") allows up to 10% over."""
    stated, budget = budget, int(budget * 1.10) if flexible else budget
    cur.execute("""select product_id, name, price_inr, stock, manual_file from products
                   where category=%s and stock > 0 order by price_inr desc""", (category,))
    rows = cur.fetchall()
    fits, closest_over, missing_in_budget, unconfirmed = [], [], [], []
    for pid, name, price, stock, manual in rows:
        status = {f: check(cur, pid, f) for f in features}
        ok_all = all(v[0] is True for v in status.values())
        unknown = [f for f, v in status.items() if v[0] is None]
        lacks = [f for f, v in status.items() if v[0] is False]
        item = dict(product_id=pid, name=name, price_inr=price, manual=manual.split("/")[-1] if manual else None,
                    evidence={f: v[1] for f, v in status.items() if v[0]}, lacks=lacks, unconfirmed=unknown)
        if price <= budget:
            if ok_all:
                fits.append(item)
            elif unknown and not lacks:
                unconfirmed.append(item)
            else:
                missing_in_budget.append(item)
        elif ok_all:
            closest_over.append(item)
    fits.sort(key=lambda x: -x["price_inr"])                      # best you can get inside the budget first
    closest_over.sort(key=lambda x: x["price_inr"])
    return dict(budget=stated, limit=budget, flexible=flexible, category=category, features=features, fits=fits[:limit],
                closest_over_budget=closest_over[:1], in_budget_but_missing=missing_in_budget[:2],
                in_budget_but_unconfirmed=unconfirmed[:2])


def cite(item, feature):
    p = item["evidence"].get(feature)
    return f" ({item['manual']}, p. {p})" if p and item["manual"] else ""


def reply(r):
    b, feats = r["budget"], r["features"]
    need = f" with {', '.join(feats)}" if feats else ""
    around = "around " if r.get("flexible") else ""
    lines = []
    if r["fits"]:
        lines.append(f"Here's what fits your {r['category'].lower()} budget of {around}₹{b:,}{need}:")
        for i, it in enumerate(r["fits"], 1):
            why = "; ".join(f"{f}{cite(it, f)}" for f in feats) or "in stock and within budget"
            lines.append(f"{i}. {it['name']}, ₹{it['price_inr']:,}: {why}")
    else:
        lines.append(f"I couldn't find a {r['category'].lower()} for {around}₹{b:,}{need} that I can confirm from our manuals.")
        for it in r["closest_over_budget"]:
            lines.append(f"• Closest match: {it['name']}, ₹{it['price_inr']:,} (₹{it['price_inr'] - b:,} over your budget), has "
                         + "; ".join(f"{f}{cite(it, f)}" for f in feats))
        for it in r["in_budget_but_missing"]:
            lines.append(f"• In budget: {it['name']}, ₹{it['price_inr']:,}, but it doesn't have {', '.join(it['lacks'])}.")
    for it in r["in_budget_but_unconfirmed"]:
        lines.append(f"• {it['name']} (₹{it['price_inr']:,}) is in budget, but it has no manual, so I can't confirm {', '.join(it['unconfirmed'])}.")
    return "\n".join(lines)


def follow_up(budget, category):
    if not category and not budget:
        return "Happy to help you choose! What are you looking for (laptop, phone, headphones…) and what's your budget?"
    if not category:
        return f"Got it, budget ₹{budget:,}. What kind of product are you looking for?"
    return f"What's your budget for the {category.lower()}?"
