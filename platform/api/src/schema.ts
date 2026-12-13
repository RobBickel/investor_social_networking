export const typeDefs = `#graphql
  "A resolved entity: company, fund, adviser, person, organization or SEC filing."
  type Entity {
    id: ID!
    name: String
    type: String
    attrs: [Attr!]!
    "Sources that contributed to this entity (curated_map, sec_form_d), from Cassandra."
    sources: [String!]!
    facts(limit: Int = 25): [Fact!]!
    neighbors(limit: Int = 60): [Edge!]!
  }
  type Attr { key: String!, value: String! }
  type Edge { rel: String!, direction: String!, url: String, other: Entity! }
  type Fact { id: ID!, text: String!, url: String, kind: String, date: String }

  "A raw SEC Form D document as scraped, from Cassandra."
  type Filing { accession: ID!, form: String, filed: String, url: String, cik: String, issuer: Entity }

  "status: curated portfolio status; flag: verify (dated or disputed) or former; sources: curated_map and/or sec_form_d."
  type GraphNode { id: ID!, name: String, type: String, degree: Int!, status: String, flag: String, sources: [String!]! }
  type GraphLink { source: ID!, target: ID!, rel: String! }
  type GraphData { nodes: [GraphNode!]!, links: [GraphLink!]! }

  type Stats { entities: Int!, facts: Int!, relationships: Int!, rawRecords: Int!, secFilings: Int!, queued: Int!, failed: Int! }

  type Source { id: String!, text: String!, url: String, "Entities this fact is about." entityIds: [ID!]! }
  type Removed { text: String!, problems: [String!]! }
  type Answer {
    question: String!
    answer: String!
    abstained: Boolean!
    seconds: Float!
    draft: String!
    entities: [Entity!]!
    sources: [Source!]!
    removed: [Removed!]!
  }

  type Query {
    search(text: String!, limit: Int = 12): [Entity!]!
    entity(id: ID!): Entity
    "Neighbourhood around one entity (id), around a set of entities such as an answer's evidence (ids), or the best-connected part of the graph."
    graph(id: ID, ids: [ID!], hops: Int = 1, limit: Int = 160): GraphData!
    filings(limit: Int = 25): [Filing!]!
    stats: Stats!
  }

  type Mutation {
    "Ask the small-model RAG a question; every kept sentence cites a source fact."
    ask(question: String!): Answer!
  }
`;
