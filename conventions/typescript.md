---
id: K-TS
title: TypeScript code and tooling
applies_to:
  paths: ["*.ts", "*.tsx", "*.mts", "*.cts", "tsconfig*.json", "eslint.config.*"]
---

# TypeScript code and tooling

- TSDoc on exported APIs, and complete type annotations on exported functions, classes and module
  boundaries.
- No `any`: use `unknown` and narrow it; where that isn't possible, a commented exception that
  says why.
- Tooling: `strict: true` in `tsconfig.json`, and typescript-eslint with type-checked rules where
  the project lints. A missing tool is proposed (issue first), not worked around.

Check: exported APIs have TSDoc and annotations; every `any` has a comment that says why;
`strict` and the type-checked lint rules are not loosened.

Source: moved from `rules/global.md` ("TypeScript"), 2026-12.
