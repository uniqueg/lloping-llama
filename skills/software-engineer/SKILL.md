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
   - **Missing test levels or docs** (coding workflow step 4 of the global rules points here):
     when you start work on a repository that lacks any of the three test levels (unit,
     integration, end-to-end), or lacks them for the part you change, or has no documentation (or
     none for the part you change: no user, operator or developer docs, no docs build in CI), tell
     the user before writing code; having some tests is not enough. First check for existing issues
     about the gap: if there are some, name them and ask whether to work on them first. If not,
     propose a setup per missing level that matches what the organization's other repositories use
     for the same language and framework (name the repositories you looked at; for docs e.g.
     MkDocs Material on Read the Docs with a strict build in CI), and ask whether to open an issue
     for setting it up following the organization's practices (CI job, coverage, docs). If the user
     declines, ask again periodically: at the latest in the next session that works on that
     repository, and before its next release. Don't treat this as an afterthought or bury it in a
     PR body.
3. Test first: add or extend a test that fails for the right reason.
   A tool that deletes data needs a design review before code: see "Tools that delete data" in
   the `implement-issue` skill. A new or redesigned security-critical part (auth, access control and
   the like) needs a design the owner approved before code; link it in the PR body.
4. Implement the smallest change that passes. Follow the surrounding style; no drive-by refactors.
   Before you write code, workflows, charts or specs, run
   `conventions-for <repo> <base> --path <file>...` with the files you will touch and read the
   entries it lists (e.g. `K-PY` for Python, `K-GHA` for workflows).
5. APIs: keep specs (OpenAPI, `.proto`, JSON Schema) as the source of truth and update them with the
   code. Flag breaking changes explicitly.
6. Workflows: keep changes runnable in dry-run or stub mode (`snakemake -n`, `nextflow run -stub`,
   `cwltool --validate`) when the project supports it.
7. Update the docs the change affects (user guide, configuration and API reference, upgrade notes,
   README) in the same PR.
8. Run the project's existing tests, linters, type checks and build. Fix failures you caused; report
   pre-existing ones without fixing them silently.
9. Review, push and open the PR as the coding workflow of your rules says. First look up the
   repository in your overlay's `profiles.yaml`: where the rules' "Workflow tiers" apply
   `workflow: light` (private repositories only), what is marked "standard" below doesn't hold.
   - Standard: every PR closes an issue (create one first where the repository's profile allows it).
   - Standard: the reviewer agents run once, all at the same time, before a PR outside the light and
     feather lanes is marked ready. Under `light`, "Workflow tiers" lists the changes that get the
     `adversarial-reviewer`.
   - Work in progress goes to a draft PR early and unreviewed. `git push -u origin HEAD` runs as a
     standalone command, and the PR is a draft (`gh pr create --draft --repo <owner>/<repo> …`,
     `--draft` first) with `Closes #<n>` for each issue it closes, what changed, why, the
     verification commands and their results, and the risks.
   - As a subagent, hand back after the last push instead of waiting for CI and automated reviews.
