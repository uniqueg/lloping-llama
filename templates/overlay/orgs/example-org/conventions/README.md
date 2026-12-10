# Conventions of example-org

The org layer of the conventions library: rules about the form of artefacts in this org's
repositories (names, labels, docs wording, README layout). One Markdown file per topic, with the
front matter of the kit's `conventions/README.md`; this README is not an entry. Repository state
(branching, rulesets, CI gate values) belongs in the org's repository policy, not here.

An entry here wins over a person or kit entry; to replace one, name its ID in `overrides:`.
`conventions-for` reads this folder for repositories whose `origin` belongs to the org.

`labels.md` is an example: adapt it or delete it.
