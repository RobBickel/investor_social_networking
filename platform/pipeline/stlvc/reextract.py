"""Rebuild everything derived from raw records: wipe entities/relationships/facts/aliases in Cassandra and the
whole Neo4j graph, re-register curated aliases, then queue every raw record for the running extractor.
Raw records are never touched, so this is safe to run after changing extraction or resolution logic."""
from . import store, graph, importer


def main():
    s, d = store.session(), graph.driver()
    for t in ("entities", "relationships", "facts", "processed", "entity_aliases", "work_queue"):
        s.execute(f"TRUNCATE {t}")
    with d.session() as g:
        g.run("MATCH (n) CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 5000 ROWS")
    graph.driver()  # recreate indexes
    importer.main()  # aliases (raw records already exist, so nothing is re-inserted)
    n = 0
    for source in ("curated_map", "sec_form_d"):
        for r in s.execute("SELECT record_id FROM raw_records WHERE source=%s", (source,)):
            s.execute("INSERT INTO work_queue (bucket, record_key, enqueued_at) VALUES ('pending', %s, toTimestamp(now()))",
                      (store.record_key(source, r["record_id"]),))
            n += 1
    print(f"[reextract] queued {n} raw records for extraction", flush=True)


if __name__ == "__main__":
    main()
