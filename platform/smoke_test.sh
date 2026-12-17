#!/usr/bin/env bash
# End-to-end check: storage counts, GraphQL queries, and three RAG questions through the API.
set -euo pipefail
gql() { curl -s -X POST localhost:4000/ -H 'content-type: application/json' -d "$1"; }
echo "== stats";   gql '{"query":"{ stats { entities facts relationships rawRecords secFilings queued failed } }"}'; echo
echo "== search";  gql '{"query":"{ search(text: \"sixthirty\") { id name type } }"}'; echo
echo "== filings"; gql '{"query":"{ filings(limit: 3) { accession filed form issuer { name } } }"}'; echo
for q in "Which funds does SixThirty manage and what are they worth?" \
         "Who are the directors of Immunophotonics according to its Form D filings?" \
         "What is Cultivation Capital's IRR on Tech Fund III?"; do
  echo "== ask: $q"
  gql "{\"query\":\"mutation(\$q:String!){ ask(question:\$q){ answer abstained seconds removed { text problems } } }\",\"variables\":{\"q\":\"$q\"}}" \
    | python3 -c 'import sys,json;a=json.load(sys.stdin)["data"]["ask"];print(a["answer"]);print("abstained:",a["abstained"],"|",a["seconds"],"s | removed:",len(a["removed"]))'
done
