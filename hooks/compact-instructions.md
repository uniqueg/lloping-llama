# Summary instructions (lloping-llama PreCompact hook)

This summary replaces the conversation: the session continues the same work from it alone. Keep
everything the default summary keeps; in addition to it, keep the state below, with exact values
(ids, numbers, branch names, commit SHAs, links, paths), each under its own heading:

- **Instructions in force**: the user's requests, instructions and limits, verbatim where they
  are short: task, scope, priorities, things not to do, agent or concurrency limits, suspend,
  pause or freeze notices. Drop an instruction only when a later one replaces it.
- **Work in progress**: uncommitted or unpushed changes with their paths, the error or test
  being worked on, and the last step taken.
- **Agents**: running and stopped background agents with their ids or names, tasks, clones or
  branches, and what each waits for, so they can be resumed or stopped instead of started again.
- **Pull requests and branches**: repository, number, head commit, draft or ready, CI state,
  review round, open review threads, and the merge gate (what or whom the merge waits for).
- **Decisions and questions**: pending decisions and open questions for the user, the answers
  already given (so nothing is asked twice), commitments made to the user, and work handed over
  to other people.
- **Next steps**: the next step of every open line of work, and what blocks it.

Leave out a heading that has nothing under it. Shorten what can be looked up again: tool output,
file contents and diffs, search results, and finished threads (merged pull requests, closed
issues, saved files) become one line with the link; settled decisions keep the decision, not the
reasoning that led to it.
