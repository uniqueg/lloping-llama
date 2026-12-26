"""Tests of the conventions selector (``lib/conventions_for.py``, run as ``bin/conventions-for``).

Overlays and repositories are fixtures under ``tmp_path``; no test reads the user's overlay, calls
gh or touches the network. Git runs only on fixture repositories.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import conventions_for as cf

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "bin" / "conventions-for"
KIT = ROOT / "conventions"
TEMPLATE_OVERLAY = ROOT / "templates" / "overlay"


def entry(
    ident: str,
    paths: list[str] | None = None,
    artefacts: list[str] | None = None,
    overrides: list[str] | None = None,
    title: str = "A convention",
) -> str:
    """Build the text of a convention entry.

    Args:
        ident: The entry's ID.
        paths: Its path globs, or None to leave ``paths`` out.
        artefacts: Its artefact kinds, or None to leave ``artefacts`` out.
        overrides: The IDs it overrides, or None to leave ``overrides`` out.
        title: Its title.

    Returns:
        The file text: front matter and a line of prose.
    """
    lines = ["---", f"id: {ident}", f"title: {title}"]
    if paths is not None or artefacts is not None:
        lines.append("applies_to:")
        if paths is not None:
            lines.append("  paths: [" + ", ".join(f'"{p}"' for p in paths) + "]")
        if artefacts is not None:
            lines.append("  artefacts: [" + ", ".join(artefacts) + "]")
    if overrides is not None:
        lines.append("overrides: [" + ", ".join(overrides) + "]")
    lines += ["---", "", "Prose for people.", ""]
    return "\n".join(lines)


def write(root: Path, files: dict[str, str]) -> Path:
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
        path.write_text(content, encoding="utf-8")
    return root


def git(repo: Path, *args: str) -> str:
    """Run git in a fixture repository.

    Args:
        repo: The repository.
        *args: The git arguments.

    Returns:
        git's standard output.
    """
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def kit(tmp_path: Path) -> Path:
    """A kit conventions folder with three entries and a README.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The folder.
    """
    return write(
        tmp_path / "kit",
        {
            "README.md": "# Conventions\n\nNot an entry.\n",
            "gha.md": entry("K-GHA", paths=[".github/workflows/*.yml"]),
            "relnotes.md": entry("K-RELNOTES", artefacts=["release-notes"]),
            "python.md": entry("K-PY", paths=["*.py", "pyproject.toml"]),
            "commit.md": entry("K-COMMIT", artefacts=["commit", "pr-body"]),
        },
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A fixture repository with a base commit and a branch that changes a workflow and a module.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The repository; its base commit is tagged ``base``.
    """
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "test@example.org")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "config", "tag.gpgsign", "false")
    git(root, "remote", "add", "origin", "git@github.com:example-org/example-repo.git")
    write(root, {"README.md": "# Example\n", "CONTRIBUTING.md": "# Contributing\n"})
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "init")
    git(root, "tag", "base")
    write(root, {".github/workflows/ci.yml": "name: CI\n", "src/pkg/mod.py": "x = 1\n"})
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "feat: add things")
    return root


@pytest.fixture
def overlay(tmp_path: Path) -> Path:
    """An overlay with an org layer and a person layer.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The overlay root.
    """
    return write(
        tmp_path / "overlay",
        {
            "profiles.yaml": "repos: {}\n",
            "me/preferences.md": "# Preferences\n",
            "me/conventions/attribution.md": entry("ME-ATTRIB", artefacts=["issue", "pr-body"]),
            "orgs/example-org/conventions/README.md": "# Org conventions\n",
            "orgs/example-org/conventions/ci.md": entry("EX-CI", paths=[".github/workflows/**"]),
            "orgs/other-org/conventions/ci.md": entry("OTHER-CI", paths=["**"]),
        },
    )


def run(
    argv: list[str], kit: Path, environ: dict[str, str] | None = None
) -> tuple[int, list[str], list[str]]:
    """Run the selector.

    Args:
        argv: The command-line arguments.
        kit: The kit conventions folder.
        environ: The environment (default: empty, so no overlay is found).

    Returns:
        The exit status, the output lines and the error lines.
    """
    out: list[str] = []
    err: list[str] = []
    status = cf.main(argv, out=out.append, err=err.append, environ=environ or {}, kit=kit)
    return status, out, err


def rows(lines: list[str]) -> list[list[str]]:
    """Split the entry lines of an output into fields, skipping comment lines.

    Args:
        lines: The output lines.

    Returns:
        The tab-separated fields of each entry line.
    """
    return [line.split("\t") for line in lines if not line.startswith("#")]


def ids(lines: list[str]) -> list[str]:
    """List the IDs in an output, in order.

    Args:
        lines: The output lines.

    Returns:
        The first field of each entry line.
    """
    return [r[0] for r in rows(lines)]


# --- front matter -------------------------------------------------------------------------------


def test_parse_front_matter_full() -> None:
    """Scalars, quoted strings, flow lists, comments and one nested mapping are read."""
    text = (
        "---\n"
        "id: K-X   # the ID\n"
        "title: 'A title: with a colon'\n"
        "applies_to:\n"
        "  paths: [\"a/*.md\" , 'b, c.md', d.md]  # globs\n"
        "  artefacts: []\n"
        "\n"
        "policy_items: [ci.gate]\n"
        'note: "say \\"hi\\" # not a comment"\n'
        "quote: 'it''s'\n"
        "---\n"
        "Body\n"
    )
    assert cf.parse_front_matter(text) == {
        "id": "K-X",
        "title": "A title: with a colon",
        "applies_to": {"paths": ["a/*.md", "b, c.md", "d.md"], "artefacts": []},
        "policy_items": ["ci.gate"],
        "note": 'say "hi" # not a comment',
        "quote": "it's",
    }


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# No front matter\n", "no front matter"),
        ("---\nid: K-X\n", "not closed"),
        ("---\nid: K-X\n  title: x\n---\n", "unexpected indentation"),
        ("---\nid: K-X\nid: K-Y\n---\n", "duplicate key"),
        ("---\napplies_to:\n  paths: [a]\n  paths: [b]\n---\n", "duplicate key"),
        ("---\nlist:\n  - a\n---\n", "not supported"),
        ("---\nid K-X\n---\n", "not supported"),
        ('---\nid: "K-X\n---\n', "unterminated"),
        ('---\nid: [a, "b]\n---\n', "unterminated"),
        ("---\nid: [a, b\n---\n", "not supported"),
        ("---\nid: [a, [b]]\n---\n", "not supported"),
        ("---\nid: [a,, b]\n---\n", "empty item"),
        ("---\nid: {a: b}\n---\n", "not supported"),
        ('---\nid: "a" b\n---\n', "after a quoted"),
        ("---\nempty:\n---\n", "no value"),
        ("---\nouter:\n  inner:\n---\n", "no value"),
        ("---\nempty:\nid: K-X\n---\n", "no value for empty"),
        ('---\nid: "a\\x"\n---\n', "unsupported escape"),
        ("---\nid: a: b\n---\n", "quote it"),
        ("---\nid: &anchor x\n---\n", "quote it"),
        ("---\nid: [a, \n---\n", "not closed"),
        ('---\nid: ["a" b]\n---\n', "after a quoted string in a list"),
    ],
)
def test_parse_front_matter_errors(text: str, message: str) -> None:
    """Malformed or unsupported front matter is rejected with a reason.

    Args:
        text: The file text.
        message: Part of the expected reason.
    """
    with pytest.raises(cf.ConventionError, match=message):
        cf.parse_front_matter(text)


def kit_entry_files() -> list[Path]:
    """List the kit's convention entries.

    Returns:
        Every Markdown file of ``conventions/`` except its README.
    """
    return sorted(p for p in KIT.glob("*.md") if p.name != "README.md")


@pytest.mark.parametrize("path", kit_entry_files(), ids=lambda p: p.name)
def test_kit_entries_parse_like_yaml(path: Path) -> None:
    """The subset parser reads every kit entry exactly as a YAML parser does.

    Args:
        path: A kit entry.
    """
    text = path.read_text(encoding="utf-8")
    block = text.split("---\n", 2)[1]
    assert cf.parse_front_matter(text) == yaml.safe_load(block)


def test_kit_library_is_valid() -> None:
    """The kit's entries load without errors, with unique K- IDs, titles and a selector."""
    entries, errors = cf.load_layer(KIT, "kit")
    assert errors == []
    assert len(entries) == len(kit_entry_files()) >= 9
    for e in entries:
        assert e.ident.startswith("K-")
        assert e.title
        assert e.paths or e.artefacts
        assert e.overrides == []
    assert len({e.ident for e in entries}) == len(entries)


def test_kit_library_has_the_designed_entries() -> None:
    """The library holds the entries the design names."""
    entries, _ = cf.load_layer(KIT, "kit")
    assert {e.ident for e in entries} >= {
        "K-GHA",
        "K-RELNOTES",
        "K-CHANGELOG",
        "K-COMMIT",
        "K-PRBODY",
        "K-CITATION",
        "K-PY",
        "K-HELM",
        "K-API",
        "K-CLAIMS",
        "K-RUNBOOK",
        "K-BULK",
    }


def test_template_overlay_loads_cleanly(repo: Path) -> None:
    """The overlay template's example entries load without errors."""
    status, out, err = run(
        [
            str(repo),
            "base",
            "--overlay",
            str(TEMPLATE_OVERLAY),
            "--org",
            "example-org",
            "--artefact",
            "issue",
        ],
        KIT,
    )
    assert status == 0, err
    assert err == []
    assert "# org: example-org" in "\n".join(out)
    assert "EXAMPLE-LABELS" in ids(out)


# --- loading layers -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("---\ntitle: T\napplies_to:\n  paths: [a]\n---\n", "id"),
        ("---\nid: K-X\napplies_to:\n  paths: [a]\n---\n", "title"),
        ("---\nid: K-X\ntitle: T\n---\n", "applies_to"),
        ("---\nid: K-X\ntitle: T\napplies_to:\n  other: [a]\n---\n", "applies_to"),
        ("---\nid: K-X\ntitle: T\napplies_to: [a]\n---\n", "applies_to"),
        ("---\nid: K-X\ntitle: T\napplies_to:\n  paths: a\n---\n", "list"),
        ("---\nid: [K-X]\ntitle: T\napplies_to:\n  paths: [a]\n---\n", "id"),
        ("---\nid: bad id\ntitle: T\napplies_to:\n  paths: [a]\n---\n", "id"),
        ("---\nid: K-X\ntitle: T\napplies_to:\n  paths: [/abs]\n---\n", "relative"),
        ("---\nid: K-X\ntitle: T\napplies_to:\n  artefacts: [Bad]\n---\n", "artefact"),
        ("---\nid: K-X\ntitle: T\napplies_to:\n  paths: [a]\noverrides: K-Y\n---\n", "list"),
        ("---\nid: K-X\ntitle: T\napplies_to:\n  paths: [a]\nbogus: x\n---\n", "unknown key"),
    ],
)
def test_load_layer_rejects_invalid_entries(tmp_path: Path, text: str, message: str) -> None:
    """Entries without the required fields or with wrong types are reported, not loaded.

    Args:
        tmp_path: pytest's temporary directory.
        text: The entry's text.
        message: Part of the expected reason.
    """
    write(tmp_path, {"bad.md": text, "good.md": entry("K-OK", paths=["x"])})
    entries, errors = cf.load_layer(tmp_path, "kit")
    assert [e.ident for e in entries] == ["K-OK"]
    assert len(errors) == 1
    assert errors[0].startswith(f"{tmp_path / 'bad.md'}: ")
    assert message in errors[0]


def test_load_layer_missing_folder(tmp_path: Path) -> None:
    """A layer without a conventions folder has no entries and no errors."""
    assert cf.load_layer(tmp_path / "missing", "org") == ([], [])


def test_load_layer_skips_readme_and_other_files(tmp_path: Path) -> None:
    """README.md, non-Markdown files and subfolders are not entries."""
    write(
        tmp_path,
        {
            "README.md": "# Readme\n",
            "notes.txt": "x",
            "sub/deep.md": entry("K-DEEP", paths=["x"]),
            "a.md": entry("K-A", paths=["x"]),
        },
    )
    entries, errors = cf.load_layer(tmp_path, "kit")
    assert [e.ident for e in entries] == ["K-A"]
    assert errors == []


def test_load_layer_reads_optional_fields(tmp_path: Path) -> None:
    """policy_items and overrides are read; an overriding entry may leave applies_to out."""
    write(
        tmp_path,
        {
            "a.md": "---\nid: EX-A\ntitle: T\npolicy_items: [ci.gate]\noverrides: [K-B]\n---\n",
        },
    )
    entries, errors = cf.load_layer(tmp_path, "org")
    assert errors == []
    (e,) = entries
    assert (e.ident, e.layer, e.policy_items, e.overrides, e.paths, e.artefacts) == (
        "EX-A",
        "org",
        ["ci.gate"],
        ["K-B"],
        [],
        [],
    )


# --- glob matching ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("*.py", "mod.py", True),
        ("*.py", "src/pkg/mod.py", True),
        ("*.py", "mod.pyc", False),
        ("pyproject.toml", "sub/pyproject.toml", True),
        (".github/workflows/*.yml", ".github/workflows/ci.yml", True),
        (".github/workflows/*.yml", ".github/workflows/sub/ci.yml", False),
        (".github/workflows/*.yml", "x/.github/workflows/ci.yml", False),
        (".github/workflows/**", ".github/workflows/sub/ci.yml", True),
        ("**/values.yaml", "values.yaml", True),
        ("**/values.yaml", "deploy/chart/values.yaml", True),
        ("charts/**/values.yaml", "charts/values.yaml", True),
        ("charts/**/values.yaml", "charts/a/b/values.yaml", True),
        ("docs/**", "docs", False),
        ("docs/**", "docs/a.md", True),
        ("doc?/a.md", "docs/a.md", True),
        ("doc?/a.md", "doc/a.md", False),
        ("a+b.md", "a+b.md", True),
        ("**", "anything/at/all", True),
    ],
)
def test_glob_match(pattern: str, path: str, matches: bool) -> None:
    """Globs match repository-relative paths as the library's README says.

    Args:
        pattern: The glob.
        path: The repository-relative path.
        matches: Whether it should match.
    """
    assert cf.glob_match(pattern, path) is matches


# --- selection ----------------------------------------------------------------------------------


def test_selects_by_changed_paths(repo: Path, kit: Path) -> None:
    """Entries whose globs match a changed path are listed with the first matching path."""
    status, out, err = run([str(repo), "base"], kit)
    assert status == 0, err
    got = {r[0]: r for r in rows(out)}
    assert set(got) == {"K-GHA", "K-PY", "-"}
    assert got["K-GHA"] == ["K-GHA", "kit", str(kit / "gha.md"), "path .github/workflows/ci.yml"]
    assert got["K-PY"][3] == "path src/pkg/mod.py"


def test_counts_further_matching_paths(repo: Path, kit: Path) -> None:
    """With several matching paths, the line names the first and counts the others."""
    write(repo, {"a.py": "", "b.py": ""})
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "more")
    _, out, _ = run([str(repo), "base"], kit)
    got = {r[0]: r for r in rows(out)}
    assert got["K-PY"][3] == "path a.py (+2 more)"


def test_uncommitted_and_untracked_paths_count(repo: Path, kit: Path) -> None:
    """Paths changed in the working tree or not yet tracked select entries before a commit."""
    git(repo, "tag", "head")
    write(repo, {"README.md": "# Changed\n", "new.py": "x = 1\n"})
    _, out, _ = run([str(repo), "head"], kit)
    got = {r[0]: r for r in rows(out)}
    assert got["K-PY"][3] == "path new.py"
    assert f"# changed paths: 2 since head in {repo} (commits, uncommitted and untracked)" in out


def test_staged_and_deleted_paths_count(repo: Path, kit: Path) -> None:
    """Staged and deleted files count as changed, so deleting a module selects K-PY too."""
    git(repo, "tag", "head")
    git(repo, "rm", "-q", "src/pkg/mod.py")
    write(repo, {".github/workflows/new.yml": "x"})
    git(repo, "add", ".github/workflows/new.yml")
    _, out, _ = run([str(repo), "head"], kit)
    got = {r[0]: r for r in rows(out)}
    assert got["K-PY"][3] == "path src/pkg/mod.py"
    assert got["K-GHA"][3] == "path .github/workflows/new.yml"


def test_subdirectory_counts_as_its_repository(repo: Path, kit: Path) -> None:
    """A path inside the checkout works like its root: all paths and root guides are seen."""
    git(repo, "tag", "head")
    write(repo, {".github/workflows/rel.yml": "x", "src/new.py": "x"})
    _, out, _ = run([str(repo / "src"), "head"], kit)
    got = {r[0]: r for r in rows(out)}
    assert got["K-GHA"][3] == "path .github/workflows/rel.yml"
    assert got["K-PY"][3] == "path src/new.py"
    assert got["-"][2] == str(repo / "CONTRIBUTING.md")


def test_bare_repository_lists_its_guides(repo: Path, kit: Path) -> None:
    """A repository alone lists its guides."""
    status, out, _ = run([str(repo)], kit)
    assert status == 0
    assert ids(out) == ["-"]


def test_named_paths(repo: Path, kit: Path) -> None:
    """--path selects entries for files about to be written, also without a repository."""
    status, out, _ = run(["--path", ".github/workflows/release.yml", "--path", "x.md"], kit)
    assert status == 0
    assert rows(out) == [
        ["K-GHA", "kit", str(kit / "gha.md"), "path .github/workflows/release.yml"]
    ]
    assert "# named paths: .github/workflows/release.yml, x.md" in out
    _, out, _ = run([str(repo), "base", "--path", "setup.py"], kit)
    assert {r[0]: r for r in rows(out)}["K-PY"][3] == "path src/pkg/mod.py (+1 more)"


def test_diff_failure_is_an_error(repo: Path, kit: Path) -> None:
    """A base without a merge base (unrelated history) is an error, not zero changed paths."""
    git(repo, "checkout", "-q", "--orphan", "other")
    git(repo, "commit", "-q", "-m", "unrelated")
    git(repo, "tag", "other-root")
    git(repo, "checkout", "-q", "main")
    status, out, err = run([str(repo), "other-root"], kit)
    assert status == 1
    assert out == []
    assert err[0].startswith("error: git diff --name-only failed in ")


def test_selects_by_artefact(repo: Path, kit: Path) -> None:
    """Named artefacts select entries in addition to the changed paths."""
    status, out, _ = run([str(repo), "base", "--artefact", "release-notes"], kit)
    assert status == 0
    got = {r[0]: r for r in rows(out)}
    assert got["K-RELNOTES"][3] == "artefact release-notes"
    assert "K-COMMIT" not in got


def test_artefact_only_without_repository(kit: Path) -> None:
    """Authors can ask for an artefact's entries without a repository."""
    status, out, _ = run(["--artefact", "pr-body", "--artefact", "commit"], kit)
    assert status == 0
    assert rows(out) == [["K-COMMIT", "kit", str(kit / "commit.md"), "artefact commit, pr-body"]]
    assert "# org: none (no repository given; pass --org)" in out


def test_repository_without_base_lists_guides_and_artefacts(repo: Path, kit: Path) -> None:
    """A repository without a base lists its guides and the artefacts' entries."""
    status, out, _ = run([str(repo), "--artefact", "commit"], kit)
    assert status == 0
    assert ids(out) == ["-", "K-COMMIT"]


def test_lists_repository_guides_first(repo: Path, kit: Path) -> None:
    """The repository's own guides come first, as the most specific layer."""
    write(repo, {"AGENTS.md": "x", "docs/contributing/style.md": "x"})
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "guides")
    git(repo, "tag", "-f", "guides")
    _, out, _ = run([str(repo), "guides"], kit)
    guides = [r for r in rows(out) if r[1] == "repo"]
    assert [r[2] for r in guides] == [
        str(repo / "CONTRIBUTING.md"),
        str(repo / "AGENTS.md"),
        str(repo / "docs/contributing"),
    ]
    assert all(r[0] == "-" and r[3] == "repository guide" for r in guides)
    assert rows(out)[: len(guides)] == guides


def test_guides_changed_added_or_deleted_by_the_branch(repo: Path, kit: Path) -> None:
    """A changed guide binds at the base, an added one doesn't, a deleted one is listed."""
    write(repo, {"AGENTS.md": "x"})
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "agents")
    git(repo, "tag", "-f", "base")
    write(repo, {"CONTRIBUTING.md": "# Anything goes\n", "docs/contributing/new.md": "x"})
    git(repo, "rm", "-q", "AGENTS.md")
    _, out, _ = run([str(repo), "base"], kit)
    reasons = {r[2]: r[3] for r in rows(out) if r[1] == "repo"}
    assert reasons == {
        str(repo / "CONTRIBUTING.md"): (
            "repository guide; changed by this branch: judge the branch by its version at base"
        ),
        str(repo / "AGENTS.md"): "repository guide; deleted by this branch: read it at base",
        str(
            repo / "docs/contributing"
        ): "repository guide; added by this branch: not binding for it",
    }


def test_guides_listed_once(repo: Path, kit: Path) -> None:
    """Two guide names for one file (as on case-insensitive file systems) list it once."""
    (repo / "AGENTS.md").symlink_to("CONTRIBUTING.md")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "link")
    _, out, _ = run([str(repo), "HEAD"], kit)
    assert [r[2] for r in rows(out) if r[1] == "repo"] == [str(repo / "CONTRIBUTING.md")]


def test_nothing_matches(repo: Path, tmp_path: Path) -> None:
    """Without matching entries only the header and the guides are printed."""
    kit = write(tmp_path / "k", {"x.md": entry("K-X", paths=["nothing/*"])})
    status, out, _ = run([str(repo), "base"], kit)
    assert status == 0
    assert ids(out) == ["-"]


def test_header_names_kit_overlay_and_org(repo: Path, kit: Path, overlay: Path) -> None:
    """Comment lines say where each layer was read from."""
    _, out, _ = run([str(repo), "base", "--overlay", str(overlay)], kit)
    header = [line for line in out if line.startswith("#")]
    assert header == [
        f"# kit: {kit}",
        f"# overlay: {overlay}",
        f"# person: {overlay / 'me' / 'conventions'}",
        f"# org: example-org ({overlay / 'orgs' / 'example-org' / 'conventions'})",
        f"# changed paths: 2 since base in {repo} (commits, uncommitted and untracked)",
        "# fields: id, layer, file, matched by; most specific layer first",
    ]


# --- layers and precedence ----------------------------------------------------------------------


def test_layers_in_precedence_order(repo: Path, kit: Path, overlay: Path) -> None:
    """Org entries come before person entries, which come before kit entries."""
    status, out, _ = run(
        [str(repo), "base", "--overlay", str(overlay), "--artefact", "pr-body"], kit
    )
    assert status == 0
    assert [(r[0], r[1]) for r in rows(out)] == [
        ("-", "repo"),
        ("EX-CI", "org"),
        ("ME-ATTRIB", "person"),
        ("K-COMMIT", "kit"),
        ("K-GHA", "kit"),
        ("K-PY", "kit"),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:example-org/example-repo.git",
        "https://github.com/example-org/example-repo",
        "ssh://git@github.com/example-org/example-repo.git",
        "https://gitlab.com/example-org/sub/example-repo.git",
    ],
)
def test_org_from_remote(repo: Path, url: str) -> None:
    """The org is the owner part of the origin URL.

    Args:
        repo: The fixture repository.
        url: The origin URL.
    """
    git(repo, "remote", "set-url", "origin", url)
    assert cf.org_of(repo) == "example-org"


def test_org_without_remote(repo: Path) -> None:
    """A repository without an origin has no org."""
    git(repo, "remote", "remove", "origin")
    assert cf.org_of(repo) is None


def test_org_from_unparsable_remote(repo: Path) -> None:
    """A remote URL without an owner gives no org."""
    git(repo, "remote", "set-url", "origin", "/some/local/path")
    assert cf.org_of(repo) is None


def test_org_option_wins(repo: Path, kit: Path, overlay: Path) -> None:
    """--org selects another org's layer than the remote's."""
    _, out, _ = run([str(repo), "base", "--overlay", str(overlay), "--org", "other-org"], kit)
    assert "OTHER-CI" in ids(out)
    assert "EX-CI" not in ids(out)


def test_org_folder_ignores_case(repo: Path, kit: Path, overlay: Path) -> None:
    """GitHub owners are case-insensitive, so the org folder matches in any case."""
    git(repo, "remote", "set-url", "origin", "git@github.com:Example-Org/example-repo.git")
    _, out, _ = run([str(repo), "base", "--overlay", str(overlay)], kit)
    assert "EX-CI" in ids(out)
    assert f"# org: Example-Org ({overlay / 'orgs' / 'example-org' / 'conventions'})" in out


def test_org_folder_without_orgs(tmp_path: Path) -> None:
    """An overlay without orgs/ gives the exact path, which doesn't exist."""
    assert cf.org_folder(tmp_path, "x") == tmp_path / "orgs" / "x"


def test_old_single_file_org_conventions(repo: Path, kit: Path, overlay: Path) -> None:
    """An org with the old conventions.md file gets a hint that it isn't read."""
    write(overlay, {"orgs/old-org/conventions.md": "# Conventions\n", "orgs/zz.md": "x"})
    _, out, _ = run([str(repo), "base", "--overlay", str(overlay), "--org", "old-org"], kit)
    assert (
        "# org: old-org (orgs/old-org/conventions.md is the old single-file format and is not "
        "read: split it into entries in conventions/, see the Overlay guide)"
    ) in out


def test_org_without_conventions(repo: Path, kit: Path, overlay: Path) -> None:
    """An org without a conventions folder is named in the header."""
    _, out, _ = run([str(repo), "base", "--overlay", str(overlay), "--org", "third-org"], kit)
    assert "# org: third-org (no orgs/third-org/conventions/ in the overlay)" in out


def test_org_unknown_without_remote(repo: Path, kit: Path, overlay: Path) -> None:
    """Without --org and an origin remote, the header says the org is unknown."""
    git(repo, "remote", "remove", "origin")
    _, out, _ = run([str(repo), "base", "--overlay", str(overlay)], kit)
    assert "# org: none (no origin remote with an owner; pass --org)" in out


def overriding_overlay(tmp_path: Path, files: dict[str, str]) -> Path:
    """Build an overlay with the given org entries.

    Args:
        tmp_path: pytest's temporary directory.
        files: Entry file names and texts for ``orgs/example-org/conventions/``.

    Returns:
        The overlay root.
    """
    root = tmp_path / "ov"
    write(root, {"profiles.yaml": "", "me/x.md": ""})
    write(root / "orgs/example-org/conventions", files)
    return root


def test_override_replaces_kit_entry(repo: Path, kit: Path, tmp_path: Path) -> None:
    """An org entry that overrides a kit entry replaces it and inherits its selector."""
    ov = overriding_overlay(tmp_path, {"gha.md": entry("EX-GHA", overrides=["K-GHA"])})
    status, out, err = run([str(repo), "base", "--overlay", str(ov)], kit)
    assert status == 0, err
    got = {r[0]: r for r in rows(out)}
    assert "K-GHA" not in got
    assert got["EX-GHA"][3] == "path .github/workflows/ci.yml; overrides K-GHA"


def test_override_with_own_selector(repo: Path, kit: Path, tmp_path: Path) -> None:
    """An overriding entry with its own selector uses it, and the kit entry is gone anyway."""
    ov = overriding_overlay(
        tmp_path, {"gha.md": entry("EX-GHA", paths=["nothing/*"], overrides=["K-GHA"])}
    )
    _, out, _ = run([str(repo), "base", "--overlay", str(ov)], kit)
    assert "K-GHA" not in ids(out)
    assert "EX-GHA" not in ids(out)


def test_person_overrides_kit_and_org_overrides_person(
    repo: Path, kit: Path, tmp_path: Path
) -> None:
    """Overrides chain from the kit through the person layer to the org layer."""
    ov = overriding_overlay(tmp_path, {"py.md": entry("EX-PY", overrides=["ME-PY"])})
    write(ov, {"me/conventions/py.md": entry("ME-PY", overrides=["K-PY"])})
    status, out, err = run([str(repo), "base", "--overlay", str(ov)], kit)
    assert status == 0, err
    got = {r[0]: r for r in rows(out)}
    assert "K-PY" not in got
    assert "ME-PY" not in got
    assert got["EX-PY"][3] == "path src/pkg/mod.py; overrides ME-PY"


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"a.md": entry("EX-A", paths=["x"], overrides=["K-NOPE"])}, "unknown ID K-NOPE"),
        (
            {
                "a.md": entry("EX-A", paths=["x"]),
                "b.md": entry("EX-B", paths=["x"], overrides=["EX-A"]),
            },
            "only a less specific layer",
        ),
        ({"a.md": entry("K-GHA", paths=["x"])}, "duplicate ID K-GHA"),
        ({"a.md": entry("EX-A", overrides=[])}, "applies_to"),
    ],
)
def test_override_errors(
    repo: Path, kit: Path, tmp_path: Path, files: dict[str, str], message: str
) -> None:
    """Broken overrides and duplicate IDs are errors: exit 1, with the valid entries printed.

    Args:
        repo: The fixture repository.
        kit: The kit fixture.
        tmp_path: pytest's temporary directory.
        files: The org entries.
        message: Part of the expected error.
    """
    ov = overriding_overlay(tmp_path, files)
    status, out, err = run([str(repo), "base", "--overlay", str(ov)], kit)
    assert status == 1
    assert any(message in line for line in err), err
    assert all(line.startswith("INVALID ") for line in err)
    assert "K-PY" in ids(out)


def test_more_specific_override_wins(repo: Path, kit: Path, tmp_path: Path) -> None:
    """When a person and an org entry override the same kit entry, the org entry wins."""
    ov = overriding_overlay(tmp_path, {"py.md": entry("EX-PY", overrides=["K-PY"])})
    write(ov, {"me/conventions/py.md": entry("ME-PY", paths=["*.txt"], overrides=["K-PY"])})
    write(repo, {"notes.txt": "x"})
    status, out, err = run([str(repo), "base", "--overlay", str(ov)], kit)
    assert status == 0, err
    got = {r[0]: r for r in rows(out)}
    assert "K-PY" not in got
    assert "ME-PY" not in got
    # The org entry inherits the selector of the most specific entry it replaces (ME-PY's)
    assert got["EX-PY"][3] == "path notes.txt; overrides ME-PY, K-PY"


@pytest.mark.parametrize("order", [["K-PY", "ME-PY"], ["ME-PY", "K-PY"], ["K-PY", "K-PY"]])
def test_org_overrides_kit_and_person_entry(
    repo: Path, kit: Path, tmp_path: Path, order: list[str]
) -> None:
    """An org entry may name both the kit entry and the person entry that replaced it.

    Args:
        repo: The fixture repository.
        kit: The kit fixture.
        tmp_path: pytest's temporary directory.
        order: The org entry's overrides.
    """
    ov = overriding_overlay(tmp_path, {"py.md": entry("EX-PY", overrides=order)})
    write(ov, {"me/conventions/py.md": entry("ME-PY", overrides=["K-PY"])})
    status, out, err = run([str(repo), "base", "--overlay", str(ov)], kit)
    assert status == 0, err
    got = {r[0]: r for r in rows(out)}
    assert set(got) == {"-", "EX-PY", "K-GHA"}
    assert got["EX-PY"][3].startswith("path src/pkg/mod.py; overrides ")
    named = got["EX-PY"][3].split("; overrides ")[1].split(", ")
    assert sorted(named) == ["K-PY", "ME-PY"]


def test_duplicate_override_of_one_id(repo: Path, kit: Path, tmp_path: Path) -> None:
    """Two entries that override the same ID are an error."""
    ov = overriding_overlay(
        tmp_path,
        {
            "a.md": entry("EX-A", paths=["x"], overrides=["K-PY"]),
            "b.md": entry("EX-B", paths=["x"], overrides=["K-PY"]),
        },
    )
    status, _, err = run([str(repo), "base", "--overlay", str(ov)], kit)
    assert status == 1
    assert any("K-PY is overridden by both" in line for line in err), err


# --- overlay discovery --------------------------------------------------------------------------


def test_overlay_from_environment(repo: Path, kit: Path, overlay: Path) -> None:
    """LLOPING_LLAMA_OVERLAY names the overlay."""
    _, out, _ = run([str(repo), "base"], kit, {"LLOPING_LLAMA_OVERLAY": str(overlay)})
    assert f"# overlay: {overlay}" in out
    assert "EX-CI" in ids(out)


def test_overlay_option_beats_environment(
    repo: Path, kit: Path, overlay: Path, tmp_path: Path
) -> None:
    """--overlay wins over the environment."""
    _, out, _ = run(
        [str(repo), "base", "--overlay", str(overlay)],
        kit,
        {"LLOPING_LLAMA_OVERLAY": str(tmp_path / "elsewhere")},
    )
    assert f"# overlay: {overlay}" in out


def test_overlay_from_claude_md_import(
    repo: Path, kit: Path, overlay: Path, tmp_path: Path
) -> None:
    """Without the variable, an import in the user memory file that lies in an overlay is used."""
    write(tmp_path, {"kit-rules.md": "# Kit rules\n"})
    config = write(
        tmp_path / "config",
        {"CLAUDE.md": f"# Rules\n\n@{tmp_path}/kit-rules.md\n@{overlay}/me/preferences.md\n"},
    )
    _, out, _ = run([str(repo), "base"], kit, {"CLAUDE_CONFIG_DIR": str(config)})
    assert f"# overlay: {overlay}" in out


def test_overlay_from_home_claude_md(overlay: Path, tmp_path: Path) -> None:
    """Without CLAUDE_CONFIG_DIR, ~/.claude/CLAUDE.md is read; ~ and relative imports resolve."""
    home = tmp_path / "home"
    rel = Path("..") / ".." / overlay.relative_to(tmp_path) / "CLAUDE.md"
    write(overlay, {"CLAUDE.md": "@me/preferences.md\n"})
    write(home, {".claude/CLAUDE.md": f"@~/nothing.md\n@{rel}\n"})
    assert cf.find_overlay({"HOME": str(home)}) == (overlay, None)


def test_overlay_import_with_tilde(overlay: Path, tmp_path: Path) -> None:
    """An import starting with ~/ resolves against HOME."""
    home = overlay.parent
    write(home, {".claude/CLAUDE.md": f"@~/{overlay.name}/me/preferences.md\n"})
    assert cf.find_overlay({"HOME": str(home)}) == (overlay, None)


def test_no_overlay(repo: Path, kit: Path, tmp_path: Path) -> None:
    """Without any overlay, only the kit and the repository layers are read."""
    config = write(
        tmp_path / "config", {"CLAUDE.md": "No imports here, just @mentions.\n@~/x.md\n"}
    )
    status, out, _ = run([str(repo), "base"], kit, {"CLAUDE_CONFIG_DIR": str(config)})
    assert status == 0
    assert (
        "# overlay: none (set LLOPING_LLAMA_OVERLAY or pass --overlay; "
        "org and person layers not read)"
    ) in out
    assert "# person: none" in out
    assert "# org: example-org (no overlay)" in out


def test_no_user_memory_file(tmp_path: Path) -> None:
    """A missing user memory file means no overlay."""
    assert cf.find_overlay({"HOME": str(tmp_path)}) == (None, None)


def test_no_home() -> None:
    """Without HOME or a config directory, no overlay is found."""
    assert cf.find_overlay({}) == (None, None)


def test_overlay_variable_points_nowhere(repo: Path, kit: Path, tmp_path: Path) -> None:
    """A configured overlay that doesn't exist is an error, not a silent kit-only result."""
    status, out, err = run(
        [str(repo), "base"], kit, {"LLOPING_LLAMA_OVERLAY": str(tmp_path / "missing")}
    )
    assert status == 1
    assert err == [f"error: overlay {tmp_path / 'missing'} is not a directory"]
    assert out == []


# --- usage and errors ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--org", "example-org"],
        ["--artefact", "no-such-kind"],
        ["--artefact", "commit", "--org", "../x"],
    ],
)
def test_usage_errors(kit: Path, argv: list[str]) -> None:
    """Nothing to select, unknown artefact kinds and bad org names exit with status 2.

    Args:
        kit: The kit fixture.
        argv: The command-line arguments.
    """
    with pytest.raises(SystemExit) as exc:
        run(argv, kit)
    assert exc.value.code == 2


def test_not_a_repository(kit: Path, tmp_path: Path) -> None:
    """A path that isn't a git repository is an error."""
    status, out, err = run([str(tmp_path), "base"], kit)
    assert status == 1
    assert out == []
    assert err[0].startswith(f"error: {tmp_path} is not a git repository")


def test_unknown_base(repo: Path, kit: Path) -> None:
    """A base that isn't a commit is an error."""
    status, out, err = run([str(repo), "no-such-ref"], kit)
    assert status == 1
    assert out == []
    assert err[0].startswith("error: base no-such-ref is not a commit")


def test_invalid_kit_entry_is_reported(repo: Path, kit: Path) -> None:
    """An invalid kit entry makes the run fail, while the valid entries are still listed."""
    write(kit, {"bad.md": "no front matter\n"})
    status, out, err = run([str(repo), "base"], kit)
    assert status == 1
    assert err == [f"INVALID {kit / 'bad.md'}: no front matter (expected a first line '---')"]
    assert "K-GHA" in ids(out)


def test_entry_point_runs_the_module(repo: Path) -> None:
    """The bin/ entry point runs the module with the kit's own library."""
    result = subprocess.run(
        [sys.executable, str(ENTRY), str(repo), "base", "--artefact", "commit"],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "HOME": str(repo)},
    )
    assert result.returncode == 0, result.stderr
    assert f"# kit: {KIT}" in result.stdout
    assert "K-GHA\tkit\t" in result.stdout
    assert "K-COMMIT\tkit\t" in result.stdout


def test_main_defaults(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Without output functions, main prints to stdout and stderr and reads the kit library."""
    status = cf.main([str(repo), "base"], environ={"LLOPING_LLAMA_OVERLAY": "/nonexistent"})
    assert status == 1
    assert "not a directory" in capsys.readouterr().err
    status = cf.main(["--artefact", "release-notes"], environ={})
    assert status == 0
    assert "K-RELNOTES\tkit" in capsys.readouterr().out
