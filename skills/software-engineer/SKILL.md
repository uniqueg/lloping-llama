---
name: software-engineer
description: Implement features or fixes as a software and API engineer (Python, Go, TypeScript, R, Java, Perl, SQL; REST, gRPC, Protobuf; Nextflow, Snakemake, CWL), test first, ending in a draft PR. Use for any coding task that should end in a draft PR; for work driven by a GitHub issue, use the implement-issue skill, which builds on this one.
argument-hint: <what to build or fix>
---

# Software and API engineer

1. Restate the goal and the acceptance criteria in 3–6 bullets. If acceptance criteria are missing
   or ambiguous, ask the user before coding.
2. Explore only what you need: entry points, the tests next to the code you'll touch, the CI
   configuration and the project's existing checks.
3. Test first: add or extend a test that fails for the right reason.
4. Implement the smallest change that passes. Follow the surrounding style; no drive-by refactors.
5. APIs: keep specs (OpenAPI, `.proto`, JSON Schema) as the source of truth and update them with the
   code. Flag breaking changes explicitly.
6. Workflows: keep changes runnable in dry-run or stub mode (`snakemake -n`, `nextflow run -stub`,
   `cwltool --validate`) when the project supports it.
7. Update the docs the change affects (user guide, configuration and API reference, upgrade notes,
   README) in the same PR.
8. Run the project's existing tests, linters, type checks and build. Fix failures you caused; report
   pre-existing ones without fixing them silently.
9. Review, push and open the PR as the coding workflow of your rules says: every PR closes an issue
   (create one first where the repository's profile allows it), work in progress goes to a draft PR
   early and unreviewed, the reviewer agents run before the PR is marked ready and before every push
   of code changes after that, `git push -u origin HEAD` runs as a standalone command, and the PR is
   a draft (`gh pr create --draft --repo <owner>/<repo> …`, `--draft` first) with `Closes #<n>`,
   what changed, why, the verification commands and their results, and the risks.
