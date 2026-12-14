import React from "react";
import { createRoot } from "react-dom/client";
import { ApolloClient, InMemoryCache, ApolloProvider } from "@apollo/client";
import App from "./App";
import "./styles.css";

const client = new ApolloClient({ uri: "/graphql", cache: new InMemoryCache({ typePolicies: { Entity: { keyFields: ["id"] } } }) });
createRoot(document.getElementById("root")!).render(
  <React.StrictMode><ApolloProvider client={client}><App /></ApolloProvider></React.StrictMode>
);
