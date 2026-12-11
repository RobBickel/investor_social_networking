"""Entity extraction worker.

Pulls queued raw records from Cassandra, extracts entities / relationships / facts, resolves each entity
against the alias table (so the same filer or person from different sources becomes one entity), embeds
the facts, and writes the result to Cassandra (system of record) and Neo4j (query graph).
"""
import hashlib, json, re, sys, time
from lxml import etree
from . import config, store, graph, embed
from .normalize import org_key, person_key, person_name

ORG_HINT = re.compile(r"\b(LLC|L\.L\.C|LP|L\.P|Inc|Corp|Partners|Management|Capital|Fund|Ventures|Trust|Holdings)\b", re.I)
TYPE_WORDS = {"portfolio": "portfolio company", "partner": "fund partner", "hub": "startup hub"}


def money(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v) if v else "not stated"
    if v >= 1e9: return f"${v/1e9:.2f}B"
    if v >= 1e6: return f"${v/1e6:.1f}M".replace(".0M", "M")
    if v >= 1e3: return f"${v/1e3:.0f}K"
    return f"${v:,.0f}"


class Resolver:
    def __init__(self, s):
        self.s, self.cache = s, {}
        self.get = s.prepare("SELECT entity_id FROM entity_aliases WHERE alias_key=?")
        self.put = s.prepare("INSERT INTO entity_aliases (alias_key, entity_id) VALUES (?,?)")

    def lookup(self, key):
        if key not in self.cache:
            r = self.s.execute(self.get, (key,)).one()
            self.cache[key] = r["entity_id"] if r else None
        return self.cache[key]

    def resolve(self, keys, new_id):
        """First alias that already resolves wins; otherwise new_id. All keys then point at the winner."""
        eid = next((self.lookup(k) for k in keys if self.lookup(k)), None) or new_id
        for k in keys:
            if self.cache.get(k) != eid:
                self.s.execute(self.put, (k, eid))
                self.cache[k] = eid
        return eid


def fid(record_key, i):
    return hashlib.sha1(f"{record_key}#{i}".encode()).hexdigest()[:20]


def t(el, path):
    x = el.find(path)
    return (x.text or "").strip() if x is not None and x.text else ""


# ---------- extractors: raw record -> (entities, rels, facts) ----------
def from_form_d(rec, res):
    root = etree.fromstring(rec["body"].encode())
    acc, filed, url = rec["record_id"], rec["filed"], rec["url"]
    iss = root.find("primaryIssuer")
    cik = int(t(iss, "cik") or rec["cik"] or 0)
    name = t(iss, "entityName")
    off = root.find("offeringData")
    industry = t(off, "industryGroup/industryGroupType")
    pooled = "Pooled" in industry or "Limited Partnership" in t(iss, "entityType")
    issuer = res.resolve([f"cik:{cik}", org_key(name)], f"cik:{cik}")
    city, state = t(iss, "issuerAddress/city").title(), t(iss, "issuerAddress/stateOrCountry")
    ents = [{"id": issuer, "type": "fund" if pooled else "company", "name": name, "aliases": [name],
             "attrs": {"cik": str(cik), "city": city, "state": state, "entity_type": t(iss, "entityType"),
                       "year_of_inc": t(iss, "yearOfInc/value"), "industry": industry}},
            {"id": f"sec:{acc}", "type": "filing", "name": f"Form {rec['kind']} {acc}",
             "attrs": {"filed": filed, "url": url, "form": rec["kind"]}}]
    rels = [{"src": issuer, "dst": f"sec:{acc}", "rel": "filed", "url": url}]
    total = t(off, "offeringSalesAmounts/totalOfferingAmount")
    sold = t(off, "offeringSalesAmounts/totalAmountSold")
    inv = t(off, "investors/totalNumberAlreadyInvested")
    first = t(off, "dateOfFirstSale/value") or ("not yet" if off is not None and off.find("dateOfFirstSale/yetToOccur") is not None else "not stated")
    facts = [{"kind": "filing", "date": filed, "url": url, "entity_ids": [issuer, f"sec:{acc}"],
              "text": f"{name} ({city}, {state}) filed Form {rec['kind']} on {filed}: {industry or 'offering'}, "
                      f"total offering {money(total) if total.replace('.','').isdigit() else total.lower() or 'not stated'}, "
                      f"{money(sold)} sold to {inv or 'an unstated number of'} investors, first sale {first}."}]
    for p in root.findall("relatedPersonsList/relatedPersonInfo"):
        first, mid, last = (t(p, f"relatedPersonName/{k}") for k in ("firstName", "middleName", "lastName"))
        placeholder = lambda x: (not re.search(r"[A-Za-z]", x) or x.strip().upper() in ("N/A", "NA", "NONE", "NOT APPLICABLE")
                                 or bool(re.fullmatch(r"(?i)\s*(llc|lp|gp|manager|general\s+part[a-z]*|managing\s+member|member)\s*", x)))
        first, mid = ("" if placeholder(first) else first), ("" if placeholder(mid) else mid)
        legal = re.search(r"(,?\s*(LLC|L\.L\.C\.?|LP|L\.P\.?|Inc\.?|Corp\.?|Ltd\.?))\s*$", last, re.I)
        is_org = (not first and bool(ORG_HINT.search(last))) or bool(legal)
        if is_org:
            role = re.fullmatch(r"(?i)(general\s+part[a-z]*|manager|managing\s+member|member|gp|llc|lp|the)?", first.strip())
            pname = (last if role else " ".join(x for x in (first, mid, last) if x)).strip()
        else:
            pname = person_name(first, mid, last)
        if not pname:
            continue
        roles = [r.text.strip() for r in p.findall("relatedPersonRelationshipList/relationship") if r.text]
        clar = t(p, "relationshipClarification")
        if is_org:  # a firm listed as a related person (usually the fund's GP or manager)
            pid = res.resolve([org_key(pname)], org_key(pname).replace(" ", "_"))
        else:
            pid = res.resolve([person_key(pname)], person_key(pname).replace(" ", "_"))
        pc, ps = t(p, "relatedPersonAddress/city").title(), t(p, "relatedPersonAddress/stateOrCountry")
        ents.append({"id": pid, "type": "organization" if is_org else "person", "name": pname, "aliases": [pname],
                     "attrs": {"city": pc, "state": ps}})
        rel = " / ".join(r.lower() for r in roles) or "related person"
        rels.append({"src": pid, "dst": issuer, "rel": f"{rel} (Form D)", "url": url})
        facts.append({"kind": "relationship", "date": filed, "url": url, "entity_ids": [pid, issuer],
                      "text": f"{pname} is listed as {', '.join(roles).lower() or 'a related person'} of {name} "
                              f"in its Form {rec['kind']} filed {filed}{f' ({clar})' if clar else ''}."})
    return ents, rels, facts


def from_curated(rec, res, s):
    body = json.loads(rec["body"])
    kind, url = rec["kind"], rec["url"]
    if kind == "node":
        n = body
        text = f"{n['label']} is a {TYPE_WORDS.get(n['type'], n['type'].replace('_', ' '))} in the St. Louis venture network."
        for k, lab in (("status", "Status"), ("status_evidence", "Evidence"), ("note", "Note")):
            if n.get(k): text += f" {lab}: {n[k]}."
        if n.get("flag") == "verify": text += " (Unconfirmed.)"
        attrs = {k: str(n[k]) for k in ("status", "website", "linkedin", "flag") if n.get(k)}
        return ([{"id": n["id"], "type": n["type"], "name": n["label"], "aliases": [n["label"]], "attrs": attrs}], [],
                [{"kind": "entity", "date": "", "url": url or n.get("status_checked_url") or n.get("website") or "",
                  "entity_ids": [n["id"]], "text": text}])
    if kind == "edge":
        e = body
        rel = e["rel"].replace("_", " ")
        if rel.startswith("portfolio · "):
            text = f"{res.label(e['target'])} is listed as a portfolio company of {res.label(e['source'])} ({rel.split('· ', 1)[1]})."
        else:
            text = f"{res.label(e['source'])} — {rel} — {res.label(e['target'])}."
        return [], [{"src": e["source"], "dst": e["target"], "rel": rel, "url": url}], \
               [{"kind": "relationship", "date": "", "url": url, "entity_ids": [e["source"], e["target"]], "text": text}]
    if kind == "event":
        ev = body
        text = f"{ev['date']}: {ev['title']}."
        if ev.get("summary"): text += f" {ev['summary']}"
        if ev.get("amount_usd"): text += f" Amount: {money(ev['amount_usd'])}."
        if ev.get("note"): text += f" {ev['note']}"
        return [], [], [{"kind": "event", "date": ev["date"], "url": url, "entity_ids": ev.get("nodes", []), "text": text}]
    if kind == "adv":
        a = body
        crd = a["crd"]
        aid = res.resolve([f"crd:{crd}"], f"crd:{crd}")
        ents = [{"id": aid, "type": "adviser", "name": a["adviser"].split(" (legal name")[0], "aliases": [a["adviser"]],
                 "attrs": {"crd": str(crd), "adv_filed": a["filed"]}}]
        rels = [{"src": aid, "dst": a["node"], "rel": "registered adviser of", "url": url}]
        facts = [{"kind": "filing", "date": a["filed"], "url": url, "entity_ids": [aid, a["node"]],
                  "text": f"{f['name']}, managed by {a['adviser']}, reported a gross asset value of {money(f.get('gav'))} "
                          f"and {f.get('owners')} beneficial owners in Form ADV filed {a['filed']}."} for f in a.get("funds", [])]
        # firm-level total across every curated record for this CRD (the map stores some firms under two nodes)
        funds, nodes = {}, set()
        for r in s.execute("SELECT body FROM raw_records WHERE source='curated_map' AND record_id >= %s AND record_id < %s",
                           (f"2adv:{crd}:", f"2adv:{crd};")):
            b = json.loads(r["body"]); nodes.add(b["node"])
            funds.update({f["name"]: f for f in b.get("funds", [])})
        tot = sum(f.get("gav") or 0 for f in funds.values())
        facts.append({"id": f"advsum:{crd}", "kind": "filing_summary", "date": a["filed"], "url": url,
                      "entity_ids": [aid] + sorted(nodes),
                      "text": f"{a['adviser']} (SEC CRD {crd}) filed Form ADV on {a['filed']} reporting {len(funds)} private funds "
                              f"with a combined gross asset value of {money(tot)} (the firm's total across all its funds)."})
        return ents, rels, facts
    return [], [], []


# ---------- worker ----------
def write(s, d, rk, ents, rels, facts):
    for i, f in enumerate(facts):
        f.setdefault("id", fid(rk, i))
    vecs = embed.docs([f["text"] for f in facts]) if facts else []
    for f, v in zip(facts, vecs):
        f["embedding"] = v
    src = rk.split("|", 1)[0]
    for e in ents:
        s.execute("""UPDATE entities SET type=%s, name=%s, attrs = attrs + %s, sources = sources + %s,
                     updated_at=toTimestamp(now()) WHERE entity_id=%s""",
                  (e["type"], e["name"], e.get("attrs") or {}, {src}, e["id"]))
    for r in rels:
        s.execute("INSERT INTO relationships (src,dst,rel,source_url,record_key) VALUES (%s,%s,%s,%s,%s)",
                  (r["src"], r["dst"], r["rel"], r.get("url") or "", rk))
    for f in facts:
        s.execute("INSERT INTO facts (fact_id,kind,text,url,date,entity_ids,record_key) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (f["id"], f["kind"], f["text"], f["url"], f["date"], f["entity_ids"], rk))
    graph.upsert(d, ents, rels, facts, source=src)


class Labels:
    """Curated edges reference node ids; look the display names up once."""
    def __init__(self, s):
        self.s, self.m = s, {}

    def label(self, nid):
        if nid not in self.m:
            r = self.s.execute("SELECT body FROM raw_records WHERE source='curated_map' AND record_id=%s", (f"1node:{nid}",)).one()
            self.m[nid] = json.loads(r["body"])["label"] if r else nid
        return self.m[nid]


def run(batch=200, once=False):
    s, d = store.session(), graph.driver()
    res, labels = Resolver(s), Labels(s)
    res.label = labels.label
    while True:
        keys = [r["record_key"] for r in s.execute(
            "SELECT record_key FROM work_queue WHERE bucket='pending' LIMIT %s", (batch,))]
        if not keys:
            if once:
                break
            time.sleep(10)
            continue
        t0, nf = time.time(), 0
        for rk in keys:
            source, rid = rk.split("|", 1)
            rec = s.execute("SELECT * FROM raw_records WHERE source=%s AND record_id=%s", (source, rid)).one()
            try:
                if rec is None:
                    ents, rels, facts = [], [], []
                elif source == "sec_form_d":
                    ents, rels, facts = from_form_d(rec, res)
                else:
                    ents, rels, facts = from_curated(rec, res, s)
                write(s, d, rk, ents, rels, facts)
                s.execute("INSERT INTO processed (record_key, processed_at, n_facts) VALUES (%s, toTimestamp(now()), %s)",
                          (rk, len(facts)))
                nf += len(facts)
            except Exception as e:  # keep the worker alive; leave a trace and move on
                print(f"[extractor] failed {rk}: {e}", flush=True)
                s.execute("INSERT INTO work_queue (bucket, record_key, enqueued_at) VALUES ('failed', %s, toTimestamp(now()))", (rk,))
            s.execute("DELETE FROM work_queue WHERE bucket='pending' AND record_key=%s", (rk,))
        print(f"[extractor] {len(keys)} records -> {nf} facts in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    run(once="--once" in sys.argv)
