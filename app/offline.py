"""No-LLM mode: used when OPENAI_API_KEY is not set (for example the public demo).

Answers document questions by picking the right manual or policy, keyword search inside it,
and quoting the best matching sentences with the file and page. Zero tokens, zero cost.
It is less fluent than the LLM path, but it never invents a spec: if nothing matches, it says so.
"""
import re

STOP = set("""a an the is are was were be been do does did can could will would should shall may might must i me my we our you
your it its this that these those to of in on for with at by from as and or but if then so not no yes what which who whom how
when where why there here have has had get got any some about into over under up down out off than too very just also please
tell know want need using use support supports""".split())
POLICY_HINTS = {
    "returns.md": r"\breturn|send back|exchange\b",
    "refunds.md": r"\brefund|money back|credited\b",
    "warranty.md": r"\bwarrant|guarantee|repair|cracked|damage|voltcare\b",
    "shipping.md": r"\bship|deliver|courier|cod|cash on delivery|tracking\b",
}


def stem(w):
    for suf in ("ming", "ing", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)]
    return w


SYN = {"monitor": "display external", "screen": "display", "ram": "memory", "waterproof": "water", "swim": "water",
       "charger": "charg", "charge": "charg", "price": "price"}


def words(text):
    return [stem(w) for w in re.findall(r"[a-z0-9]+(?:-[0-9]+)?", text.lower()) if w not in STOP and len(w) > 1]


def hit(term, ws):
    return any(w == term or (len(term) >= 4 and (w.startswith(term) or term.startswith(w)) and len(w) >= 4) for w in ws)


def pick_product(cur, question):
    """Longest product name with a manual that appears in the question. Returns (product, candidates)."""
    cur.execute("select product_id, name, manual_file from products where manual_file is not null")
    q = question.lower()
    full = [(n, pid, f) for pid, n, f in cur.fetchall()]
    def bare(name):
        n = re.sub(r"\s*\(.*\)", "", name.lower())
        return [n, n.split(" ", 1)[1]] if " " in n else [n]
    exact = sorted([x for x in full if any(re.search(r"\b" + re.escape(b) + r"\b", q) for b in bare(x[0]))],
                   key=lambda x: -len(x[0]))
    if exact:
        return exact[0], []
    # Partial match on a model word ("AeroBook", "Phone 9") -> ambiguous, list the candidates
    cands = [x for x in full if any(len(w) > 3 and w in q for w in words(x[0]) if w not in {"voltra", "nimbus", "kestrel", "pixelle", "auron"})]
    return None, cands


def answer(cur, question):
    """Returns (reply, found)."""
    prod, cands = pick_product(cur, question)
    if not prod and len({c[0] for c in cands}) > 1:
        names = ", ".join(sorted({c[0] for c in cands}))
        return f"Which model do you mean: {names}?", True
    if not prod and len(cands) == 1:
        prod = cands[0]
    if prod:
        doc_filter, doc_arg = "document = %s", prod[2]
    else:
        policy = next((f for f, pat in POLICY_HINTS.items() if re.search(pat, question, re.I)), None)
        if not policy:
            return None, False
        doc_filter, doc_arg = "document = %s", f"policies/{policy}"

    terms = [w for w in words(question) if not prod or w not in words(prod[0])]
    terms += [s for w in list(terms) if w in SYN for s in SYN[w].split()]
    if not terms:
        terms = words(question)
    tsq = " | ".join(re.sub(r"[^a-z0-9]", "", t) + ":*" for t in terms if re.sub(r"[^a-z0-9]", "", t))
    codes = re.findall(r"\b[a-z]-\d{3}\b", question.lower())
    if codes:                                          # error code: join neighbouring chunks, the entry can span a page break
        code = codes[0].upper()
        cur.execute(f"""select page, content from doc_chunks where {doc_filter} and page between
                        (select min(page) from doc_chunks where {doc_filter} and content like %s) and
                        (select min(page) from doc_chunks where {doc_filter} and content like %s) + 1 order by id""",
                    (doc_arg, doc_arg, f"%{code}%", doc_arg, f"%{code}%"))
        parts, text = [], ""
        for page, content in cur.fetchall():
            parts.append((len(text), page)); text += content.replace("\n", " ") + " "
        text = re.sub(r"(?:Voltra|Nimbus|Kestrel|Pixelle|Auron) [^·]{0,60}?User Manual · [^·]{0,80}?Page \d+", " ", text)   # drop page footers
        m = re.search(re.escape(code) + r"\s*Meaning:\s*(.+?)\s*Fix:\s*(.+?)\s*Severity", text)
        if m:
            page = max(p for off, p in parts if off <= m.start(1))
            return f"{code}: {m.group(1)} Fix: {m.group(2)} ({doc_arg.split('/')[-1]}, p. {page})", True
        return None, False
    cur.execute(f"""select document, page, section, content from doc_chunks
                    where {doc_filter} and tsv @@ to_tsquery('simple', %s)
                    order by ts_rank_cd(tsv, to_tsquery('simple', %s)) desc, page limit 3""", (doc_arg, tsq or "x", tsq or "x"))
    rows = cur.fetchall()
    if not rows:
        return None, False
    best, best_score = None, 0
    for d, p, s, c in rows:
        for sent in re.split(r"(?<=[.!?])\s+|\n", c):
            if sent.lstrip().startswith("#") or set(sent.strip()) <= set("|-: "):
                continue
            sw = set(words(sent))
            score = sum(1 for t in terms if hit(t, sw)) + (1.5 if re.match(r"^[A-Z][\w ]{2,30}:", sent.strip()) else 0)
            if score > best_score and 15 < len(sent) < 400:
                best, best_score = (sent.strip(), d, p, s, c), score
    if not best or best_score == 0:
        return None, False
    sent, d, p, s, c = best
    sent = re.sub(r"\s*\|\s*", " ", sent).strip(" -•")
    if not p and s:                                    # policies: name the section, it carries meaning ("What is not covered")
        sent = f"{re.sub(r'^[0-9.]+ ', '', s)}: {sent}"
    where = f"{d.split('/')[-1]}, p. {p}" if p else f"{d.split('/')[-1]}, {s}"
    return f"{sent} ({where})", True
