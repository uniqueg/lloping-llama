"""Tests of the pinned-docs helper (``lib/pinned_docs.py``, run as ``bin/pinned-docs``).

The tests scan fixture directories under ``tmp_path``; no test calls gh, git or the network.
"""

from __future__ import annotations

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
            ".git/config": "example-service 0.1.0\n",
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


def test_no_pins(tmp_path: Path) -> None:
    """A clone without pins prints a single note and passes."""
    clone = write(tmp_path / "c", {"README.md": "Nothing here.\n"})
    status, lines = run("scan", "--release", "1.0.0", "--name", "x", f"example-org/c={clone}")
    assert status == 0
    assert lines == ["NONE\texample-org/c\t-\t-\tno pinned version of the product found"]


@pytest.mark.parametrize(
    ("rel", "line"),
    [
        ("blog/2026-11-tesk.md", "TESK 0.9.0 blog"),
        ("news/tesk.md", "TESK 0.9.0 is out"),
        ("Releases/0.8.0.md", "TESK 0.8.0 release page"),
        ("release-notes/0.8.md", "TESK 0.8.0"),
        ("changelogs/tesk.md", "TESK 0.8.0"),
        ("guide.md", "# TESK 0.8.0 release page"),
        ("guide.md", "Requires tesk >= 0.6.0"),
        ("guide.md", "Since tesk 0.6.0, tasks can be cancelled."),
        ("guide.md", "Added in tesk 0.6.0."),
        ("guide.md", "Deprecated in TESK 0.6.0."),
        ("guide.md", "Deploy tesk on Kubernetes 1.28 with release 2.0.0"),
        ("package.json", '"tesk": ">=0.9.0"'),
        ("values.yaml", "tesk: ~0.10"),
        ("values.yaml", 'tesk_version: "^0.9.0"'),
        ("values.yaml", "tesk: <1.0"),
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
    status, rows = scan(clone, release="1.0.0", name="tesk")
    assert status == 0
    assert [r[0] for r in rows] == ["NONE"]


@pytest.mark.parametrize(
    ("text", "line_no", "version"),
    [
        ("TESK_VERSION=0.9.0\n", 1, "0.9.0"),
        ("tesk_version: 0.9.0\n", 1, "0.9.0"),
        ('tesk_tag: "v0.9.0"\n', 1, "0.9.0"),
        ("tesk_image: ghcr.io/example-org/tesk:0.9.0  # tesk 0.9.0\n", 1, "0.9.0"),
        ("TESK-VERSION = 0.9.0\n", 1, "0.9.0"),
        ("image:\n  tag: 0.9.0\n  repository: example-org/tesk\n", 2, "0.9.0"),
        ("- tag: 0.9.0\n  repository: example-org/tesk\n", 1, "0.9.0"),
        ("docker run example-org/tesk:0.9.0 --port 8080 1.2.3\n", 1, "0.9.0"),
        ("Pull tesk release 0.9.0 and other 1.0.0\n", 1, "0.9.0"),
        ("  repository: org/tesk\n  mirror: org/tesk\n  tag: 0.9.0\n", 3, "0.9.0"),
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
    status, rows = scan(clone, release="1.0.0", name="tesk")
    assert status == 1
    assert places(rows) == [("BLOCKING", f"deploy.yaml:{line_no}", version)]


@pytest.mark.parametrize(
    "text",
    [
        "images:\n  - repository: example-org/tesk\n  - repository: example-org/other\n"
        "    tag: 0.1.0\n",
        "a:\n  repository: example-org/tesk\nb:\n  tag: 0.1.0\n",
        "a:\n  repository: example-org/tesk\n\n  tag: 0.1.0\n",
        "b:\n  tag: 0.1.0\na:\n  repository: example-org/tesk\n",
        "  tag: 0.1.0\n  # org/tesk mirror\n  repository: org/tesk\n",
        "- name: x\n  repository: org/tesk\n",
        "a:\n  repository: org/tesk\n  b: 1\n  c: 2\n  d: 3\n  tag: 0.1.0\n",
    ],
)
def test_window_stops_at_block_ends(tmp_path: Path, text: str) -> None:
    """Keys of another list item, block or paragraph don't count as the product's pin.

    Args:
        tmp_path: pytest's temporary directory.
        text: The file's text.
    """
    clone = write(tmp_path / "c", {"values.yaml": text})
    _, rows = scan(clone, release="1.0.0", name="tesk")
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


def test_repos_lists_docs_repositories_and_scratch(tmp_path: Path) -> None:
    """The repos subcommand prints the overlay's docs repositories and a fresh scratch path."""
    overlay = write(
        tmp_path / "overlay",
        {"orgs/example-org/docs-repos.txt": "# docs\n\nexample-org/docs  # main\nexample-org/ops"},
    )
    lines: list[str] = []
    env = {"LLOPING_LLAMA_OVERLAY": str(overlay), "AGENT_CLONES": str(tmp_path / "clones")}
    status = pinned_docs.main(
        ["repos", "example-org", "--for", "example-service", "--release", "v0.7.0"],
        out=lines.append,
        environ=env,
    )
    assert status == 0
    search = (
        'gh api "search/issues?q=repo:{}+is:open+example-service+0.7.0" --jq ".items[].html_url"'
    )
    assert lines[:2] == [
        "REPO\texample-org/docs\t" + search.format("example-org/docs"),
        "REPO\texample-org/ops\t" + search.format("example-org/ops"),
    ]
    kind, scratch = lines[2].split("\t")
    assert kind == "SCRATCH"
    assert scratch.startswith(str(tmp_path / "clones" / "example-service-pinned-"))
    assert not Path(scratch).exists()


def test_repos_scratch_defaults_to_agent_clones(tmp_path: Path) -> None:
    """Without AGENT_CLONES, the scratch path lies under ~/Work/agent-clones."""
    overlay = write(tmp_path / "o", {"orgs/example-org/docs-repos.txt": "example-org/docs\n"})
    lines: list[str] = []
    env = {"LLOPING_LLAMA_OVERLAY": str(overlay), "HOME": str(tmp_path / "home")}
    pinned_docs.main(
        ["repos", "example-org", "--for", "x", "--release", "1.0.0"], out=lines.append, environ=env
    )
    assert lines[-1].startswith(f"SCRATCH\t{tmp_path / 'home' / 'Work' / 'agent-clones'}/x-pinned-")


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({}, "LLOPING_LLAMA_OVERLAY is not set"),
        ({"LLOPING_LLAMA_OVERLAY": "/nonexistent"}, "no docs-repos.txt"),
    ],
)
def test_repos_not_checked(env: dict[str, str], reason: str) -> None:
    """Without the overlay's list, repos says the check didn't run, with exit 1.

    Args:
        env: The environment.
        reason: Text the reason must contain.
    """
    lines: list[str] = []
    status = pinned_docs.main(
        ["repos", "example-org", "--for", "x", "--release", "1.0.0"], out=lines.append, environ=env
    )
    assert status == 1
    assert len(lines) == 1
    assert lines[0].startswith("NOT CHECKED\t")
    assert reason in lines[0]


@pytest.mark.parametrize(
    ("repo", "product"),
    [
        ("example-org/merge-docs", "example-service"),
        ("example-org/docs", "webhooks"),
        ("example-org/Delete-me", "example-service"),
        ("example-org/secrets", "example-service"),
        ("example-org/docs", "environments-api"),
    ],
)
def test_repos_skips_searches_a_deny_rule_would_block(
    tmp_path: Path, repo: str, product: str
) -> None:
    """A repository or product name with a word that gh api's deny rules match isn't searched.

    Args:
        tmp_path: pytest's temporary directory.
        repo: The docs repository.
        product: The product name.
    """
    overlay = write(
        tmp_path / "o", {"orgs/example-org/docs-repos.txt": f"{repo}\nexample-org/ok\n"}
    )
    lines: list[str] = []
    env = {"LLOPING_LLAMA_OVERLAY": str(overlay), "AGENT_CLONES": str(tmp_path)}
    status = pinned_docs.main(
        ["repos", "example-org", "--for", product, "--release", "1.0.0"],
        out=lines.append,
        environ=env,
    )
    assert status == 0
    assert lines[0] == f"NOT CHECKED\t{repo}\tname triggers a deny rule of gh api"
    assert lines[1].startswith(
        "NOT CHECKED\texample-org/ok" if product != "example-service" else "REPO\texample-org/ok"
    )


def test_procedure_prints_the_reference() -> None:
    """The procedure subcommand prints the shared procedure that the reviewers follow."""
    status, lines = run("procedure")
    assert status == 0
    text = "\n".join(lines)
    assert "pinned-docs repos" in text
    assert "search/issues" in text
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
