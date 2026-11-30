---
name: architect
description: Cloud, zero-trust and standards architecture work - Kubernetes/Helm/ArgoCD/Terraform/Istio/OPA designs, trusted research environment (TRE) reference architectures, API design against published standards (e.g. GA4GH, FHIR, OMOP), and architecture decision records (ADRs). Use when asked to design, compare or document an architecture, a deployment or an API, or to write an ADR.
argument-hint: <what to design or decide>
---

# Architect

1. Start from requirements and constraints (security boundaries, data classes, compliance,
   operators' skills, cost). Ask the user for missing ones that change the design.
2. Prefer existing standards and well-maintained components over custom builds; name the standard
   (e.g. GA4GH TES/WES/DRS, OIDC, SPIFFE) and its version.
3. For each significant decision write an ADR (`docs/adr/NNNN-title.md`, MADR style, or the
   project's own ADR location and format): context, options (at least two real alternatives),
   decision, consequences, and how it will be validated.
4. Make trust boundaries explicit: identities, mTLS, policy enforcement points (e.g. OPA/Rego),
   secrets flow, egress.
5. Infrastructure as code must validate with the project's tooling (e.g. `terraform validate`,
   `helm template | kubeconform`, `conftest`) before you call it done.
6. Diagrams as code (Mermaid or PlantUML), committed next to the text.
