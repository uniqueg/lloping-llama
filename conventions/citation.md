---
id: K-CITATION
title: Citation metadata
applies_to:
  paths: ["CITATION.cff", ".zenodo.json", "README.md"]
policy_items: [citation.file]
---

# Citation metadata

- `CITATION.cff` carries the version and date of the release it describes; the release-prep PR
  sets them before the tag (the two-PR process is in the kit's `docs/releases.md`).
- The README has a DOI badge and a `Citation` section that use the **concept DOI**, which always
  resolves to the latest version, so later releases need no update.
- Until a repository's first release with `CITATION.cff` has a DOI, its `Citation` section points
  to `CITATION.cff` only, without DOI or badge.

Check: version and date in `CITATION.cff` match the release; badge and `Citation` section use the
concept DOI, not a version DOI; no DOI or badge before the first DOI exists.

Source: moved from `docs/releases.md` ("Citation metadata"), 2026-12.
