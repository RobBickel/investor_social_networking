"""Imports the hand-researched STL VC map as raw records, one per node/edge/event/filing summary.

The curated map is treated like any other source: it lands in raw_records untouched and goes through
the same extraction worker. Its node ids and CIKs are registered as resolution aliases first, so SEC
records about the same filer or person resolve onto the curated entity instead of creating a duplicate.
"""
import json, re
from . import config, store
from .normalize import person_key, org_key


def main():
    s = store.session()
    g = json.load(open(config.CURATED_JSON))
    nodes = {n["id"]: n for n in g["nodes"]}

    # 1. resolution aliases from the curated map
    alias = s.prepare("INSERT INTO entity_aliases (alias_key, entity_id) VALUES (?, ?)")
    for n in g["nodes"]:
        s.execute(alias, (f"curated:{n['id']}", n["id"]))
        key = person_key(n["label"]) if n["type"] in ("person", "partner", "executive") else org_key(n["label"])
        s.execute(alias, (key, n["id"]))
    for nid, rows in g.get("formD", {}).items():
        for d in rows:
            m = re.search(r"edgar/data/(\d+)/", d.get("url", ""))
            if m:
                s.execute(alias, (f"cik:{int(m.group(1))}", nid))
    for h in g.get("history", []):
        m = re.search(r"edgar/data/(\d+)/", h.get("source_url", ""))
        if m and len(h.get("nodes", [])) == 1:
            s.execute(alias, (f"cik:{int(m.group(1))}", h["nodes"][0]))

    # 2. raw records (one per item, so re-imports are idempotent and diffable)
    n_new = 0
    for n in g["nodes"]:
        n_new += store.put_raw(s, "curated_map", f"1node:{n['id']}", "node", n.get("source_url") or "", json.dumps(n))
    for i, e in enumerate(g["edges"]):
        rid = f"3edge:{e['source']}>{e['target']}>{e['rel']}"[:400]
        n_new += store.put_raw(s, "curated_map", rid, "edge", e.get("source_url") or "", json.dumps(e))
    for ev in g.get("events", []) + g.get("history", []):
        rid = f"4event:{ev['date']}:{ev['title']}"[:400]
        n_new += store.put_raw(s, "curated_map", rid, "event", ev.get("source_url") or "", json.dumps(ev))
    for nid, a in g.get("adv", {}).items():
        n_new += store.put_raw(s, "curated_map", f"2adv:{a['crd']}:{nid}", "adv",
                               f"https://adviserinfo.sec.gov/firm/summary/{a['crd']}", json.dumps({**a, "node": nid}))
    print(f"[importer] {len(nodes)} nodes, {len(g['edges'])} edges; {n_new} new raw records queued", flush=True)


if __name__ == "__main__":
    main()
