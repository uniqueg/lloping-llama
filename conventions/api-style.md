---
id: K-API
title: API, spec and config schema style
applies_to:
  paths: ["**/openapi*.yaml", "**/openapi*.yml", "**/openapi*.json", "**/*.proto", "**/*.graphql", "**/*.schema.json", "**/schema*.json", "**/schemas/**"]
---

# API, spec and config schema style

Additions to an API or spec (OpenAPI, JSON Schema, Protobuf, GraphQL, config schemas) use its
existing style:

- field and parameter case (`snake_case` vs `camelCase`) and naming patterns;
- enum style, error shapes (status codes, error body fields), pagination and versioning;
- required vs optional, descriptions and examples.

The existing style wins over any general preference. A deviation is the owner's decision, raised
first with arguments.

Check: every added field, parameter, enum and error follows the spec's existing style; a
deviation has a recorded decision.

Source: moved from `rules/global.md` ("Follow ecosystem conventions exactly") and the contract
reviewer's "API and spec style", 2026-12.
