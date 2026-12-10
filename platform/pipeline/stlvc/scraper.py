"""SEC EDGAR scraper for Form D (and amendments).

Starts from the CIKs already referenced in the curated map, reads each filer's submissions index from
data.sec.gov, and stores every Form D / D/A primary_doc.xml it hasn't seen as a raw record in Cassandra.
New records are queued for the extraction worker. It never crawls beyond the seed CIKs.

SEC fair access: a descriptive User-Agent with a contact address is required (SEC_USER_AGENT), and
requests are throttled to SEC_RATE_PER_SEC (SEC's limit is 10/s).
"""
import json, re, sys, time
import requests
from . import config, store

FORMS = {"D", "D/A"}


class Sec:
    def __init__(self):
        if not config.SEC_USER_AGENT or "@" not in config.SEC_USER_AGENT:
            sys.exit("Set SEC_USER_AGENT to 'Name contact@domain' (SEC fair-access policy).")
        self.h = {"User-Agent": config.SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"}
        self.gap, self.last = 1.0 / config.SEC_RATE_PER_SEC, 0.0

    def get(self, url):
        for attempt in range(5):
            wait = self.gap - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            try:
                r = requests.get(url, headers=self.h, timeout=30)
            except requests.RequestException as e:
                print(f"[scraper] network error on {url}: {e}", flush=True)
                time.sleep(2 ** attempt * 5)
                continue
            if r.status_code == 200:
                return r
            if r.status_code == 404:
                return None
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(2 ** attempt * 5)  # back off hard if SEC pushes back or times out
                continue
            print(f"[scraper] HTTP {r.status_code} on {url}; skipping", flush=True)
            return None
        print(f"[scraper] gave up on {url} after retries; will retry next pass", flush=True)
        return None


def seed_ciks():
    """Every CIK that appears in an EDGAR URL inside the curated map."""
    raw = open(config.CURATED_JSON).read()
    return sorted({int(c) for c in re.findall(r"edgar/data/(\d+)/", raw)})


def scrape_once(s, sec):
    ciks = seed_ciks()
    new = seen = 0
    for i, cik in enumerate(ciks, 1):
        r = sec.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
        if not r:
            continue
        sub = r.json()
        rec = sub["filings"]["recent"]
        extra = [sec.get(f"https://data.sec.gov/submissions/{f['name']}") for f in sub["filings"].get("files", [])]
        batches = [rec] + [x.json() for x in extra if x is not None]
        for b in batches:
            for form, acc, filed in zip(b["form"], b["accessionNumber"], b["filingDate"]):
                if form not in FORMS:
                    continue
                exists = s.execute("SELECT record_id FROM raw_records WHERE source='sec_form_d' AND record_id=%s",
                                   (acc,)).one()
                if exists:
                    seen += 1
                    continue
                url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/primary_doc.xml"
                doc = sec.get(url)
                if doc is None or "<edgarSubmission" not in doc.text:
                    continue
                store.put_raw(s, "sec_form_d", acc, form, url, doc.text, filed=filed, cik=str(cik))
                new += 1
        if i % 10 == 0 or i == len(ciks):
            print(f"[scraper] {i}/{len(ciks)} filers checked, {new} new Form D filings, {seen} already stored", flush=True)
    return new


def main():
    s, sec = store.session(), Sec()
    once = "--once" in sys.argv
    while True:
        t = time.time()
        n = scrape_once(s, sec)
        print(f"[scraper] pass done: {n} new filings in {time.time()-t:.0f}s", flush=True)
        if once:
            break
        time.sleep(config.SCRAPE_INTERVAL_HOURS * 3600)


if __name__ == "__main__":
    main()
