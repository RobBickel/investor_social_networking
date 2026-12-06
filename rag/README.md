# STL VC map: small-model RAG

Ask questions about the St. Louis venture network (`../stl_vc_graph.json`) and get answers in which every
sentence cites a fact with its source URL. Everything runs on this Mac, with no cloud model.

```
.venv/bin/python rag.py "Which funds does SixThirty manage and what are they worth?"
.venv/bin/python rag.py --debug "Who links Cultivation Capital to SixThirty?"   # shows retrieved facts + raw draft
.venv/bin/python eval.py                                                         # golden-set scores -> eval_results.json
.venv/bin/python build_index.py                                                  # rebuild after editing the graph JSON
```

## Pipeline

| Step | What it does | Sayari equivalent |
|---|---|---|
| `build_index.py` | Turns nodes, relationships, events, Form D and Form ADV into 1,369 one-sentence facts, each with a source URL. SQLite FTS5 for BM25; bge-small embeddings. Form ADV is merged by SEC CRD so one firm has one total. | Raw records → resolved graph with record IDs |
| Entity linking | Matches node labels plus aliases from the SEC filings (adviser and fund names) in the question. | `/v1/resolution` |
| Retrieval | Graph neighbourhood (filings and events first, portfolio lists last), BM25 and embeddings, fused by reciprocal rank. Each named entity's top two graph facts are pinned. | Gremlin/Cypher traversal + Elasticsearch |
| Model | Qwen3-4B-Instruct-2507, 4-bit, MLX (`mlx-community/Qwen3-4B-Instruct-2507-4bit`). Must cite `[F#]` on every sentence or answer `NOT IN THE MAP`. | Lab-trained SLM |
| Verifier | Drops a sentence when a citation doesn't exist, a number isn't in the cited facts, a named entity isn't in them, or a number isn't stated together with the entity in any one fact (stops two companies being merged into one claim). | Superconductor's evaluation boundary |
| `eval.py` | 13 golden questions: single facts, aggregation, multi-hop, and 3 the map can't answer. | Evaluation & Trust gate |

## Known limits

- The verifier is lexical. It caught a wrong figure ($9M), a wrong lead investor, a merged bankruptcy and a bad
  subtraction, but it can't see a correct-looking phrase applied to the wrong event (it let "ten months after
  launch" describe the Series A, when the fact says the seed). Next step: an NLI or cross-encoder check per sentence.
- 122 facts come from the original shell-script edges, which have no source URL. Answers that use them are
  flagged in `eval_results.json` (`cited: false`).
- The model doesn't do arithmetic reliably; the verifier removes computed totals and differences rather than
  checking them.
