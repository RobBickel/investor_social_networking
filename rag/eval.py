"""Evaluation harness: golden questions with known answers, plus questions the map can't answer.

Scores, per question:
  correct      every expected string appears in the verified answer (or it abstained when it should)
  grounded     share of model sentences that passed the verifier (citations, numbers, names)
  cited        every kept sentence cites at least one fact with a source URL
Run: .venv/bin/python eval.py            (writes eval_results.json)
"""
import json, os, time
from rag import answer

HERE = os.path.dirname(os.path.abspath(__file__))

GOLDEN = [
    # single fact
    {"q": "How much was Summersalt's Series A and who led it?", "expect": ["6.1M", "Founders Fund"]},
    {"q": "When did Benson Hill file for Chapter 11?", "expect": ["2025"]},
    {"q": "How big was Lewis & Clark Ventures' debut fund?", "expect": ["104M"]},
    {"q": "Who became executive director of Arch Grants in 2017?", "expect": ["Emily Lohse-Busch"]},
    {"q": "What is the gross asset value of SixThirty Venture Fund I?", "expect": ["81.7M"]},
    # aggregation / several facts
    {"q": "Which funds does SixThirty manage and what are they worth?", "expect": ["Venture Fund I", "Venture Fund II"]},
    {"q": "What happened to Benson Hill after its SPAC deal?", "expect": ["Chapter 11"]},
    # multi-hop over the graph
    {"q": "Who are the people connected to SixThirty's management company?", "expect": ["Kyle Welborn"]},
    {"q": "Which companies did Qlik and Lyniate acquire from Lewis & Clark Ventures' portfolio?", "expect": ["Big Squid", "Datica"]},
    {"q": "Compare Cultivation Capital and Lewis & Clark Partners by assets under management.", "expect": ["416.4M", "396.6M"]},
    # should abstain: the map doesn't hold the answer
    {"q": "What is Cultivation Capital's IRR on Tech Fund III?", "abstain": True},
    {"q": "Who is the CEO of Boeing?", "abstain": True},
    {"q": "How much did Benson Hill's founders personally make from the SPAC?", "abstain": True},
]


def main():
    rows, t0 = [], time.time()
    for g in GOLDEN:
        t = time.time()
        r = answer(g["q"])
        model_sents = [c for c in r["checked"] if not c.get("lead")]
        grounded = (sum(c["ok"] for c in model_sents) / len(model_sents)) if model_sents else 1.0
        kept = [c for c in model_sents if c["ok"] and c["cites"]]
        cited = all(any(r["facts"][i - 1]["url"] for i in c["cites"] if 1 <= i <= len(r["facts"])) for c in kept)
        if g.get("abstain"):
            correct = r["abstained"]
        else:
            correct = (not r["abstained"]) and all(e.lower() in r["answer"].lower() for e in g["expect"])
        rows.append({"q": g["q"], "correct": correct, "grounded": round(grounded, 2), "cited": cited,
                     "abstained": r["abstained"], "seconds": round(time.time() - t, 1),
                     "answer": r["answer"], "dropped": [c for c in r["checked"] if not c["ok"]]})
        print(f"{'PASS' if correct else 'FAIL'}  grounded {grounded:.0%}  {rows[-1]['seconds']:>5}s  {g['q']}")
    n = len(rows)
    summary = {"questions": n,
               "correct": sum(r["correct"] for r in rows),
               "grounded_avg": round(sum(r["grounded"] for r in rows) / n, 3),
               "all_cited_to_a_source": sum(r["cited"] for r in rows),
               "abstain_correct": sum(r["correct"] for r, g in zip(rows, GOLDEN) if g.get("abstain")),
               "abstain_total": sum(1 for g in GOLDEN if g.get("abstain")),
               "seconds_total": round(time.time() - t0, 1)}
    print(json.dumps(summary, indent=1))
    json.dump({"summary": summary, "rows": rows}, open(os.path.join(HERE, "eval_results.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
