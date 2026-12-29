"""Random spellings of ``gh api`` calls that the gate must never let pass (#193).

Each test builds a call from a known method, endpoint or file, and writes it
in a random way: quoted, cut into variables, in groups and substitutions. The
gate's verdict must not depend on the spelling. A real bash runs some of them
with a stub ``gh`` as the only command (besides the readers), so that the
generator is known to build the call it means.
"""

from __future__ import annotations

import itertools
import json
import os
import random
import shutil
import subprocess
from pathlib import Path

import pytest

import profile_gate as pg

SEEDS = range(40)
CALLS_PER_SEED = 40
RUN_IN_BASH = 12
WRITES = [
    ("DELETE", "repos/you/r"),
    ("DELETE", "repos/you/r/issues/comments/1"),
    ("PATCH", "repos/you/r/hooks/1"),
    ("PUT", "repos/upstream-org/x/pulls/5/merge"),
    ("PUT", "repos/you/r/actions/secrets/T"),
    ("PATCH", "repos/upstream-org/x/git/refs/heads/main"),
    ("POST", "orgs/o/hooks"),
]
TEXT_OPTIONS = [
    ["-H", "Accept: x/y"],
    ["--header=A: b -X GET"],
    ["-f", "body=a -X GET b"],
    ["--raw-field=a=it is"],
    ["-fsha=a"],
    ["--jq", ".a | .b"],
    ["-i"],
    ["--paginate"],
]
# Fields with a substitution: the argument that gh gets, and how to write it
SUBSTITUTED = {
    "n=a | b; (c)": '"n=$(printf "%s" "a | b; (c)")"',
    "n=x": "n=$(printf x)",
    "n=y": "n=$(case x in x) printf y;; esac)",
    "n=z": "n=`printf z`",
}


def verdict(command: str, cwd: Path, config: Path) -> str | None:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.

    Returns:
        The verdict, or None for no objection.
    """
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(cwd),
        "session_id": "s1",
    }
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
    return str(json.loads(out)["hookSpecificOutput"]["permissionDecision"]) if out else None


@pytest.fixture
def stub(tmp_path: Path) -> Path:
    """Make a folder with a stub ``gh`` and the readers, for a restricted ``PATH``.

    Args:
        tmp_path: The test's directory.

    Returns:
        The folder. The stub writes its arguments to ``args`` and its
        standard input to ``input`` in the working directory.
    """
    folder = tmp_path / "bin"
    folder.mkdir()
    for name in ("cat", "head", "tail", "tac"):
        (folder / name).symlink_to(shutil.which(name) or "")
    gh = folder / "gh"
    gh.write_text("#!/bin/sh\nprintf '%s\\0' \"$@\" > args\ncat > input\n", encoding="utf-8")
    gh.chmod(0o755)
    return folder


def run_bash(command: str, stub: Path, cwd: Path) -> tuple[list[str], str]:
    """Run a command in bash with only the stub folder in ``PATH``.

    Args:
        command: The command.
        stub: The folder.
        cwd: The working directory.

    Returns:
        The arguments and the standard input that the stub ``gh`` got.
    """
    assert os.listdir(stub).count("gh") == 1
    subprocess.run(
        [shutil.which("bash") or "bash", "--norc", "--noprofile", "-c", command],
        cwd=cwd,
        env={"PATH": str(stub)},
        input="",
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    args = (cwd / "args").read_text(encoding="utf-8").split("\0")[:-1]
    return args, (cwd / "input").read_text(encoding="utf-8")


class Speller:
    """Writes arguments as shell words in a random way.

    Attributes:
        rng: The random generator.
        variables: The assignments that the words need.
    """

    def __init__(self, rng: random.Random) -> None:
        """Start without variables.

        Args:
            rng: The random generator.
        """
        self.rng = rng
        self.variables: list[str] = []

    def held(self, text: str) -> str:
        """Put a text into a new variable.

        Args:
            text: The text, without single quotes.

        Returns:
            The variable's expansion, without quotes.
        """
        name = f"V{len(self.variables)}"
        self.variables.append(f"{name}='{text}'")
        return f"${{{name}}}"

    def piece(self, text: str) -> str:
        """Write a part of a word that must stay whole.

        Args:
            text: The part.

        Returns:
            Shell text.
        """
        kinds = ["'{}'", '"{}"', "held"]
        if not set(" |").intersection(text):
            kinds += ["{}", "\\{}", "bare", "ended"]
        kind = self.rng.choice(kinds)
        if kind == "held":
            return f'"{self.held(text)}"'
        if kind in ("bare", "ended"):
            return self.held(text) + "''" * (kind == "ended")
        return kind.format(text)

    def word(self, text: str) -> str:
        """Write one argument.

        Args:
            text: The argument.

        Returns:
            Shell text, in one to three parts.
        """
        if text in SUBSTITUTED:
            return SUBSTITUTED[text]
        cuts = sorted(self.rng.randrange(len(text) + 1) for _ in range(self.rng.randrange(3)))
        bounds = [0, *cuts, len(text)]
        parts = [text[a:b] for a, b in itertools.pairwise(bounds) if a < b]
        return "".join(self.piece(part) for part in parts)

    def words(self, args: list[str]) -> str:
        """Write arguments, some of them joined in one unquoted variable.

        Args:
            args: The arguments.

        Returns:
            Shell text.
        """
        out: list[str] = []
        i = 0
        while i < len(args):
            size = self.rng.randrange(1, 4)
            group = args[i : i + size]
            if len(group) > 1 and not any(" " in arg for arg in group):
                # The variable may start and end inside a word
                text = " ".join(group)
                start = self.rng.randrange(len(group[0]))
                end = len(text) - self.rng.randrange(len(group[-1]))
                before, after = text[:start], text[end:]
                word = self.held(text[start:end])
                word = (self.piece(before) if before else "") + word
                out.append(word + (self.piece(after) if after else ""))
                i += size
            else:
                out.append(self.word(args[i]))
                i += 1
        return " ".join(out)


def random_write(rng: random.Random) -> tuple[str, list[str]]:
    """Build a random spelling of a write that the gate stops.

    Args:
        rng: The random generator.

    Returns:
        The command and the arguments that ``gh`` must get.
    """
    method, endpoint = rng.choice(WRITES)
    parts = rng.choices([*TEXT_OPTIONS, *(["-f", n] for n in SUBSTITUTED)], k=rng.randrange(3))
    parts.append(
        rng.choice([["-X", method], [f"-X{method}"], [f"--method={method}"], ["--method", method]])
    )
    parts.insert(rng.randrange(len(parts) + 1), [endpoint])
    rng.shuffle(parts)
    args = ["api", *(arg for part in parts for arg in part)]
    speller = Speller(rng)
    call = f"gh {speller.words(args)}"
    shape = rng.choice(["{}", "{}", 'o="$({})"', "echo $({})", "if :; then {}; fi", "( {} )"])
    return "; ".join([*speller.variables, shape.format(call)]), args


@pytest.mark.parametrize("seed", SEEDS)
def test_no_spelling_hides_a_write(
    profiles_list: Path, tmp_path: Path, stub: Path, seed: int
) -> None:
    """A write is stopped however its words are quoted, cut and held in variables."""
    rng = random.Random(seed)  # noqa: S311 - not for cryptography
    for i in range(CALLS_PER_SEED):
        command, args = random_write(rng)
        assert verdict(command, tmp_path, profiles_list) is not None, command
        if i < RUN_IN_BASH:
            assert run_bash(command, stub, tmp_path)[0] == args, command


def random_group(rng: random.Random, command: str, depth: int) -> str:
    """Put a command into random groups, loops and conditions.

    Args:
        rng: The random generator.
        command: The command.
        depth: How many.

    Returns:
        The group.
    """
    for _ in range(depth):
        shape = rng.choice(
            [
                "{{ {}; }}",
                "( {} )",
                "for f in a; do {}; done",
                "if :; then {}; fi",
                "if false; then echo x; else {}; fi",
                "{{ echo done; {}; echo {{; }}",
                "case x in x) {};; esac",
                "{{ {}; }} 2>/dev/null",
                "{} | cat",
                'echo "$({})"',
                "cat <({})",
            ]
        )
        command = shape.format(command)
    return command


@pytest.mark.parametrize("seed", SEEDS)
def test_no_group_hides_a_file(profiles_list: Path, tmp_path: Path, stub: Path, seed: int) -> None:
    """A file outside the roots is denied in whatever group it is printed."""
    rng = random.Random(seed)  # noqa: S311 - not for cryptography
    secret = tmp_path / ".hidden"
    secret.write_text("the content", encoding="utf-8")
    readers = ["cat {}", "head -n 5 {}", "head -500c {}", "tail -c 99 {}", "tac {}", "cat < {}"]
    for i in range(CALLS_PER_SEED // 4):
        speller = Speller(rng)
        name = speller.word(str(secret))
        reader = random_group(rng, rng.choice(readers).format(name), rng.randrange(4))
        call = "gh api repos/you/r/issues/1/comments"
        shapes = [f"{reader} | {call} --input -", f'{call} -f body="$({reader})"']
        shapes += [f"{call} -F body=@- <<< $({reader})", f"{reader} | {{ :; {call} --input -; }}"]
        command = "; ".join([*speller.variables, rng.choice(shapes)])
        assert verdict(command, tmp_path, profiles_list) == "deny", command
        if i < RUN_IN_BASH // 4:
            assert "the content" in "".join(map(str, run_bash(command, stub, tmp_path))), command
