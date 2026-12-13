# Workflows

Workflow scripts (`.js` files for Claude Code's Workflow tool) go into this folder; Claude Code
discovers them when the plugin is enabled and runs them as `/lloping-llama:<name>`.

```text
pre-release-review.js   pre-release review of a repository (security, functional, best practice,
                        integration, docs elsewhere that pin the product), with an adversarial
                        check of high and medium findings; args {repo, since?, context?}
```

If the Workflow tool doesn't find a workflow by name, read its file and pass the text inline as
`script` (see the gotchas in the docs).

A workflow fans work out to several agents in a fixed structure (e.g. a pre-release review with one
reviewer per area and an adversarial check of their findings). Like skills, workflows stay generic
and read project specifics from your overlay.
