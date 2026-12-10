---
id: K-PY
title: Python code and tooling
applies_to:
  paths: ["*.py", "*.pyi", "pyproject.toml", "requirements*.txt", "setup.py", "setup.cfg", ".pre-commit-config.yaml"]
---

# Python code and tooling

- Google-style docstrings at all levels (packages, modules, classes, functions, methods, tests),
  and complete type hints.
- `pyproject.toml` for metadata and all dependencies, no `requirements*.txt`.
- Tooling: ruff for linting and formatting (Black style), mypy, pytest with 100 % coverage,
  pre-commit, ast-grep and semgrep. Use what the project has; a missing tool is proposed (issue
  first), not worked around.

Check: new or changed code has Google-style docstrings and full type hints; no new
`requirements*.txt` or `setup.py` dependencies; the project's ruff, mypy and pytest settings are
not loosened to make a change pass.

Source: moved from `rules/global.md` ("Python"), 2026-12.
