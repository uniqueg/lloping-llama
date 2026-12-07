# Summary instructions (lloping-llama PreCompact hook)

This summary replaces the conversation: the session continues the same work from it alone. Keep
what the next turns need to act correctly, and drop what they can look up again.

Keep, with exact values (ids, numbers, branch names, commit SHAs, links, paths):

- The user's latest instructions and limits, in their own words where they are short: the task,
  scope, priorities, things the user said not to do, agent or concurrency limits, and suspend,
  pause or freeze notices. A later instruction replaces an earlier one; keep only the one in force.
- Running and stopped background agents: their ids or names, tasks, clones or branches, and what
  each is waiting for, so they can be resumed or stopped instead of started again.
- Open pull requests and branches: repository, number, head commit, draft or ready, CI state,
  review round and open review threads, and the merge gate (what or whom the merge waits for).
- Pending decisions and open questions for the user, and the answers the user already gave, so
  nothing is asked twice.
- Commitments made to the user in this session (what was promised, by when) and work handed over
  to other people.
- The next step of every open line of work, and what blocks it.

Drop: tool output, file contents and diffs (they can be read again), search results, finished
threads whose outcome is recorded elsewhere (merged pull requests, closed issues, saved files:
keep one line with the link), and the reasoning that led to settled decisions (keep the decision).

Write the summary as short lists under these headings: Instructions in force, Agents, Pull
requests and branches, Decisions and questions, Next steps. Leave out a heading that has nothing
under it.
