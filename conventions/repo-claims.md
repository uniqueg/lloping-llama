---
id: K-CLAIMS
title: Claims in repository content
applies_to:
  paths: ["*.md", "*.rst", "docs/**"]
  artefacts: [changelog, issue, pull-request, release-notes]
---

Repository content (docs, READMEs, changelogs, release notes, issues and PRs) states facts: what
the code does, what was released, what was decided in public.

- Never present internal goals, plans or wishes as agreed, decided or planned, unless a public
  record says so; then link it.
- What another product, UI, API or tool shows or can do has a source (a link, its docs, a command's
  output) or is marked "unconfirmed".
- A feature that is only partly available says what works now and what's missing.

Check: every statement about plans, agreements or status has a public source or is phrased as
fact about the code; every claim about what another product, UI, API or tool shows or can do has a
source or says "unconfirmed".

Source: a reviewed learning (2026-11) about an internal goal presented as agreed, and one (2026-12) about
unsourced product claims.
