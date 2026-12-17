# STL VC platform

A small, working version of a Sayari-style commercial-intelligence stack, built on the St. Louis venture map
and live SEC filings. Everything runs in Docker on one laptop.

```
docker compose up -d --build        # Model Runner pulls the model on first start; Cassandra needs ~1 min
open http://localhost:8088          # React app: search, graph, entity facts, chat
./smoke_test.sh                     # end-to-end check through GraphQL
```

| Service | Port | What it does | Sayari analogue |
|---|---|---|---|
| `scraper` | | SEC EDGAR: for each CIK in the curated map, reads `data.sec.gov/submissions` and stores every Form D / D/A `primary_doc.xml` as a raw record. Throttled to 5 req/s with the `SEC_USER_AGENT` contact. Re-runs every 24 h; never crawls beyond the seed CIKs. | Collectors |
| `importer` | | One-shot: the hand-researched map (nodes, edges, events, Form ADV) becomes raw records too, and its node ids and CIKs are registered as resolution aliases. | Curated / analyst data |
| `cassandra` | 9042 | System of record: `raw_records` (immutable originals), `work_queue`, `entity_aliases`, `entities`, `relationships`, `facts`, `processed`. | Cassandra / ScyllaDB |
| `extractor` | | Queue worker. Parses Form D XML (issuer, offering, related persons with roles), resolves names against `entity_aliases` (CIK, normalized org name, first+last person name), writes one-sentence facts with source URLs, embeds them (bge-small), and upserts Cassandra + Neo4j. | Extraction + entity resolution (Spark) |
| `neo4j` | 7474 / 7687 | Query graph: `(:Entity)-[:REL {rel}]->(:Entity)`, `(:Fact)-[:ABOUT]->(:Entity)`; full-text indexes on names and fact text; vector index on fact embeddings. Browser at http://localhost:7474 (neo4j / stlvc-demo-pass). | JanusGraph / Memgraph |
| `models: slm` | | Docker Model Runner serves `ai/qwen3:4b-instruct-2507-q4_K_M` (llama.cpp on the Mac's Metal GPU, outside the Linux VM, about 67 tok/s). Compose injects `SLM_URL` and `SLM_MODEL` into `rag`. | Lab-trained SLM on vLLM |
| `rag` | 8010 | Entity linking → Cypher neighbourhood + vector + full-text retrieval (reciprocal rank fusion, top graph facts pinned) → model must cite `[F#]` → verifier drops sentences whose citations, numbers or names don't check out. | Superconductor-style evaluation boundary |
| `api` | 4000 | Apollo GraphQL (TypeScript): `search`, `entity { facts neighbors sources attrs }`, `graph`, `filings`, `stats`, `mutation ask`. | Sayari API |
| `web` | 8088 | React + Apollo Client + force-graph; nginx proxies `/graphql`. | Sayari Graph |

## Data flow

```
SEC EDGAR ──scraper──┐
curated map ─importer┴─> Cassandra raw_records + work_queue ─extractor─> Cassandra entities/relationships/facts
                                                                     └─> Neo4j graph + fact embeddings
React ──GraphQL──> api ──Cypher──> Neo4j          api ──CQL──> Cassandra (raw filings, sources, counts)
                    └──ask──> rag ──Cypher + vector──> Neo4j ──facts──> slm ──draft──> verifier ──> cited answer
```

## Notes and limits

- The model is declared in Compose's top-level `models:` element and served by Docker Model Runner, so it uses the
  Mac's GPU and none of the Docker VM's memory. On a Linux host with an NVIDIA GPU the same file runs on CUDA.
  Requires Docker Desktop with Model Runner enabled (`docker model status`).
- The work queue is a Cassandra partition, which is fine at this scale; at production scale it belongs in
  Temporal or Pub/Sub.
- Person resolution is first + last name, so two different people with the same name would merge. Form D gives
  each person's city, which is the next signal to add.
- The verifier is lexical (see ../rag/README.md); it doesn't catch a correct-looking phrase attached to the wrong event.
- Form ADV figures come from the curated map; the scraper doesn't parse ADV PDFs.

## Interface (ported from the published map at robbickel.com/stl_vc_network)

- **Settled layout:** d3-force runs 400 ticks before the first draw (hubs repel, leaves stay near their hub, weak
  pull to centre), so the graph opens already settled and nodes can be dragged.
- **Trace on hover:** everything except the hovered node and its neighbours fades, and the connecting links are
  labelled with the relationship.
- **Legend as filters:** entity type, portfolio status and source chips with counts, plus Show all. Filters hide
  nodes without re-running the layout.
- **Confidence marks:** a dashed ring means the title is dated or sources disagree; faded means a former role;
  hollow means found only in SEC filings (not yet reviewed); a double ring means both curated and SEC.
- **Evidence on the graph:** clicking a citation like [F4] in a chat answer draws the entities that fact is about,
  plus up to 12 of each one's connections, and zooms to them. "Show all evidence" does it for the whole answer.
