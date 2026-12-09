"""Name normalization used for entity resolution keys."""
import re, unicodedata

SUFFIX = re.compile(r"\b(llc|l\.l\.c\.|lp|l\.p\.|inc|incorporated|corp|corporation|co|ltd|plc|pbc|the)\b\.?", re.I)


def _base(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9& ]", " ", s)).strip()


def org_key(name):
    return "org:" + re.sub(r"\s+", " ", SUFFIX.sub(" ", _base(name))).strip()


def person_key(name):
    """First + last name only: 'Peter A. Jenkins' and 'Peter Jenkins' resolve together."""
    parts = [p for p in _base(name).split() if len(p) > 1 and p not in ("jr", "sr", "ii", "iii", "dr", "mr", "ms")]
    return "person:" + (f"{parts[0]} {parts[-1]}" if len(parts) >= 2 else " ".join(parts))


def person_name(first, middle, last):
    return " ".join(p.strip().title() if p.isupper() or p.islower() else p.strip()
                    for p in (first, middle, last) if p and p.strip())
