import { ApolloServer } from "@apollo/server";
import { startStandaloneServer } from "@apollo/server/standalone";
import neo4j from "neo4j-driver";
import cassandra from "cassandra-driver";
import { typeDefs } from "./schema.js";

const env = (k: string, d: string) => process.env[k] ?? d;
const driver = neo4j.driver(env("NEO4J_URI", "bolt://neo4j:7687"),
  neo4j.auth.basic(env("NEO4J_USER", "neo4j"), env("NEO4J_PASSWORD", "stlvc-demo-pass")),
  { disableLosslessIntegers: true });
const cass = new cassandra.Client({
  contactPoints: env("CASSANDRA_HOSTS", "cassandra").split(","),
  localDataCenter: env("CASSANDRA_DC", "datacenter1"),
  keyspace: env("CASSANDRA_KEYSPACE", "stlvc"),
});
const RAG_URL = env("RAG_URL", "http://rag:8000");

async function cypher<T = any>(query: string, params: Record<string, unknown> = {}): Promise<T[]> {
  const s = driver.session({ defaultAccessMode: neo4j.session.READ });
  try { return (await s.run(query, params)).records.map((r) => r.toObject() as T); }
  finally { await s.close(); }
}

const HIDDEN = new Set(["id", "name", "type", "embedding", "aliases", "aliasText"]);
const entityOut = (props: any) => ({ ...props, _props: props });

const resolvers = {
  Query: {
    search: async (_: unknown, { text, limit }: { text: string; limit: number }) => {
      const terms = text.trim().split(/\s+/).filter(Boolean).map((t) => t.replace(/[^\p{L}\p{N}&]/gu, "")).filter(Boolean);
      if (!terms.length) return [];
      const rows = await cypher(`CALL db.index.fulltext.queryNodes('entityNames', $q) YIELD node, score
        WHERE node.type <> 'filing' RETURN properties(node) AS p ORDER BY score DESC LIMIT $limit`,
        { q: terms.map((t) => `${t}* OR ${t}~`).join(" AND "), limit: neo4j.int(limit) });
      return rows.map((r) => entityOut(r.p));
    },
    entity: async (_: unknown, { id }: { id: string }) => {
      const rows = await cypher(`MATCH (e:Entity {id:$id}) RETURN properties(e) AS p`, { id });
      return rows[0] ? entityOut(rows[0].p) : null;
    },
    graph: async (_: unknown, { id, ids, hops, limit }: { id?: string; ids?: string[]; hops: number; limit: number }) => {
      const h = Math.min(Math.max(hops, 1), 2);
      const rows = ids?.length
        ? await cypher(`MATCH (s:Entity) WHERE s.id IN $ids
             CALL (s) {
               MATCH (s)-[r:REL]-(n:Entity) WHERE n.type <> 'filing'
               WITH r, CASE WHEN n.id IN $ids THEN 0 WHEN r.rel STARTS WITH 'portfolio' THEN 2 ELSE 1 END AS p
               ORDER BY p LIMIT 12 RETURN r }
             WITH DISTINCT r LIMIT $limit
             RETURN startNode(r).id AS source, endNode(r).id AS target, r.rel AS rel`,
            { ids, limit: neo4j.int(limit) })
        : id
        ? await cypher(`MATCH (s:Entity {id:$id}) OPTIONAL MATCH p=(s)-[:REL*1..${h}]-(n:Entity)
             WITH s, p LIMIT $limit UNWIND (CASE WHEN p IS NULL THEN [null] ELSE relationships(p) END) AS r
             WITH s, r WHERE r IS NOT NULL
             RETURN DISTINCT startNode(r).id AS source, endNode(r).id AS target, r.rel AS rel`,
            { id, limit: neo4j.int(limit) })
        : await cypher(`MATCH (e:Entity) WHERE e.type <> 'filing' WITH e, COUNT { (e)-[:REL]-() } AS deg
             ORDER BY deg DESC LIMIT 40 MATCH (e)-[r:REL]-(n:Entity) WHERE n.type <> 'filing'
             RETURN DISTINCT startNode(r).id AS source, endNode(r).id AS target, r.rel AS rel LIMIT $limit`,
            { limit: neo4j.int(limit) });
      const all = [...new Set(rows.flatMap((r) => [r.source, r.target]).concat(id ? [id] : [], ids ?? []))];
      const nodes = await cypher(`MATCH (e:Entity) WHERE e.id IN $all
        RETURN e.id AS id, e.name AS name, e.type AS type, COUNT { (e)-[:REL]-() } AS degree,
               e.status AS status, e.flag AS flag, coalesce(e.sources, []) AS sources`, { all });
      return { nodes, links: rows };
    },
    filings: async (_: unknown, { limit }: { limit: number }) => {
      const rs = await cass.execute(`SELECT record_id, kind, filed, url, cik FROM raw_records WHERE source='sec_form_d'`,
        [], { prepare: true, fetchSize: 5000 });
      return rs.rows.map((r) => ({ accession: r.record_id, form: r.kind, filed: r.filed, url: r.url, cik: r.cik }))
        .sort((a, b) => (b.filed ?? "").localeCompare(a.filed ?? "")).slice(0, limit);
    },
    stats: async () => {
      const [g] = await cypher(`CALL () { MATCH (e:Entity) RETURN count(e) AS entities }
        CALL () { MATCH (f:Fact) RETURN count(f) AS facts }
        CALL () { MATCH ()-[r:REL]->() RETURN count(r) AS relationships }
        RETURN entities, facts, relationships`);
      const count = async (q: string) => Number((await cass.execute(q)).first().get("count"));
      return {
        ...g,
        rawRecords: await count(`SELECT count(*) FROM raw_records`),
        secFilings: await count(`SELECT count(*) FROM raw_records WHERE source='sec_form_d'`),
        queued: await count(`SELECT count(*) FROM work_queue WHERE bucket='pending'`),
        failed: await count(`SELECT count(*) FROM work_queue WHERE bucket='failed'`),
      };
    },
  },
  Filing: {
    issuer: async (f: { cik: string }) => {
      const rows = await cypher(`MATCH (e:Entity) WHERE e.cik = $cik RETURN properties(e) AS p LIMIT 1`, { cik: String(Number(f.cik)) });
      return rows[0] ? entityOut(rows[0].p) : null;
    },
  },
  Entity: {
    attrs: (e: any) => Object.entries(e._props ?? {}).filter(([k, v]) => !HIDDEN.has(k) && v !== "" && v != null)
      .map(([key, value]) => ({ key, value: String(value) })),
    sources: async (e: any) => {
      const rs = await cass.execute(`SELECT sources FROM entities WHERE entity_id=?`, [e.id], { prepare: true });
      return [...(rs.first()?.get("sources") ?? [])];
    },
    facts: async (e: any, { limit }: { limit: number }) =>
      cypher(`MATCH (f:Fact)-[:ABOUT]->(:Entity {id:$id})
        RETURN f.id AS id, f.text AS text, f.url AS url, f.kind AS kind, f.date AS date
        ORDER BY CASE f.kind WHEN 'filing_summary' THEN 0 WHEN 'entity' THEN 1 ELSE 2 END, f.date DESC LIMIT $limit`,
        { id: e.id, limit: neo4j.int(limit) }),
    neighbors: async (e: any, { limit }: { limit: number }) => {
      const rows = await cypher(`MATCH (a:Entity {id:$id})-[r:REL]-(b:Entity)
        RETURN r.rel AS rel, r.url AS url, CASE WHEN startNode(r) = a THEN 'out' ELSE 'in' END AS direction,
               properties(b) AS p LIMIT $limit`, { id: e.id, limit: neo4j.int(limit) });
      return rows.map((r) => ({ rel: r.rel, url: r.url, direction: r.direction, other: entityOut(r.p) }));
    },
  },
  Mutation: {
    ask: async (_: unknown, { question }: { question: string }) => {
      const res = await fetch(`${RAG_URL}/ask`, { method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ question }) });
      if (!res.ok) throw new Error(`RAG service returned ${res.status}`);
      const a: any = await res.json();
      const ents = a.entities.length
        ? await cypher(`MATCH (e:Entity) WHERE e.id IN $ids RETURN properties(e) AS p`, { ids: a.entities }) : [];
      return { ...a, entities: ents.map((r) => entityOut(r.p)) };
    },
  },
};

async function main() {
  for (let i = 0; ; i++) {
    try { await cass.connect(); await driver.verifyConnectivity(); break; }
    catch (e) { if (i > 60) throw e; console.log("waiting for Cassandra/Neo4j…"); await new Promise((r) => setTimeout(r, 5000)); }
  }
  const server = new ApolloServer({ typeDefs, resolvers, introspection: true });
  const { url } = await startStandaloneServer(server, { listen: { port: 4000 } });
  console.log(`GraphQL API at ${url}`);
}
main();
