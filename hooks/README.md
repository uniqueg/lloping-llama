# Hooks

Event hooks of the plugin go into `hooks/hooks.json`, with their scripts next to it, referenced as
`${CLAUDE_PLUGIN_ROOT}/hooks/<script>`.

```text
slack_send_guard.py   PreToolUse on slack_send_message and slack_schedule_message: blocks
                      sends to channels and groups, to persons not marked `send: auto` in
                      the people file, and auto-sent messages without the auto-send note;
                      blocks the send if it fails or times out (`onFailure`)
exit_plan_guard.py    PreToolUse on ExitPlanMode: holds the plan, once per turn, while the
                      user's last message asks Claude a question or offers material
quota_guard.py        PreToolUse on Agent, Task and Workflow: refuses new agents
                      at or above the weekly quota cutoff (98 %) or the 5-hour one (95 %),
                      or the session's `quota-limit`; on SendMessage: never refuses, reminds
                      at a hard cutoff to only stop agents; PostToolUse and UserPromptSubmit:
                      tells the session once when it crosses a cutoff; SessionStart: one
                      line with the current readings and `quota-limit show`; bin/quota-limit
                      sets and shows the session's cutoffs
precompact_instructions.py
                      PreCompact (manual and auto): prints compact-instructions.md as the
                      instructions for the compaction summary; never blocks
```

The Slack guard needs `LLOPING_LLAMA_OVERLAY` (or `LLOPING_LLAMA_PEOPLE`) in the environment; see the
docs page "Messages". The ExitPlanMode guard needs nothing but `python3`; see
`docs/reference.md#hooks` for its rules and measurement. The quota guard needs `python3` and
the status line (`bin/claude-statusline`), which saves the weekly and 5-hour usage it reads; see
`docs/reference.md#quota-cutoffs`. The PreCompact hook needs only `python3`; edit its text
in `compact-instructions.md`.

```text
Hook          Files                               Docs
------------  ----------------------------------  ---------------------
profile-gate  profile-gate, profile_gate.py,      docs/profile-gate.md
              profile_gate_*.py (its parts)
pre-push      pre-push-checks.sh                  docs/reference.md#hooks
deny-env      deny-env-files.sh                   docs/reference.md#hooks
notify        ../bin/claude-notify                docs/reference.md#bin
```

The profile gate also denies or asks before risky git options (programs, configuration, force
pushes, writes outside the allowed folders). Once it is turned on (`LLOPING_LLAMA_PROFILES`, with
`PROFILE_GATE_WRITE_ROOTS` naming your agents' folders), most text rules for git in your settings
can go; `docs/profile-gate.md#git-options` lists which, and which stay. Its guards deny deletes of
the shared temporary folder as a whole, cluster tools in subagents without their own kubeconfig and
`gh` writes with a missing or blank body file (`docs/profile-gate.md#guards`). The shell hooks are
tested in `tests/smoke.sh`.

The profile gate and the Slack guard have `"onFailure": "block"` in `hooks.json`: from Claude Code
2.1.295 on, a hook that can't start, is killed or times out blocks the call instead of letting it
through. `docs/profile-gate.md#when-the-gate-fails` says how to get out if the gate blocks every
command. The other hooks don't have it: `deny-env-files.sh` blocks on its own errors, and blocking
when it can't start would take away the file tools a repair needs; the rest only warn or let calls
through on purpose.

Every hook script is checked in CI (shell scripts with shellcheck; Python scripts with ruff,
mypy and pytest at 100% coverage, `tests/`) and gets a full review (adversarial and quality
reviewers) before it is merged, because hooks run on every matching tool call.
