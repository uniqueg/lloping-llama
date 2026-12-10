---
id: K-HELM
title: Helm charts
applies_to:
  paths: ["**/Chart.yaml", "**/values*.yaml", "**/values.schema.json", "charts/**"]
---

# Helm charts

- Values keys are camelCase, starting with a lower-case letter, as Helm's
  [values best practices](https://helm.sh/docs/chart_best_practices/values/) say.
- Chart layout and templates follow Helm's
  [chart best practices](https://helm.sh/docs/chart_best_practices/); the chart's existing style
  wins where they leave a choice.
- A renamed or removed values key is a breaking change of the chart's configuration (see the
  contract reviewer's breaking-change check).

Check: new values keys are camelCase; new keys are documented where the chart documents its
values (README, comments, `values.schema.json`).

Source: moved from `rules/global.md` ("Follow ecosystem conventions exactly"), 2026-12.
