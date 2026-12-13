"""Tests of the pinned-docs helper (``lib/pinned_docs.py``, run as ``bin/pinned-docs``).

The tests scan fixture directories under ``tmp_path``; no test calls gh, git or the network.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import pinned_docs

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "bin" / "pinned-docs"

DEPLOY_MD = """\
# Deploy example-service

Install the chart:

    helm install example-service oci://registry.example.org/charts/example-service --version 0.6.1

Python 3.12 is needed for the client.
"""

VALUES_YAML = """\
image:
  repository: example-org/example-service
  tag: "0.6.1"
other:
  repository: example-org/other-service
  tag: 0.1.0
"""


def write(root: Path, files: dict[str, str | bytes]) -> Path:
    """Write fixture files below a root directory.

    Args:
        root: The directory.
        files: Paths relative to the root, and their content.

    Returns:
        The root directory.
    """
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)
    return root


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    """Create a docs repository clone that pins example-service in several ways.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The clone's directory.
    """
    outside = write(tmp_path / "outside", {"secret.md": "example-service 0.1.0\n"})
    root = write(
        tmp_path / "docs",
        {
            "deploy/example-service.md": DEPLOY_MD,
            "deploy/values.yaml": VALUES_YAML,
            "current.md": "Run `docker pull example-org/example-service:v0.7.0` first.\n",
            "minor.md": "The guide covers example-service 0.7.\n",
            "ahead.md": "Preview: example-service 0.8.0-rc.1\n",
            "CHANGELOG.md": "- example-service 0.5.0 released\n",
            "unrelated.md": "example-service-ui 0.1.0 and py-example-service 0.2.0\n",
            "image.png": b"\x89PNG\x00example-service 0.1.0",
            "vendor/.git/config": "example-service 0.1.0\n",
            "big.txt": "example-service 0.1.0\n" + "x" * pinned_docs.MAX_BYTES,
        },
    )
    (root / "link.md").symlink_to(outside / "secret.md")
    (root / "linked-dir").symlink_to(outside, target_is_directory=True)
    return root


def run(*argv: str) -> tuple[int, list[str]]:
    """Run the helper's main function.

    Args:
        *argv: Command-line arguments.

    Returns:
        The exit status and the output lines.
    """
    lines: list[str] = []
    status = pinned_docs.main(list(argv), out=lines.append)
    return status, lines


def scan(
    clone: Path, *extra: str, release: str = "0.7.0", name: str = "example-service"
) -> tuple[int, list[list[str]]]:
    """Run the scan subcommand on one clone.

    Args:
        clone: The clone.
        *extra: Further command-line arguments.
        release: The release version.
        name: The product name.

    Returns:
        The exit status and the output lines, split at tabs.
    """
    status, lines = run(
        "scan", "--release", release, "--name", name, *extra, f"example-org/docs={clone}"
    )
    return status, [line.split("\t") for line in lines]


def places(rows: list[list[str]]) -> list[tuple[str, str, str]]:
    """Reduce output rows to status, location and version, sorted.

    Args:
        rows: The output rows.

    Returns:
        The reduced rows.
    """
    return sorted((r[0], r[2], r[3]) for r in rows)


def test_outdated_pins_block_the_release(docs: Path) -> None:
    """A pin older than the release is a blocking finding naming file and line."""
    status, rows = scan(docs)
    blocking = sorted((r[2], r[3]) for r in rows if r[0] == "BLOCKING")
    assert status == 1
    assert blocking == [("deploy/example-service.md:5", "0.6.1"), ("deploy/values.yaml:3", "0.6.1")]
    assert all(r[1] == "example-org/docs" for r in rows)


def test_current_and_ahead_pins_pass(docs: Path) -> None:
    """Pins at the release (also as a prefix) or ahead of it are listed, not blocking."""
    _, rows = scan(docs)
    assert [p for p in places(rows) if p[0] != "BLOCKING"] == [
        ("AHEAD", "ahead.md:1", "0.8.0-rc.1"),
        ("CURRENT", "current.md:1", "0.7.0"),
        ("CURRENT", "minor.md:1", "0.7"),
    ]


def test_tracked_repository_passes(docs: Path) -> None:
    """A docs issue or PR for the repository turns its outdated pins into tracked ones."""
    url = "https://github.com/example-org/docs/issues/7"
    status, rows = scan(docs, "--tracked", f"example-org/docs={url}")
    tracked = [r for r in rows if r[0] == "TRACKED"]
    assert status == 0
    assert len(tracked) == 2
    assert all(url in r[4] and "names the release" in r[4] for r in tracked)


def test_env_files_are_never_read(tmp_path: Path) -> None:
    """.env and .env.* files are skipped (they may hold secrets); .env.example is scanned."""
    clone = write(
        tmp_path / "c",
        {
            ".env": "EXAMPLE_SERVICE_VERSION=0.1.0\n",
            "deploy/.env.local": "EXAMPLE_SERVICE_VERSION=0.1.0\n",
            "deploy/.env.example": "EXAMPLE_SERVICE_VERSION=0.1.0\n",
        },
    )
    _, rows = scan(clone, release="1.0.0", name="example-service")
    assert places(rows) == [("BLOCKING", "deploy/.env.example:1", "0.1.0")]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads files without permission")
def test_unreadable_file_is_reported(tmp_path: Path) -> None:
    """A file that can't be read is reported as not checked; the scan goes on."""
    clone = write(
        tmp_path / "c", {"a.md": "example-service 0.1.0\n", "b.md": "example-service 0.1.0\n"}
    )
    (clone / "a.md").chmod(0)
    try:
        status, rows = scan(clone, release="1.0.0", name="example-service")
    finally:
        (clone / "a.md").chmod(0o600)
    assert status == 1
    assert rows[0][:3] == ["NOT CHECKED", "example-org/docs", "a.md"]
    assert rows[0][3] == "unreadable"
    assert places(rows[1:]) == [("BLOCKING", "b.md:1", "0.1.0")]


GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.org",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.org",
}


def git(repo: Path, *args: str) -> str:
    """Run git in a test repository, without signing or user config.

    Args:
        repo: The repository.
        *args: The git arguments.

    Returns:
        The standard output.
    """
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=GIT_ENV
    ).stdout


def test_scan_reads_a_clone_without_checkout(tmp_path: Path) -> None:
    """A clone made with --no-checkout is read from its git objects, with the same skips."""
    src = write(
        tmp_path / "src",
        {
            "deploy/guide.md": "Install example-service 0.1.0 first.\n",
            "deploy/.env.example": "EXAMPLE_SERVICE_VERSION=0.2.0\n",
            ".env": "EXAMPLE_SERVICE_VERSION=0.3.0\n",
            "deploy/.env.local": "EXAMPLE_SERVICE_VERSION=0.3.0\n",
            "blog/example-service.md": "example-service 0.3.0\n",
            "CHANGELOG.md": "example-service 0.3.0\n",
            "logo.png": b"\x89PNG\x00example-service 0.3.0",
            "big.txt": "example-service 0.3.0\n" + "x" * pinned_docs.MAX_BYTES,
            "current.md": "example-service 1.0.0\n",
        },
    )
    (src / "link.md").symlink_to("deploy/guide.md")
    git(src, "init", "-q", "-b", "main")
    git(src, "add", "--all")
    git(src, "commit", "-q", "-m", "init")
    head = git(src, "rev-parse", "HEAD").strip()
    git(src, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/sub")
    git(src, "commit", "-q", "-m", "submodule")
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", f"file://{src}", str(clone), "--depth", "1", "-q", "--no-checkout"],
        check=True,
        capture_output=True,
        env=GIT_ENV,
    )
    assert sorted(p.name for p in clone.iterdir()) == [".git"]
    status, rows = scan(clone, release="1.0.0", name="example-service")
    assert status == 1
    assert places(rows) == [
        ("BLOCKING", "deploy/.env.example:1", "0.2.0"),
        ("BLOCKING", "deploy/guide.md:1", "0.1.0"),
        ("CURRENT", "current.md:1", "1.0.0"),
    ]


def test_scan_never_fetches_missing_objects(tmp_path: Path) -> None:
    """Files whose objects a partial clone lacks are reported, not fetched."""
    src = write(
        tmp_path / "src", {"a.md": "example-service 0.1.0\n", "b.md": "example-service 0.1.0\n"}
    )
    git(src, "init", "-q", "-b", "main")
    git(src, "config", "uploadpack.allowFilter", "true")
    git(src, "add", "--all")
    git(src, "commit", "-q", "-m", "init")
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", f"file://{src}", str(clone), "--filter=blob:none", "--no-checkout"],
        check=True,
        capture_output=True,
        env=GIT_ENV,
    )
    status, rows = scan(clone, release="1.0.0", name="example-service")
    assert status == 0
    assert [r[:4] for r in rows] == [
        ["NOT CHECKED", "example-org/docs", "a.md", "unreadable"],
        ["NOT CHECKED", "example-org/docs", "b.md", "unreadable"],
        ["NONE", "example-org/docs", "-", "-"],
    ]


def test_scan_reports_a_clone_git_cannot_read(tmp_path: Path) -> None:
    """A clone whose git objects can't be listed is reported as not checked."""
    clone = tmp_path / "broken"
    (clone / ".git").mkdir(parents=True)
    status, rows = scan(clone, release="1.0.0", name="example-service")
    assert status == 0
    assert rows[0][:4] == ["NOT CHECKED", "example-org/docs", ".git", "unreadable"]


def test_no_pins(tmp_path: Path) -> None:
    """A clone without pins prints a single note and passes."""
    clone = write(tmp_path / "c", {"README.md": "Nothing here.\n"})
    status, lines = run("scan", "--release", "1.0.0", "--name", "x", f"example-org/c={clone}")
    assert status == 0
    assert lines == ["NONE\texample-org/c\t-\t-\tno pinned version of the product found"]


@pytest.mark.parametrize(
    ("rel", "line"),
    [
        ("blog/2026-11-example-service.md", "EXAMPLE_SERVICE 0.9.0 blog"),
        ("news/example-service.md", "EXAMPLE_SERVICE 0.9.0 is out"),
        ("Releases/0.8.0.md", "EXAMPLE_SERVICE 0.8.0 release page"),
        ("release-notes/0.8.md", "EXAMPLE_SERVICE 0.8.0"),
        ("changelogs/example-service.md", "EXAMPLE_SERVICE 0.8.0"),
        ("guide.md", "# EXAMPLE_SERVICE 0.8.0 release page"),
        ("guide.md", "Requires example-service >= 0.6.0"),
        ("guide.md", "Since example-service 0.6.0, tasks can be cancelled."),
        ("guide.md", "Added in example-service 0.6.0."),
        ("guide.md", "Deprecated in EXAMPLE_SERVICE 0.6.0."),
        ("guide.md", "Deploy example-service on Kubernetes 1.28 with release 2.0.0"),
        ("package.json", '"example-service": ">=0.9.0"'),
        ("values.yaml", "example-service: ~0.10"),
        ("values.yaml", 'example_service_version: "^0.9.0"'),
        ("values.yaml", "example-service: <1.0"),
    ],
)
def test_no_false_blockers(tmp_path: Path, rel: str, line: str) -> None:
    """History pages, headings, constraints and other tools' versions are no pins.

    Args:
        tmp_path: pytest's temporary directory.
        rel: The file's path in the clone.
        line: Its only line.
    """
    clone = write(tmp_path / "c", {rel: line + "\n"})
    status, rows = scan(clone, release="1.0.0", name="example-service")
    assert status == 0
    assert [r[0] for r in rows] == ["NONE"]


@pytest.mark.parametrize(
    ("text", "line_no", "version"),
    [
        ("EXAMPLE_SERVICE_VERSION=0.9.0\n", 1, "0.9.0"),
        ("example_service_version: 0.9.0\n", 1, "0.9.0"),
        ('example_service_tag: "v0.9.0"\n', 1, "0.9.0"),
        (
            "example_service_image: ghcr.io/example-org/example-service:0.9.0"
            "  # example-service 0.9.0\n",
            1,
            "0.9.0",
        ),
        ("EXAMPLE_SERVICE-VERSION = 0.9.0\n", 1, "0.9.0"),
        ("EXAMPLE_SERVICE_VERSION=${EXAMPLE_SERVICE_VERSION:-0.9.0}\n", 1, "0.9.0"),
        ("image: example-org/example-service:${EXAMPLE_SERVICE_TAG-0.9.0}\n", 1, "0.9.0"),
        ("EXAMPLE_SERVICE_VERSION := 0.9.0\n", 1, "0.9.0"),
        ("image:\n  tag: 0.9.0\n  repository: example-org/example-service\n", 2, "0.9.0"),
        ("- tag: 0.9.0\n  repository: example-org/example-service\n", 1, "0.9.0"),
        ("docker run example-org/example-service:0.9.0 --port 8080 1.2.3\n", 1, "0.9.0"),
        ("Pull example-service release 0.9.0 and other 1.0.0\n", 1, "0.9.0"),
        (
            "  repository: org/example-service\n  mirror: org/example-service\n  tag: 0.9.0\n",
            3,
            "0.9.0",
        ),
    ],
)
def test_pin_forms(tmp_path: Path, text: str, line_no: int, version: str) -> None:
    """Keyed variables, Helm values in any key order and inline pins are found, once each.

    Args:
        tmp_path: pytest's temporary directory.
        text: The file's text.
        line_no: The expected line of the pin.
        version: The expected pinned version.
    """
    clone = write(tmp_path / "c", {"deploy.yaml": text})
    status, rows = scan(clone, release="1.0.0", name="example-service")
    assert status == 1
    assert places(rows) == [("BLOCKING", f"deploy.yaml:{line_no}", version)]


@pytest.mark.parametrize(
    "text",
    [
        "images:\n  - repository: example-org/example-service\n  - repository: example-org/other\n"
        "    tag: 0.1.0\n",
        "a:\n  repository: example-org/example-service\nb:\n  tag: 0.1.0\n",
        "a:\n  repository: example-org/example-service\n\n  tag: 0.1.0\n",
        "b:\n  tag: 0.1.0\na:\n  repository: example-org/example-service\n",
        "  tag: 0.1.0\n  # org/example-service mirror\n  repository: org/example-service\n",
        "- name: x\n  repository: org/example-service\n",
        "a:\n  repository: org/example-service\n  b: 1\n  c: 2\n  d: 3\n  tag: 0.1.0\n",
    ],
)
def test_window_stops_at_block_ends(tmp_path: Path, text: str) -> None:
    """Keys of another list item, block or paragraph don't count as the product's pin.

    Args:
        tmp_path: pytest's temporary directory.
        text: The file's text.
    """
    clone = write(tmp_path / "c", {"values.yaml": text})
    _, rows = scan(clone, release="1.0.0", name="example-service")
    assert [r[0] for r in rows] == ["NONE"]


@pytest.mark.parametrize(
    ("pinned", "release", "expected"),
    [
        ("0.6.1", "0.7.0", "outdated"),
        ("v0.7.0", "0.7.0", "current"),
        ("0.7", "0.7.3", "current"),
        ("0.7.1", "0.7", "current"),
        ("1.0.0", "0.9.9", "ahead"),
        ("0.7.0-rc.1", "0.7.0", "outdated"),
        ("0.7.0", "0.7.0-rc.1", "ahead"),
        ("0.7.0-rc.2", "0.7.0-rc.10", "outdated"),
        ("0.7.0-rc.1", "0.7.0-rc.1", "current"),
        ("0.7.0-beta", "0.7.0-alpha", "ahead"),
        ("0.7.0-rc.1", "0.7.0-rc", "ahead"),
        ("0.7.0-1", "0.7.0-rc", "outdated"),
        ("0.7.0-rc", "0.7.0-1", "ahead"),
    ],
)
def test_compare(pinned: str, release: str, expected: str) -> None:
    """Versions compare by SemVer precedence; a shorter pin covers its prefix.

    Args:
        pinned: The pinned version.
        release: The release version.
        expected: The expected classification.
    """
    assert pinned_docs.compare(pinned, release) == expected


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["scan", "--release", "not-a-version", "--name", "x", "o/r=."],
        ["scan", "--release", "1.0.0", "--name", "x", "no-equals-sign"],
        ["scan", "--release", "1.0.0", "--name", "x", "--tracked", "o/r", "o/r=."],
        ["scan", "--release", "1.0.0", "--name", "x", "o/r=/nonexistent/path"],
        ["repos", "../escape", "--for", "x", "--release", "1.0.0"],
        ["repos", "example-org", "--for", "../x", "--release", "1.0.0"],
        ["repos", "example-org", "--for", "x", "--release", "1.0.0+$(id)"],
    ],
)
def test_usage_errors(argv: list[str]) -> None:
    """Bad arguments exit with status 2.

    Args:
        argv: The command-line arguments.
    """
    with pytest.raises(SystemExit) as exc:
        pinned_docs.main(argv, out=lambda _line: None)
    assert exc.value.code == 2


def repos(
    tmp_path: Path, listing: str | None, product: str = "example-service", **env: str
) -> tuple[int, list[list[str]]]:
    """Run the repos subcommand against an overlay with the given docs-repos.txt.

    Args:
        tmp_path: pytest's temporary directory.
        listing: The file's text, or None for no file.
        product: The product name.
        **env: Environment variables; ``AGENT_CLONES`` defaults to ``tmp_path/clones``.

    Returns:
        The exit status and the output lines, split at tabs.
    """
    overlay = tmp_path / "overlay"
    overlay.mkdir(exist_ok=True)
    if listing is not None:
        write(overlay, {"orgs/example-org/docs-repos.txt": listing})
    environ = {
        "LLOPING_LLAMA_OVERLAY": str(overlay),
        "AGENT_CLONES": str(tmp_path / "clones"),
        **env,
    }
    lines: list[str] = []
    status = pinned_docs.main(
        ["repos", "example-org", "--for", product, "--release", "v0.7.0"],
        out=lines.append,
        environ=environ,
    )
    return status, [line.split("\t") for line in lines]


def test_repos_prints_commands_per_repository(tmp_path: Path) -> None:
    """Repos prints each repository's clone and search commands, and a scratch directory."""
    status, rows = repos(tmp_path, "# docs\n\nexample-org/docs  # main\nexample-org/ops\n")
    assert status == 0
    scratch = rows[-1][1]
    assert rows[-1][0] == "SCRATCH"
    assert scratch.startswith(str(tmp_path / "clones" / "pinned-"))
    assert not Path(scratch).exists()
    clone = f"{scratch}/example-org/docs"
    assert rows[:3] == [
        ["REPO", "example-org/docs", clone],
        [
            "RUN",
            "example-org/docs",
            f"git clone git@github.com:example-org/docs.git {clone} --depth 1 -q --no-checkout",
        ],
        [
            "SEARCH",
            "example-org/docs",
            'gh api "search/issues?q=repo:example-org/docs+is:open+example-service+0.7.0"'
            ' --jq ".items[].html_url"',
        ],
    ]
    assert [r[:2] for r in rows[3:6]] == [
        [kind, "example-org/ops"] for kind in ("REPO", "RUN", "SEARCH")
    ]


CLONES = "/home/alice/agent-clones"
CLONE_COMMAND = pinned_docs.CLONE.format(
    repo="example-org/docs", dir=f"{CLONES}/pinned-abc123/example-org/docs"
)
SEARCH_COMMAND = pinned_docs.SEARCH.format(
    repo="example-org/docs", product="example-service", release="0.7.0"
)


def _rule_matches(rule: str, command: str) -> bool:
    """Match a Bash permission rule like Claude Code: only ``*`` is a wildcard (any text)."""
    inner = re.fullmatch(r"Bash\((.*)\)", rule)
    if not inner:
        return False
    pattern = inner[1].replace("[", "[[]").replace("?", "[?]")
    return fnmatch.fnmatchcase(command, pattern)


def _documented_rules() -> list[str]:
    """Return the allow rules that the Permissions part of docs/reviewers.md lists."""
    text = (ROOT / "docs" / "reviewers.md").read_text()
    section = text[text.index("### Permissions") :]
    start = section.index("```json\n") + len("```json\n")
    rules = json.loads("[" + section[start : section.index("```", start)] + "]")
    return [r.replace("<clones>", CLONES) for r in rules]


def test_settings_example_allows_the_search_and_asks_nothing() -> None:
    """The example allows the printed search; no ask or deny rule hits the search or the clone."""
    perms = json.loads((ROOT / "templates" / "settings.example.json").read_text())["permissions"]
    assert any(_rule_matches(r, SEARCH_COMMAND) for r in perms["allow"])
    for command in (CLONE_COMMAND, SEARCH_COMMAND):
        assert not [r for r in perms["ask"] + perms["deny"] if _rule_matches(r, command)], command


@pytest.mark.parametrize(
    "command",
    [
        CLONE_COMMAND,
        SEARCH_COMMAND,
        "pinned-docs procedure",
        "pinned-docs repos example-org --for example-service --release 0.7.0",
    ],
)
def test_documented_rules_allow_the_printed_commands(command: str) -> None:
    """Each command of the procedure matches an allow rule that docs/reviewers.md lists."""
    assert any(_rule_matches(r, command) for r in _documented_rules()), command


def test_documented_clone_rule_stays_in_the_scratch() -> None:
    """The documented clone rule doesn't allow clones outside the clone root's scratch."""
    outside = pinned_docs.CLONE.format(repo="example-org/docs", dir="/home/alice/elsewhere")
    assert not any(_rule_matches(r, outside) for r in _documented_rules())


def test_repos_reports_bad_and_duplicate_lines(tmp_path: Path) -> None:
    """Lines that aren't <owner>/<repo> are reported; duplicates are listed once."""
    status, rows = repos(tmp_path, "example-org/docs\nnot a repo\nexample-org/docs\n")
    assert status == 0
    assert ["NOT CHECKED", "not a repo", "not an <owner>/<repo>"] in rows
    assert [r[0] for r in rows].count("REPO") == 1


@pytest.mark.parametrize(
    ("listing", "env", "reason"),
    [
        ("example-org/docs\n", {"LLOPING_LLAMA_OVERLAY": ""}, "LLOPING_LLAMA_OVERLAY is not set"),
        (None, {}, "no docs-repos.txt"),
        ("example-org/docs\n", {"AGENT_CLONES": ""}, "AGENT_CLONES not set"),
        ("# none yet\n", {}, "no docs repositories listed"),
        ("example-org/hooks\n", {}, "no docs repositories listed"),
    ],
)
def test_repos_not_checked(
    tmp_path: Path, listing: str | None, env: dict[str, str], reason: str
) -> None:
    """Without the overlay's list, a clone root or any usable repository, exit 1.

    Args:
        tmp_path: pytest's temporary directory.
        listing: The docs-repos.txt text, or None for no file.
        env: Environment overrides.
        reason: Text the last line's reason must contain.
    """
    status, rows = repos(tmp_path, listing, **env)
    assert status == 1
    assert rows[-1][0] == "NOT CHECKED"
    assert reason in rows[-1][-1]
    assert "SCRATCH" not in [r[0] for r in rows]


@pytest.mark.parametrize(
    ("repo", "product", "rule"),
    [
        ("example-org/merge-docs", "example-service", "gh api"),
        ("example-org/docs", "webhooks", "gh api"),
        ("example-org/Delete-me", "example-service", "gh api"),
        ("example-org/secrets", "example-service", "gh api"),
        ("example-org/docs", "environments-api", "gh api"),
        ("example-org/docs-nc", "example-service", "git"),
        ("example-org/a..b", "example-service", "git"),
        ("example-org/x--template", "example-service", "git"),
        ("example-org/x-qc", "example-service", "git"),
    ],
)
def test_repos_skips_commands_a_rule_would_block(
    tmp_path: Path, repo: str, product: str, rule: str
) -> None:
    """A name that a gh api deny rule or a git ask or deny rule would match isn't used.

    Args:
        tmp_path: pytest's temporary directory.
        repo: The docs repository.
        product: The product name.
        rule: The kind of rule named in the reason.
    """
    status, rows = repos(tmp_path, f"{repo}\nexample-org/ok\n", product=product)
    assert rows[0] == ["NOT CHECKED", repo, f"name triggers a rule of {rule}"]
    if product == "example-service":
        assert status == 0
        assert rows[1][:2] == ["REPO", "example-org/ok"]
    else:
        assert status == 1


def test_denied_words_cover_the_settings_example() -> None:
    """Every plain-word gh api deny rule of the settings example is in DENIED_RE."""
    settings = json.loads((ROOT / "templates" / "settings.example.json").read_text())
    words = [
        m[1]
        for rule in settings["permissions"]["deny"]
        if (m := re.fullmatch(r"Bash\(gh api \*([A-Za-z]+)\*\)", rule))
    ]
    assert words
    assert all(pinned_docs.DENIED_RE.search(f"x{w}x") for w in words)


def test_procedure_prints_the_reference() -> None:
    """The procedure subcommand prints the shared procedure that the reviewers follow."""
    status, lines = run("procedure")
    assert status == 0
    text = "\n".join(lines)
    assert "pinned-docs repos" in text
    assert "search/issues" in text
    assert "AGENT_CLONES" in text
    assert "gh issue list" not in text
    assert "advisory" in text


def test_entry_point_runs_the_module(docs: Path) -> None:
    """The bin/ entry point runs the module and passes the exit status on."""
    result = subprocess.run(
        [
            sys.executable,
            str(ENTRY),
            "scan",
            "--release",
            "0.7.0",
            "--name",
            "example-service",
            f"example-org/docs={docs}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "BLOCKING\texample-org/docs\tdeploy/example-service.md:5\t0.6.1" in result.stdout


def test_main_prints_to_stdout(docs: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Without an output function, main prints to stdout."""
    status = pinned_docs.main(
        ["scan", "--release", "0.7.0", "--name", "example-service", f"example-org/docs={docs}"]
    )
    assert status == 1
    assert "BLOCKING" in capsys.readouterr().out
