"""RAG service over Neo4j, answered by the small model.

POST /ask {"question": "..."} ->
  entity linking   Neo4j full-text index on names + aliases, confirmed by exact substring match
  retrieval        Cypher neighbourhood (Fact)-[:ABOUT]->(Entity)-[:REL]-(neighbour), Neo4j vector index,
                   Neo4j full-text index on fact text; fused by reciprocal rank, top graph facts pinned
  generation       small model behind an OpenAI-compatible endpoint (llama.cpp in Docker), must cite [F#]
  verification     citations exist; numbers and names appear in the cited facts; each number is stated
                   together with a named entity in one fact
"""
import re, time
from collections import defaultdict
import requests
from fastapi import FastAPI
from pydantic import BaseModel
from . import config, graph, embed

K = 16
app = FastAPI(title="STL VC RAG")
_d = None
_names = {"at": 0, "rows": []}

STOP = set("the a an of and or for in on at to is are was were who what which when how many much did does do with "
           "by from about st louis saint stl vc fund funds capital ventures partners company companies llc lp inc".split())


def d():
    global _d
    if _d is None:
        _d = graph.driver()
    return _d


def q(cypher, **params):
    with d().session() as s:
        return [r.data() for r in s.run(cypher, **params)]


# ---------- entity linking ----------
def names():
    if time.time() - _names["at"] > 300:  # refresh as the extractor adds entities
        _names["rows"] = q("""MATCH (e:Entity) WHERE e.type <> 'filing'
                              RETURN e.id AS id, e.name AS name, coalesce(e.aliases, []) AS aliases""")
        _names["at"] = time.time()
    return _names["rows"]


def link_entities(question):
    ql = question.lower()
    qtok = set(re.findall(r"[a-z0-9&']+", ql))
    hits = {}
    for r in names():
        for lab in [r["name"]] + r["aliases"]:
            lab_l = (lab or "").lower()
            if len(lab_l) >= 4 and lab_l in ql:
                hits[r["id"]] = max(hits.get(r["id"], 0), 1.0 + len(lab_l) / 100)
            else:
                words = [w for w in re.findall(r"[a-z0-9&']+", lab_l) if w not in STOP and len(w) >= 4]
                if words and all(w in qtok for w in words):
                    hits[r["id"]] = max(hits.get(r["id"], 0), 0.8)
    if not hits:  # fall back to Lucene fuzzy matching for misspellings
        terms = [w for w in re.findall(r"[a-z0-9]+", ql) if w not in STOP and len(w) >= 4]
        if terms:
            for r in q("""CALL db.index.fulltext.queryNodes('entityNames', $t) YIELD node, score
                          WHERE score > 2 RETURN node.id AS id, score LIMIT 3""", t=" ".join(f"{w}~" for w in terms)):
                hits[r["id"]] = 0.6
    if hits and max(hits.values()) >= 1.0:
        hits = {k: v for k, v in hits.items() if v >= 0.8}
    return sorted(hits, key=hits.get, reverse=True)[:6]


# ---------- retrieval ----------
PRIO = """CASE f.kind WHEN 'filing_summary' THEN 0 WHEN 'filing' THEN 1 WHEN 'entity' THEN 2 WHEN 'event' THEN 3
          ELSE CASE WHEN f.text CONTAINS 'portfolio company of' THEN 6 ELSE 4 END END"""


def graph_facts(ids):
    if not ids:
        return {}
    direct = q(f"""UNWIND $ids AS eid MATCH (f:Fact)-[:ABOUT]->(:Entity {{id:eid}})
                   WITH eid, f, {PRIO} AS p ORDER BY p, f.date DESC
                   RETURN eid, collect(f.id)[..60] AS fids""", ids=ids)
    neigh = q("""UNWIND $ids AS eid MATCH (:Entity {id:eid})-[:REL]-(n:Entity)<-[:ABOUT]-(f:Fact)
                 WHERE f.kind <> 'entity' OR n.type <> 'portfolio'
                 RETURN eid, collect(DISTINCT f.id)[..25] AS fids""", ids=ids)
    out = {r["eid"]: r["fids"] for r in direct}
    for r in neigh:
        out[r["eid"]] = out.get(r["eid"], []) + [f for f in r["fids"] if f not in out.get(r["eid"], [])]
    return out


def retrieve(question):
    ents = link_entities(question)
    per = graph_facts(ents)
    # round-robin so every named entity gets its best facts
    g, lists = [], [list(per.get(e, [])) for e in ents]
    while any(lists):
        for l in lists:
            if l: g.append(l.pop(0))
    vec = [r["id"] for r in q("""CALL db.index.vector.queryNodes('factEmbedding', 40, $v) YIELD node
                                 RETURN node.id AS id""", v=embed.query(question))]
    terms = [w for w in re.findall(r"[a-z0-9]+", question.lower()) if w not in STOP and len(w) > 2]
    ft = [r["id"] for r in q("""CALL db.index.fulltext.queryNodes('factText', $t) YIELD node
                                RETURN node.id AS id LIMIT 40""", t=" OR ".join(terms))] if terms else []
    score = defaultdict(float)
    for lst in (g, vec, ft):
        for rank, f in enumerate(lst):
            score[f] += 1 / (60 + rank)
    pinned = []
    for e in ents:
        pinned += [f for f in per.get(e, [])[:2] if f not in pinned]
    top = (pinned + [f for f in sorted(score, key=score.get, reverse=True) if f not in pinned])[:K]
    rows = {r["id"]: r for r in q("""MATCH (f:Fact) WHERE f.id IN $ids
                                     RETURN f.id AS id, f.text AS text, f.url AS url, f.kind AS kind, f.date AS date,
                                            [(f)-[:ABOUT]->(e:Entity) | e.id] AS entityIds""",
                                  ids=top)}
    facts = [rows[f] for f in top if f in rows]
    facts.sort(key=lambda f: f["date"] or "9999")
    return ents, facts


# ---------- generation ----------
SYSTEM = """You answer questions about the St. Louis venture capital network using ONLY the numbered facts provided.
Rules:
- Every sentence must end with one or more citations like [F3] or [F2][F7], pointing to the facts that support it.
- Use only names, numbers and dates that appear in the cited facts. Copy dollar amounts exactly as written.
- Do not do arithmetic (no sums or differences) unless the fact states the result.
- If the facts do not answer the question, reply exactly: NOT IN THE MAP.
- If the facts answer only part of it, answer that part and say what is missing (that sentence needs no citation).
- Be concise: at most 6 sentences. No preamble."""


def generate(question, facts):
    ctx = "\n".join(f"[F{i}] {f['text']}" for i, f in enumerate(facts, 1))
    base = config.SLM_URL.rstrip("/")  # Model Runner injects .../engines/v1; a plain llama.cpp server is the host root
    url = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
    r = requests.post(url, timeout=300, json={
        "model": config.SLM_MODEL, "temperature": 0, "max_tokens": 450,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": f"FACTS:\n{ctx}\n\nQUESTION: {question}"}]})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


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


def near(n, pool):
    return any(abs(n - m) <= 0.01 * max(m, 1) for m in pool)


def verify(draft, facts):
    if draft.strip().upper().startswith("NOT IN THE MAP"):
        return [], True
    labels = [r["name"] for r in names() if r["name"] and len(r["name"]) >= 5]
    sentences = []
    for line in draft.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line).strip()
        sentences += [x.strip() for x in re.split(
            r"(?<=[.!?\]])(?<!\b[A-Z]\.)(?<!\b(?:Inc|Ltd)\.)(?<!\b(?:Jr|Sr|St|Co|Dr|Mr|Ms)\.)\s+(?=[A-Z])", line) if x.strip()]
    checked = []
    for snt in sentences:
        cites = [int(c) for c in re.findall(r"\[F(\d+)\]", snt)]
        body = re.sub(r"\s*\[F\d+\]", "", snt).strip()
        if not cites and body.upper().rstrip(".") == "NOT IN THE MAP":
            continue  # the model's abstain marker after a real answer; not a sentence of the answer
        if not cites:
            lead = body.endswith(":")
            gap = re.search(r"(?i)\b(not (in|included|available|listed|stated|reported)|no (information|data)|missing|does not)", body)
            checked.append({"text": body, "cites": [], "ok": bool(lead or gap), "lead": lead,
                            "problems": [] if (lead or gap) else ["no citation"]})
            continue
        problems = []
        bad = [c for c in cites if not 1 <= c <= len(facts)]
        if bad:
            problems.append(f"cites missing fact(s) {bad}")
        cited = [facts[c - 1]["text"] for c in cites if 1 <= c <= len(facts)]
        src = " ".join(cited)
        pool = numbers(src)
        for n in numbers(body):
            if not near(n, pool):
                problems.append(f"number {n:g} not in cited facts")
        named = [lab for lab in labels if lab in body]
        for lab in named:
            if lab not in src:
                problems.append(f"'{lab}' not in cited facts")
        if named:
            for n in numbers(body):
                if near(n, pool) and not any(any(l in t for l in named) and near(n, numbers(t)) for t in cited):
                    problems.append(f"number {n:g} not stated with {named[0]} in any one fact")
        checked.append({"text": body, "cites": cites, "ok": not problems, "problems": problems})
    return checked, False


class Ask(BaseModel):
    question: str


@app.post("/ask")
def ask(a: Ask):
    t0 = time.time()
    ents, facts = retrieve(a.question)
    draft = generate(a.question, facts) if facts else "NOT IN THE MAP"
    checked, abstained = verify(draft, facts)
    kept = [c for c in checked if c["ok"]]
    if not any(c["cites"] for c in kept):
        abstained = True
    used = sorted({c for s in kept for c in s["cites"]})
    answer = "The map doesn't hold enough to answer that." if abstained else "\n".join(
        s["text"] + "".join(f" [F{c}]" for c in s["cites"]) for s in kept)
    return {"question": a.question, "answer": answer, "abstained": abstained, "draft": draft,
            "entities": ents, "seconds": round(time.time() - t0, 1),
            "sources": [{"id": f"F{i}", "text": facts[i - 1]["text"], "url": facts[i - 1]["url"],
                         "entityIds": facts[i - 1]["entityIds"]} for i in used],
            "removed": [{"text": c["text"], "problems": c["problems"]} for c in checked if not c["ok"]],
            "facts": [{"id": f"F{i}", **f} for i, f in enumerate(facts, 1)]}


@app.get("/health")
def health():
    return {"ok": True, "facts": q("MATCH (f:Fact) RETURN count(f) AS n")[0]["n"]}
