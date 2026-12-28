---
id: K-RUNBOOK
title: Runbooks and command blocks
applies_to:
  paths: ["**/runbooks/**", "*runbook*.md"]
  artefacts: [runbook, command-block]
---

**Single source.** Every step of a deployment or operation lives in its runbook. Each block's
heading carries a marker: `READY` (can run now) or `WAITING (<for what>)`. Chat and to-dos name and
link `READY` blocks; they never hold a step the runbook lacks, or a second version of one.

**Command blocks** (also outside runbooks) hold only commands and `#` comments, expected output
included (`# Expect: …`). Explanations and UI steps go outside the block, sample output into a
`text` block. `runbook-lint <file.md>...` finds clear cases of prose in blocks tagged `sh`, `bash`,
`zsh`, `fish` or `shell`; it stays silent when in doubt, so a clean run is no proof.

**Order in a block or runbook that writes to a cluster:**

1. A pre-check before the first write stops the run unless all of it passes:
   - `kubectl auth can-i <verb> <resource> -n <namespace>` (or `oc auth can-i`) for **every** write
     that follows, deletes included, with the identity that will run it. Subresources need
     `--subresource` (`create routes.route.openshift.io --subresource=custom-host`);
     `routes/custom-host` reads as an [object's name](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_auth/kubectl_auth_can-i/).
   - A server-side dry run of every manifest or chart: `kubectl apply --dry-run=server` (or `oc`),
     `helm upgrade --dry-run=server --hide-secret` (without that flag, Helm
     [prints Secrets](https://helm.sh/docs/helm/helm_upgrade/)). It doesn't replace `can-i`.
     A manifest that needs an earlier step of the run (its namespace, a CRD, a deleted object) gets
     its dry run right after that step, and the pre-check says so.
2. Writes that the cluster can refuse come before deletes, so that a refusal leaves the old state
   running. Where a delete must come first, the runbook says why and how to restore.
3. Each write starts with an idempotent "already done?" check against the live state and says what
   it found. After an interruption, re-run the block to learn the state; never infer it from where
   the run stopped.

Check: `runbook-lint` passes on the changed Markdown files; every block has a marker; every write in
a block has its `can-i` and dry run before the first write (or the exception above), and its "already done?" check.

Source: reviewed learnings (2026-11), among them an outage after a delete whose follow-up write was
refused.
