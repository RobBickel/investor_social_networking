"""Build the retrieval index for the STL VC map.

Every node, relationship, timeline event, Form D filing and Form ADV fund becomes one
"fact": a short sentence plus the URL it came from. Facts go into SQLite with an FTS5
(BM25) index, and their embeddings go into a .npy file for semantic search.

Run: .venv/bin/python build_index.py
"""
import json, os, re, sqlite3, numpy as np
from fastembed import TextEmbedding

HERE = os.path.dirname(os.path.abspath(__file__))
GRAPH = os.path.join(HERE, "..", "stl_vc_graph.json")
DB = os.path.join(HERE, "index.sqlite")
EMB = os.path.join(HERE, "embeddings.npy")
EMBED_MODEL = "BAAI/bge-small-en-v1.5"


def money(v):
    if v is None:
        return None
    v = float(v)
    if v >= 1e9: return f"${v/1e9:.2f}B".replace(".00B", "B")
    if v >= 1e6: return f"${v/1e6:.1f}M".replace(".0M", "M")
    if v >= 1e3: return f"${v/1e3:.0f}K"
    return f"${v:,.0f}"


TYPE = {"portfolio": "portfolio company", "partner": "fund partner", "executive": "executive", "hub": "startup hub"}


def nice(s):
    return (s or "").replace("_", " ").strip()


def main():
    g = json.load(open(GRAPH))
    nodes = {n["id"]: n for n in g["nodes"]}
    label = lambda i: nodes[i]["label"] if i in nodes else i
    facts = []  # (kind, text, source_url, node_ids, date)

    def add(kind, text, url, ids, date=None):
        facts.append((kind, re.sub(r"\s+", " ", text).strip(), url or "", json.dumps(ids), date or ""))

    for n in g["nodes"]:
        t = f"{n['label']} is a {TYPE.get(n['type'], nice(n['type']))} in the St. Louis venture network."
        if n.get("status"):
            t += f" Status: {n['status']}."
            if n.get("status_evidence"): t += f" Evidence: {n['status_evidence']}."
            if n.get("status_detail"): t += f" {n['status_detail']}."
        if n.get("note"): t += f" Note: {n['note']}."
        if n.get("flag") == "verify": t += " (Unconfirmed: flagged to verify.)"
        if n.get("flag") == "former": t += " (Former role.)"
        if n.get("website"): t += f" Website: {n['website']}."
        url = n.get("source_url") or n.get("status_checked_url") or n.get("website")
        add("entity", t, url, [n["id"]])

    for e in g["edges"]:
        s, t = e["source"], e["target"]
        rel = nice(e["rel"])
        if rel.startswith("portfolio · "):
            text = f"{label(t)} is listed as a portfolio company of {label(s)} ({rel.split('· ',1)[1]})."
        else:
            text = f"{label(s)} — {rel} — {label(t)}."
        url = e.get("source_url") or nodes.get(s, {}).get("source_url") or nodes.get(t, {}).get("source_url")
        add("relationship", text, url, [s, t])

    for ev in g.get("events", []):
        t = f"{ev['date']}: {ev['title']}. {ev.get('summary','')}"
        add("event", t, ev.get("source_url"), ev.get("nodes", []), ev["date"])

    for h in g.get("history", []):
        t = f"{h['date']}: {h['title']}."
        if h.get("amount_usd"): t += f" Amount: {money(h['amount_usd'])}."
        if h.get("note"): t += f" {h['note']}"
        if h.get("source"): t += f" (Source: {h['source']}.)"
        add("event", t, h.get("source_url"), h.get("nodes", []), h["date"])

    by_crd = {}  # one adviser can sit under several map nodes; merge by SEC CRD
    for nid, a in g.get("adv", {}).items():
        m = by_crd.setdefault(a["crd"], {"a": a, "ids": [], "funds": {}})
        m["ids"].append(nid)
        for f in a.get("funds", []):
            m["funds"][f["name"]] = f
    for crd, m in by_crd.items():
        a, funds = m["a"], list(m["funds"].values())
        url = f"https://adviserinfo.sec.gov/firm/summary/{crd}"
        total = sum(f.get("gav") or 0 for f in funds)
        add("filing_summary", f"{a['adviser']} (SEC CRD {crd}) filed Form ADV on {a['filed']} reporting "
            f"{len(funds)} private funds with a combined gross asset value of {money(total)} "
            f"(the firm's total across all its funds).", url, m["ids"], a["filed"])
        for f in funds:
            add("filing", f"{f['name']}, managed by {a['adviser']}, reported a gross asset value of "
                f"{money(f.get('gav'))} and {f.get('owners')} beneficial owners in Form ADV filed {a['filed']}.",
                url, m["ids"], a["filed"])

    for nid, rows in g.get("formD", {}).items():
        for d in rows:
            t = (f"{d['fund']} filed a Form D on {d['filed']} (first sale {d.get('firstSale','n/a')}): "
                 f"offering {money(d.get('offering')) or 'not stated'}, sold {money(d.get('sold'))}, "
                 f"{d.get('investors')} investors.")
            if d.get("note"): t += f" {d['note']}"
            add("filing", t, d.get("url"), [nid], d["filed"])

    if os.path.exists(DB): os.remove(DB)
    db = sqlite3.connect(DB)
    db.executescript("""
      CREATE TABLE facts(fid INTEGER PRIMARY KEY, kind TEXT, text TEXT, url TEXT, nodes TEXT, date TEXT);
      CREATE VIRTUAL TABLE facts_fts USING fts5(text, content='facts', content_rowid='fid', tokenize='porter unicode61');
      CREATE TABLE nodes(id TEXT PRIMARY KEY, label TEXT, type TEXT);
      CREATE TABLE edges(source TEXT, target TEXT, rel TEXT);
      CREATE TABLE aliases(alias TEXT, id TEXT);
    """)
    db.executemany("INSERT INTO facts(kind,text,url,nodes,date) VALUES (?,?,?,?,?)", facts)
    db.execute("INSERT INTO facts_fts(rowid,text) SELECT fid,text FROM facts")
    db.executemany("INSERT INTO nodes VALUES (?,?,?)", [(n["id"], n["label"], n["type"]) for n in g["nodes"]])
    aliases = [(n["label"], n["id"]) for n in g["nodes"]]
    for nid, a in g.get("adv", {}).items():
        name = re.sub(r"\s*\(legal name.*?\)", "", a["adviser"])
        aliases += [(name, nid), (re.sub(r",? (LLC|LP|L\.P\.|Inc\.?)$", "", name), nid)]
        aliases += [(f["name"], nid) for f in a.get("funds", [])]
    for nid, rows in g.get("formD", {}).items():
        aliases += [(d["fund"], nid) for d in rows]
    db.executemany("INSERT INTO aliases VALUES (?,?)", sorted(set(aliases)))
    db.executemany("INSERT INTO edges VALUES (?,?,?)", [(e["source"], e["target"], e["rel"]) for e in g["edges"]])
    db.commit()

    texts = [f[1] for f in facts]
    emb = np.array(list(TextEmbedding(EMBED_MODEL).embed(texts)), dtype=np.float32)
    emb /= np.linalg.norm(emb, axis=1, keepdims=True)
    np.save(EMB, emb)
    kinds = {}
    for f in facts: kinds[f[0]] = kinds.get(f[0], 0) + 1
    print(f"{len(facts)} facts {kinds}; {sum(1 for f in facts if f[2])} with a source URL")


if __name__ == "__main__":
    main()
