"""Cassandra: the system of record. Raw documents, the work queue, resolved entities, relationships and facts."""
import time
from cassandra.cluster import Cluster
from cassandra.query import dict_factory
from . import config

SCHEMA = [
    f"""CREATE KEYSPACE IF NOT EXISTS {config.KEYSPACE}
        WITH replication = {{'class': 'SimpleStrategy', 'replication_factor': 1}}""",
    # raw, immutable source documents (one row per document, never edited)
    """CREATE TABLE IF NOT EXISTS raw_records (
         source text, record_id text, kind text, url text, filed text, cik text,
         body text, fetched_at timestamp,
         PRIMARY KEY ((source), record_id))""",
    # extraction work queue: one partition, rows deleted when done (fine at demo scale;
    # at Sayari scale this is Temporal / Pub/Sub, not a Cassandra partition)
    """CREATE TABLE IF NOT EXISTS work_queue (
         bucket text, record_key text, enqueued_at timestamp,
         PRIMARY KEY ((bucket), record_key))""",
    # entity resolution: any alias key (cik:..., name:..., curated:...) -> canonical entity id
    """CREATE TABLE IF NOT EXISTS entity_aliases (alias_key text PRIMARY KEY, entity_id text)""",
    """CREATE TABLE IF NOT EXISTS entities (
         entity_id text PRIMARY KEY, type text, name text, attrs map<text,text>,
         sources set<text>, updated_at timestamp)""",
    """CREATE TABLE IF NOT EXISTS relationships (
         src text, dst text, rel text, source_url text, record_key text,
         PRIMARY KEY ((src), dst, rel, record_key))""",
    """CREATE TABLE IF NOT EXISTS facts (
         fact_id text PRIMARY KEY, kind text, text text, url text, date text,
         entity_ids list<text>, record_key text)""",
    """CREATE TABLE IF NOT EXISTS processed (record_key text PRIMARY KEY, processed_at timestamp, n_facts int)""",
]


def session(retries=60):
    last = None
    for _ in range(retries):
        try:
            cluster = Cluster(config.CASSANDRA_HOSTS)
            s = cluster.connect()
            for stmt in SCHEMA[:1]:
                s.execute(stmt)
            s.set_keyspace(config.KEYSPACE)
            for stmt in SCHEMA[1:]:
                s.execute(stmt)
            s.row_factory = dict_factory
            return s
        except Exception as e:  # Cassandra takes a minute to accept connections
            last = e
            print("waiting for Cassandra:", str(e)[:120], flush=True)
            time.sleep(5)
    raise RuntimeError(f"Cassandra unavailable: {last}")


def record_key(source, record_id):
    return f"{source}|{record_id}"


def put_raw(s, source, record_id, kind, url, body, filed="", cik="", enqueue=True):
    """Insert a raw document once (LWT keeps re-scrapes idempotent). Returns True if new."""
    r = s.execute("""INSERT INTO raw_records (source, record_id, kind, url, filed, cik, body, fetched_at)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,toTimestamp(now())) IF NOT EXISTS""",
                  (source, record_id, kind, url, filed, cik, body)).one()
    new = r["[applied]"]
    if new and enqueue:
        s.execute("INSERT INTO work_queue (bucket, record_key, enqueued_at) VALUES ('pending', %s, toTimestamp(now()))",
                  (record_key(source, record_id),))
    return new
