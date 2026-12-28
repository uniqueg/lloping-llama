# Profiles

A profile says how much an agent may do in a repository and whom it must involve. Profiles live in
your overlay's `profiles.yaml`; rights follow the repository, not the session.

## The six profiles

```text
Profile                    You are                     Agents may                            Decides
-------------------------  --------------------------  ------------------------------------  ---------------------------
owner-sole                 the only owner              everything your global rules allow    you
owner-blessed-maintainer   owner, with a maintainer    draft, then involve the maintainer    maintainer; you as fallback
owner-shared               one of several owners       draft proposals, wait for consensus   consensus of the owners
maintainer                 maintainer for an owner     act within listed responsibilities    you within them, else owner
developer                  a developer                 issues, PRs, feature branches         the repository's maintainers
contributor                an outside contributor      issues, PRs from a fork only          the repository's maintainers
```

- **owner-sole:** no restrictions beyond your global rules.
- **owner-blessed-maintainer:** involve the blessed maintainer in every decision. You may overrule
  when the maintainer is unavailable, under time pressure or without consensus; agents say so when
  they draft such a decision.
- **owner-shared:** decisions need consensus with the co-owners.
- **maintainer:** decide only within the responsibilities listed for the repository; everything
  else goes to the owner as a question.
- **developer:** issues and PRs per the repository's policy, feature branches allowed; extra rights
  are listed per repository.
- **contributor:** issues, and PRs from your fork only.

## profiles.yaml

```yaml
version: 1
unknown: ask            # unknown repository: ask once, then record it here

profiles:               # the six definitions above (description, decides, requires)
  owner-sole: {description: "...", decides: you}
  # ...

repositories:           # first match wins; `*` matches any characters except `/`
  - match: example-org/example-site
    profile: owner-blessed-maintainer
    maintainer: alice   # GitHub login; described in me/people.md
  - match: example-org/example-sdk
    profile: owner-shared
    co_owners: [bob]
  - match: other-org/example-service
    profile: maintainer
    owner: carol
    responsibilities: [CI and release workflows, dependency updates]
  - match: upstream-org/*
    profile: contributor
  - match: gitlab.example.org/group/sub/project   # outside github.com: host/path
    profile: owner-shared
    co_owners: [erin]   # handles on that host
  - match: example-org/*
    profile: owner-sole
```

Fields per repository entry:

```text
Field             Required for                 Meaning
----------------  ---------------------------  ---------------------------------------------
match             all                          owner/repo, or a glob such as example-org/*;
                                               outside github.com host/path (e.g. GitLab,
                                               subgroups included)
profile           all                          one of the six profiles
maintainer        owner-blessed-maintainer     the blessed maintainer's GitHub login
co_owners         owner-shared                 the other owners' GitHub logins
owner             maintainer, developer        the owner's GitHub login
responsibilities  maintainer                   what you may decide yourself
extra_rights      developer (optional)         rights beyond issues, PRs and feature branches
allowed_actions   any (optional)               actions the profile gate lets through (push,
                                               merge); also per profile under `profiles`
merge_asks        any (optional)               guarded paths: merges of PRs that touch them
                                               ask `who` (see Profile gate)
workflow          owner-sole (optional)        `light` or `standard` (default): how much
                                               process a PR needs (see Workflow tiers)
```

Instead of the `repositories` list, entries may also go into a `repos` mapping keyed by name or
glob (`repos: {example-org/example-site: {profile: ...}}`); there an exact name wins over a glob.
`repositories` is checked first.

The template in `templates/overlay/profiles.yaml` has the full definitions and examples. The
[profile gate](profile-gate.md) hook applies the profiles to `gh`, `glab` and `git` actions (pushes
and merges); agents still look the profile up before every other GitHub or GitLab action. A
repository on a host that no entry names gets the `contributor` profile there.

## Workflow tiers

The profile says what agents may do; `workflow` says how much process their pull requests need.
`light` is for private repositories that only you work in and where nothing is urgent:

```yaml
repositories:
  - match: you/agent-overlay
    profile: owner-sole
    workflow: light
```

```text
Step                       standard                       light
-------------------------  -----------------------------  ----------------------------------------
Issues                     every PR closes an issue, one  a PR may bundle related changes, with or
                           issue per PR                   without an issue
Reviewer agents            by lane (see Reviewers)        none; the adversarial-reviewer alone for
                                                          security and what agents may do
Automated reviews          waited for                     not waited for
Releases                   when a planned deployment      when another project needs the change
                           needs them
Feature branch and PR,     yes                            yes
tests first, docs with
the change, green CI,
hard rules, merge rights
```

- `light` counts only in private `owner-sole` repositories whose entry names no other people.
  Anywhere else, and for any other value (also a misspelt one), agents follow `standard`. Mind
  globs: under `you/*`, the setting applies to your private repositories only.
- `profiles.yaml` doesn't say whether a repository is private: agents check it (`gh repo view
  <owner>/<repo> --json visibility`), and follow `standard` if they can't tell.
- PRs take the [light lane](reviewers.md#light-lane): the author reads the diff, and the PR body
  says "light lane" and gives the setting as the reason.
- The adversarial-reviewer, alone, still reviews changes to security (secrets, access, input
  validation, release workflows), permissions, hooks, the profile gate, tools that delete data
  (their design first), and agents' rules, settings and profiles. This list replaces the coding
  workflow's "always fully reviewed" list, so e.g. Dockerfiles, Helm charts and dependency
  manifests get no reviewer.
- A release that another project needs still goes through all the checks of
  [Releases](releases.md).
- Not waiting for automated reviews doesn't mean ignoring them: threads that are open when the PR
  is about to be merged are answered first.
- The setting is for agents, which read it with the rest of the entry. The [profile
  gate](profile-gate.md) accepts the field and ignores its value: no value changes what may be
  pushed or merged.
