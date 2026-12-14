import { gql } from "@apollo/client";

export const STATS = gql`query Stats { stats { entities facts relationships rawRecords secFilings queued failed } }`;
export const SEARCH = gql`query Search($text: String!) { search(text: $text, limit: 10) { id name type } }`;
export const GRAPH = gql`query Graph($id: ID, $ids: [ID!], $hops: Int) {
  graph(id: $id, ids: $ids, hops: $hops) { nodes { id name type degree status flag sources } links { source target rel } } }`;
export const ENTITY = gql`query Entity($id: ID!) {
  entity(id: $id) { id name type sources attrs { key value }
    facts(limit: 30) { id text url kind date }
    neighbors(limit: 80) { rel direction url other { id name type } } } }`;
export const FILINGS = gql`query Filings { filings(limit: 12) { accession form filed url issuer { id name } } }`;
export const ASK = gql`mutation Ask($q: String!) { ask(question: $q) {
  question answer abstained seconds draft entities { id name type }
  sources { id text url entityIds } removed { text problems } } }`;
