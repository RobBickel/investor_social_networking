"""Neo4j: the query graph. Entities, typed relationships, and Facts linked to the entities they are ABOUT."""
import time
from neo4j import GraphDatabase
from . import config

SETUP = [
    "CREATE CONSTRAINT entity_id IF NOT EXISTS FOR (e:Entity) REQUIRE e.id IS UNIQUE",
    "CREATE CONSTRAINT fact_id IF NOT EXISTS FOR (f:Fact) REQUIRE f.id IS UNIQUE",
    "CREATE FULLTEXT INDEX entityNames IF NOT EXISTS FOR (e:Entity) ON EACH [e.name, e.aliasText]",
    "CREATE FULLTEXT INDEX factText IF NOT EXISTS FOR (f:Fact) ON EACH [f.text]",
    f"""CREATE VECTOR INDEX factEmbedding IF NOT EXISTS FOR (f:Fact) ON (f.embedding)
        OPTIONS {{indexConfig: {{`vector.dimensions`: {config.EMBED_DIM}, `vector.similarity_function`: 'cosine'}}}}""",
]

# secondary labels make Cypher readable (MATCH (p:Person)-[:RELATED_PERSON]->(c:Company)); whitelist only
LABELS = {"person": "Person", "company": "Company", "fund": "Fund", "adviser": "Adviser", "portfolio": "Company",
          "partner": "Person", "executive": "Person", "law_firm": "Organization", "bank": "Organization",
          "hub": "Organization", "event": "Event", "family_office": "Organization", "private_credit": "Fund",
          "angel_network": "Organization", "filing": "Filing"}


def driver(retries=60):
    last = None
    for _ in range(retries):
        try:
            d = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD))
            d.verify_connectivity()
            with d.session() as s:
                for q in SETUP:
                    s.run(q)
            return d
        except Exception as e:
            last = e
            print("waiting for Neo4j:", str(e)[:120], flush=True)
            time.sleep(5)
    raise RuntimeError(f"Neo4j unavailable: {last}")


def upsert(d, entities, rels, facts, source=None):
    """entities: [{id,type,name,aliases,attrs}], rels: [{src,dst,rel,url}], facts: [{id,text,url,kind,date,entity_ids,embedding}]"""
    with d.session() as s:
        for e in entities:
            label = LABELS.get(e["type"], "Organization")
            s.run(f"""MERGE (n:Entity {{id:$id}}) ON CREATE SET n.type=$type, n.name=$name
                      SET n:{label}, n.aliases = [a IN coalesce(n.aliases, []) WHERE NOT a IN $aliases] + $aliases
                      WITH n SET n.aliasText = reduce(t = '', a IN n.aliases | t + ' | ' + a),
                      n.sources = [x IN coalesce(n.sources, []) WHERE x <> $src] + CASE WHEN $src IS NULL THEN [] ELSE [$src] END""",
                  id=e["id"], type=e["type"], name=e["name"], aliases=e.get("aliases", []), src=source)
            if e.get("attrs"):
                s.run("MATCH (n:Entity {id:$id}) SET n += $attrs", id=e["id"], attrs=e["attrs"])
        s.run("""UNWIND $rels AS r
                 MATCH (a:Entity {id:r.src}), (b:Entity {id:r.dst})
                 MERGE (a)-[x:REL {rel:r.rel}]->(b) SET x.url = r.url""", rels=rels)
        s.run("""UNWIND $facts AS f
                 MERGE (n:Fact {id:f.id})
                 SET n.text=f.text, n.url=f.url, n.kind=f.kind, n.date=f.date, n.embedding=f.embedding
                 WITH n, f UNWIND f.entity_ids AS eid
                 MATCH (e:Entity {id:eid}) MERGE (n)-[:ABOUT]->(e)""", facts=facts)
