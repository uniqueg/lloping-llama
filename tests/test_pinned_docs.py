"""Tests of the pinned-docs helper (``lib/pinned_docs.py``, run as ``bin/pinned-docs``).

The tests scan fixture directories under ``tmp_path``; no test calls gh, git or the network.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import pinned_docs

ROOT = Path(__file__).resolve().parent.parent
WRAPPER = ROOT / "bin" / "pinned-docs"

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
    return root


def scan(docs: Path, *extra: str) -> tuple[int, list[list[str]]]:
    """Run the helper's main function on the docs fixture for release 0.7.0.

    Args:
        docs: The docs clone.
        *extra: Further command-line arguments.

    Returns:
        The exit status and the output lines, split at tabs.
    """
    lines: list[str] = []
    status = pinned_docs.main(
        [
            "--release",
            "0.7.0",
            "--name",
            "example-service",
            *extra,
            f"example-org/docs={docs}",
        ],
        out=lines.append,
    )
    return status, [line.split("\t") for line in lines]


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
    others = sorted((r[0], r[2], r[3]) for r in rows if r[0] != "BLOCKING")
    assert others == [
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
    assert all(url in r[4] for r in tracked)


def test_no_pins(tmp_path: Path) -> None:
    """A clone without pins prints a single note and passes."""
    lines: list[str] = []
    clone = write(tmp_path / "c", {"README.md": "Nothing here.\n"})
    status = pinned_docs.main(
        ["--release", "1.0.0", "--name", "example-service", f"example-org/c={clone}"],
        out=lines.append,
    )
    assert status == 0
    assert lines == ["NONE\texample-org/c\t-\t-\tno pinned version of the product found"]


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
        ["--release", "not-a-version", "--name", "x", "o/r=."],
        ["--release", "1.0.0", "--name", "x", "no-equals-sign"],
        ["--release", "1.0.0", "--name", "x", "--tracked", "o/r", "o/r=."],
        ["--release", "1.0.0", "--name", "x", "o/r=/nonexistent/path"],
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


def test_wrapper_runs_the_module(docs: Path) -> None:
    """The bin/ wrapper runs the module and passes the exit status on."""
    result = subprocess.run(
        [
            "bash",
            str(WRAPPER),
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
        ["--release", "0.7.0", "--name", "example-service", f"example-org/docs={docs}"]
    )
    assert status == 1
    assert "BLOCKING" in capsys.readouterr().out
