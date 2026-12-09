import os

CASSANDRA_HOSTS = os.getenv("CASSANDRA_HOSTS", "cassandra").split(",")
KEYSPACE = os.getenv("CASSANDRA_KEYSPACE", "stlvc")
NEO4J_URI = os.getenv("NEO4J_URI", "bolt://neo4j:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "stlvc-demo-pass")
SEC_USER_AGENT = os.getenv("SEC_USER_AGENT", "")
SEC_RATE_PER_SEC = float(os.getenv("SEC_RATE_PER_SEC", "5"))  # SEC allows 10/s; stay well under
SCRAPE_INTERVAL_HOURS = float(os.getenv("SCRAPE_INTERVAL_HOURS", "24"))
CURATED_JSON = os.getenv("CURATED_JSON", "/data/stl_vc_graph.json")
SLM_URL = os.getenv("SLM_URL", "http://slm:8080")
SLM_MODEL = os.getenv("SLM_MODEL", "qwen3-4b-instruct-2507")
EMBED_MODEL = "BAAI/bge-small-en-v1.5"
EMBED_DIM = 384
