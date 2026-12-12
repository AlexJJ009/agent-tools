# Architecture Decisions

ADRs explain significant adopted choices and their consequences. Current usage
belongs in [system documentation](../README.md); task recovery and verification
records remain local. A private report is not required to understand a decision.

Start from [template.md](template.md), the **MADR 4.0.0 minimal template** from
[upstream](https://github.com/adr/madr/blob/4.0.0/template/adr-template-minimal.md).
It is retained verbatim, with upstream's [license declaration](MADR-LICENSE)
(`MIT OR CC0-1.0`); the [MIT license text](MADR-LICENSE-MIT) is included. Our records add `Date`, `Status` and explicit applicability;
retain the template's Consequences section. No ADR tool or generated index is
required.

## When a decision needs a record

Keep an ADR for a durable choice about state ownership, component responsibilities,
cross-component contracts or a costly-to-reverse dependency. Its rationale and
trade-offs should help a future maintainer choose safely when code and usage
instructions alone do not explain why the boundary exists. Importance, not the
number of PRs or changed files, determines whether a record is needed.

Routine fixes, test cases, CI selection, installation options, cleanup runs and
release results belong in code, guides or PRs. They need neither an ADR nor a
mandatory "no ADR change" statement. Such work needs an ADR only if it actually
changes one of the architectural choices above. Do not create an ADR to enforce
ADR maintenance.

Use `NNNN-short-title.md` and an English title. For a genuine reversal of an
accepted architectural choice, retain its rationale and link a successor with
`Supersedes`/`Superseded by`. Clarifications and operational details do not require
successors. Redundant records on the same topic may be consolidated: preserve
material rationale and trade-offs, repair current links, and retain the original
text in Git history rather than a duplicate archive. Keep surviving identifiers;
do not renumber records or reuse retired numbers. Authorization comes from the
task, not from writing an ADR. Record actual decisions, not invented alternatives.

## Current records

- [Current delivery scope for teaching validation](0002-current-delivery-validation.md) (superseded in part by 0012)
- [One reader-facing writing contract](0003-reader-facing-writing.md) (superseded in part by 0012)
- [One learning workflow with domain-specific methods](0009-learning-domain-ownership.md) (superseded in part by 0012)
- [Keep machine proxy configuration in dedicated repositories](0011-proxy-configuration-ownership.md)
- [Retire stateful workflow runtimes; keep stateless Bash guard and user-level skills](0012-retire-workflow-runtime.md)
- [Retire evidence-anchor and the ReadPapers v1 teaching material](0013-retire-evidence-anchor-and-readpapers-v1.md)
- [Remove one-off installer machinery and context sync](0014-remove-one-off-installer-machinery.md)
- [Split the install from machine setup](0015-split-install-from-machine-setup.md) (superseded in part by 0012)

Retired runtime records (0001, 0004, 0005, 0006, 0007, 0008, 0010) remain in Git
history rather than as a second maintained archive.
