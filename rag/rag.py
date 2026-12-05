"""Small-model RAG over the STL VC map, built the way Sayari would need it built.

  question
    -> entity linking   (match graph labels in the question)
    -> retrieval        (graph neighbourhood + BM25 + embeddings, fused by rank)
    -> context          (numbered facts F1..Fn, each with its source URL)
    -> small model      (Qwen3-4B, 4-bit, MLX, runs on this Mac; must cite [F#])
    -> verifier         (drops sentences whose citations, numbers or names don't check out)
    -> answer with sources, or an abstention

Run: .venv/bin/python rag.py "Which funds did SixThirty raise, and how big are they?"
     add --debug to print the retrieved facts and the model's raw draft.
"""
import json, os, re, sqlite3, sys, difflib, numpy as np
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "index.sqlite")
EMB = os.path.join(HERE, "embeddings.npy")
MODEL = "mlx-community/Qwen3-4B-Instruct-2507-4bit"
EMBED_MODEL = "BAAI/bge-small-en-v1.5"
K = 16  # facts handed to the model

STOP = set("the a an of and or for in on at to is are was were who what which when how many much did does do with "
           "by from about st louis saint stl vc fund funds capital ventures partners company companies".split())

_db = _emb = _embedder = _model = None


def db():
    global _db
    if _db is None:
        _db = sqlite3.connect(DB)
        _db.row_factory = sqlite3.Row
    return _db


# ---------- entity linking ----------
def link_entities(q):
    """Return node ids whose label (or a distinctive part of it) appears in the question."""
    ql = q.lower()
    qtok = set(re.findall(r"[a-z0-9&']+", ql))
    hits = {}
    for r in db().execute("SELECT id, alias AS label FROM aliases"):
        lab = r["label"].lower()
        if len(lab) >= 4 and lab in ql:
            hits[r["id"]] = max(hits.get(r["id"], 0), 1.0 + len(lab) / 100)  # longer exact matches win
            continue
        words = [w for w in re.findall(r"[a-z0-9&']+", lab) if w not in STOP and len(w) >= 4]
        if words and all(w in qtok for w in words):
            hits[r["id"]] = max(hits.get(r["id"], 0), 0.8)
        elif words and len(words) == 1 and difflib.get_close_matches(words[0], qtok, n=1, cutoff=0.88):
            hits[r["id"]] = max(hits.get(r["id"], 0), 0.6)  # fuzzy single-word match, e.g. "Cultivaton"
    # a question can name several entities; drop only fuzzy matches when exact ones exist
    if hits and max(hits.values()) >= 1.0:
        hits = {k: v for k, v in hits.items() if v >= 0.8}
    return sorted(hits, key=hits.get, reverse=True)[:6]


# ---------- retrieval ----------
def graph_facts(node_ids, hops=1):
    """Facts that mention the linked nodes or their direct neighbours (k-hop, capped)."""
    if not node_ids:
        return []
    frontier, seen = set(node_ids), set(node_ids)
    for _ in range(hops):
        nxt = set()
        for nid in frontier:
            for r in db().execute("SELECT source,target FROM edges WHERE source=? OR target=?", (nid, nid)):
                nxt.update([r["source"], r["target"]])
        nxt -= seen
        seen |= nxt
        frontier = nxt
    direct, neighbour = [], []
    prio = {"filing_summary": -1, "filing": 0, "entity": 1, "event": 2, "relationship": 3}
    for r in db().execute("SELECT fid,nodes,kind,text FROM facts"):
        ids = set(json.loads(r["nodes"]))
        if ids & set(node_ids):
            # summaries and dated facts first; long portfolio lists last
            listing = r["kind"] == "relationship" and "portfolio company of" in r["text"]
            direct.append((prio[r["kind"]] + (2 if listing else 0), r["fid"]))
        elif ids & seen and len(ids) > 1:
            neighbour.append(r["fid"])
    direct = [fid for _, fid in sorted(direct)]
    if len(node_ids) > 1:  # round-robin across entities so each named one gets facts
        per = defaultdict(list)
        nodes_of = {r["fid"]: set(json.loads(r["nodes"])) for r in db().execute("SELECT fid,nodes FROM facts")}
        for fid in direct:
            owner = next((n for n in node_ids if n in nodes_of[fid]), node_ids[0])
            per[owner].append(fid)
        direct, i = [], 0
        while any(per.values()):
            for n in node_ids:
                if per[n]: direct.append(per[n].pop(0))
    return direct + neighbour[:40]


def bm25(q, n=40):
    terms = [t for t in re.findall(r"[a-z0-9]+", q.lower()) if t not in STOP and len(t) > 2]
    if not terms:
        return []
    expr = " OR ".join(f'"{t}"' for t in terms)
    return [r[0] for r in db().execute(
        "SELECT rowid FROM facts_fts WHERE facts_fts MATCH ? ORDER BY bm25(facts_fts) LIMIT ?", (expr, n))]


def dense(q, n=40):
    global _emb, _embedder
    if _emb is None:
        from fastembed import TextEmbedding
        _emb = np.load(EMB)
        _embedder = TextEmbedding(EMBED_MODEL)
    v = np.array(list(_embedder.query_embed([q]))[0], dtype=np.float32)
    v /= np.linalg.norm(v)
    sims = _emb @ v
    return [int(i) + 1 for i in np.argsort(-sims)[:n]]  # fid = row + 1


def retrieve(q, k=K):
    ents = link_entities(q)
    lists = {"graph": graph_facts(ents), "bm25": bm25(q), "dense": dense(q)}
    weight = {"graph": 1.0, "bm25": 1.0, "dense": 1.0}
    score = defaultdict(float)
    for name, fids in lists.items():
        for rank, fid in enumerate(fids):
            score[fid] += weight[name] / (60 + rank)  # reciprocal rank fusion
    # facts that touch a linked entity AND match the words get a boost
    both = set(lists["graph"]) & (set(lists["bm25"]) | set(lists["dense"][:20]))
    for fid in both:
        score[fid] += 0.02
    # pin each named entity's two best graph facts so a big entity can't crowd out a small one
    pinned = []
    if ents:
        nodes_of = {r["fid"]: set(json.loads(r["nodes"])) for r in db().execute("SELECT fid,nodes FROM facts")}
        for e in ents:
            pinned += [f for f in lists["graph"] if e in nodes_of[f] and f not in pinned][:2]
    rest = [f for f in sorted(score, key=score.get, reverse=True) if f not in pinned]
    top = (pinned + rest)[:k]
    rows = {r["fid"]: r for r in db().execute(
        f"SELECT * FROM facts WHERE fid IN ({','.join('?'*len(top))})", top)} if top else {}
    facts = [dict(rows[f]) for f in top if f in rows]
    facts.sort(key=lambda f: (f["date"] or "9999"))  # chronological reads better for the model
    return ents, facts


# ---------- generation ----------
SYSTEM = """You answer questions about the St. Louis venture capital network using ONLY the numbered facts provided.
Rules:
- Every sentence must end with one or more citations like [F3] or [F2][F7], pointing to the facts that support it.
- Use only names, numbers and dates that appear in the cited facts. Copy dollar amounts exactly as written.
- If the facts do not answer the question, reply exactly: NOT IN THE MAP.
- If the facts answer only part of it, answer that part and say what is missing (that sentence needs no citation if it only says what is missing).
- Be concise: at most 6 sentences. No preamble."""


def generate(q, facts, max_tokens=450):
    global _model
    from mlx_lm import load, generate as mlx_generate
    if _model is None:
        _model = load(MODEL)
    model, tok = _model
    ctx = "\n".join(f"[F{i}] {f['text']}" for i, f in enumerate(facts, 1))
    msgs = [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"FACTS:\n{ctx}\n\nQUESTION: {q}"}]
    prompt = tok.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False)
    return mlx_generate(model, tok, prompt=prompt, max_tokens=max_tokens, verbose=False).strip()


# ---------- verification ----------
NUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\s*(?:[KMB](?![a-z])|million|billion)?", re.I)


def numbers(text):
    out = set()
    for m in NUM.finditer(text):
        s = m.group(0).strip().lower().replace(",", "").replace("$", "")
        mult = 1
        for suf, mv in (("billion", 1e9), ("million", 1e6), ("b", 1e9), ("m", 1e6), ("k", 1e3)):
            if s.endswith(suf):
                s, mult = s[: -len(suf)].strip(), mv
                break
        try:
            out.add(round(float(s) * mult, 2))
        except ValueError:
            pass
    return out


def known_labels():
    return [r[0] for r in db().execute("SELECT label FROM nodes") if len(r[0]) >= 5]


def verify(draft, facts):
    """Check each sentence: citations exist, numbers appear in the cited facts, named entities appear in them."""
    if draft.strip().upper().startswith("NOT IN THE MAP"):
        return [], "abstained"
    labels = known_labels()
    sentences = []
    for line in draft.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line).strip()
        sentences += [s.strip() for s in re.split(r"(?<=[.!?\]])(?<!\b[A-Z]\.)(?<!\b(?:Inc|Ltd)\.)(?<!\b(?:Jr|Sr|St|Co|Dr|Mr|Ms)\.)\s+(?=[A-Z])", line) if s.strip()]
    checked = []
    for s in sentences:
        cites = [int(c) for c in re.findall(r"\[F(\d+)\]", s)]
        body = re.sub(r"\s*\[F\d+\]", "", s).strip()
        problems = []
        if not cites and body.endswith(":"):
            checked.append({"text": body, "cites": [], "ok": True, "problems": [], "lead": True})
            continue
        if not cites:
            gap = re.search(r"(?i)\b(not (in|included|available|listed|stated|reported)|no (information|data)|missing|does not (say|include|state))", body)
            checked.append({"text": body, "cites": [], "ok": bool(gap), "problems": [] if gap else ["no citation"]})
            continue
        bad = [c for c in cites if c < 1 or c > len(facts)]
        if bad:
            problems.append(f"cites missing fact(s) {bad}")
        src = " ".join(facts[c - 1]["text"] for c in cites if 1 <= c <= len(facts))
        src_nums = numbers(src)
        for n in numbers(body):
            if n not in src_nums and not any(abs(n - m) <= 0.01 * max(m, 1) for m in src_nums):
                problems.append(f"number {n:g} not in cited facts")
        named = [lab for lab in labels if lab in body]
        for lab in named:
            if lab not in src:
                problems.append(f"'{lab}' not in cited facts")
        # co-location: each number must sit in one cited fact together with an entity the sentence names,
        # which stops facts about two different companies being merged into one claim
        if named:
            cited = [facts[c - 1]["text"] for c in cites if 1 <= c <= len(facts)]
            for n in numbers(body):
                if True:
                    ok = any(any(lab in t for lab in named) and
                             any(abs(n - m) <= 0.01 * max(m, 1) for m in numbers(t)) for t in cited)
                    if not ok and f"number {n:g} not in cited facts" not in problems:
                        problems.append(f"number {n:g} not stated with {named[0]} in any one fact")
        checked.append({"text": body, "cites": cites, "ok": not problems, "problems": problems})
    return checked, "checked"


def answer(q, debug=False):
    ents, facts = retrieve(q)
    draft = generate(q, facts)
    checked, mode = verify(draft, facts)
    kept = [c for c in checked if c["ok"]]
    result = {"question": q, "entities": ents, "draft": draft, "checked": checked,
              "abstained": mode == "abstained" or not any(c["cites"] for c in kept),
              "facts": facts}
    used = sorted({c for s in kept for c in s["cites"]})
    result["sources"] = [{"id": f"F{i}", "text": facts[i - 1]["text"], "url": facts[i - 1]["url"]} for i in used]
    lines = []
    for s in kept:
        t = s["text"] + "".join(f" [F{c}]" for c in s["cites"])
        lines.append(t if s.get("lead") or not lines or not lines[-1].endswith(":") and not lines[-1].startswith("- ") else "- " + t)
    result["answer"] = "\n".join(lines) if not result["abstained"] else "The map doesn't hold enough to answer that."
    return result


def show(r, debug=False):
    if debug:
        print("Linked entities:", r["entities"])
        for i, f in enumerate(r["facts"], 1):
            print(f"  F{i} [{f['kind']}] {f['text'][:150]}")
        print("\nDraft:\n" + r["draft"] + "\n")
    print(r["answer"])
    dropped = [c for c in r["checked"] if not c["ok"]]
    if dropped:
        print("\nRemoved by the verifier:")
        for c in dropped:
            print(f"  - {c['text'][:120]}  ({'; '.join(c['problems'])})")
    if r["sources"]:
        print("\nSources:")
        for s in r["sources"]:
            print(f"  {s['id']}  {s['url'] or '(original graph, no URL)'}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--debug"]
    if not args:
        sys.exit(__doc__)
    show(answer(" ".join(args)), debug="--debug" in sys.argv)
