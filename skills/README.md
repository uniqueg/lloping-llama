# Skills

One folder per skill, each with a `SKILL.md` (frontmatter `name`, `description`) and optional
reference files and scripts. Claude Code loads them when the plugin is enabled; they run as
`/lloping-llama:<name>`, or Claude picks them by their description.

```text
align-repo/         align a repository with its org's repository policy (in your overlay)
architect/          cloud, zero-trust and standards architecture: designs, API design, ADRs
code-reviewer/      read-only review of someone else's PR or branch; a report, never posted
implement-issue/    a GitHub issue end to end, up to a ready PR; scripts/codeowners.py lists the
                    CODEOWNERS of the changed paths
message-drafts/     turn messages for people into unsent Slack drafts; auto-send only where allowed
software-engineer/  test-first features and fixes, ending in a draft PR
wind-down/          end a session so that nothing lives only in it: agents, pushes, board, state,
                    memory, then a report with the next session's first prompt
```

Skills here are generic: anything about you, your orgs or your projects belongs in your overlay
(see `templates/overlay/`), which skills read at run time.
