# Working in this repository

## Branching: `main` only

`main` is the only long-lived branch. There is no `develop`; it was retired on
2026-10-23 and should not be recreated.

Why it was retired, because the failure is easy to repeat: releases were being
tagged on `develop` while `main` stayed behind. By 0.24.3, `main` sat four
commits back at 0.24.1 and contained neither the `v0.24.2` nor the `v0.24.3`
tag, so anyone cloning the repository and reading the default branch saw
`holosdb>=0.15` while PyPI served a build declaring `>=0.24`. That is the same
failure the `0.24.2` commit message warns about one level up: *a packaging fix
that is not released is worse than one not attempted, because the next person
reads the source and believes it.*

Work directly on `main` for small changes. For anything you want reviewed, use
a short-lived branch and squash-merge it.

## Commits: squash

The repository allows squash merges only; merge commits and rebase merges are
disabled, and branches are deleted on merge. A pull request lands as one
commit, titled from the PR title with the PR body as its message.

**Sign commits off: `git commit -s`.** A DCO app is installed on this
repository and checks every commit in a pull request for a `Signed-off-by`
trailer. It only runs on pull requests, which is why it went unnoticed while
everything was pushed straight to a branch -- no commit in the repository's
history carries a sign-off, and the first PR raised failed on it. Either sign
off, or uninstall the app under Settings -> GitHub Apps, which is a one-click
change the API cannot make.

Write the reasoning into the commit message. The history here is used as an
explanation of why the code is as it is -- several commit messages are cited
by name from `docs/` and from the SemOps Manual's evidence -- so a squashed
commit should still say what moved and what was measured, not just what
changed.

## Releases

1. Bump `version` in `pyproject.toml`.
2. Run `uv lock`. The lock records the project's own version, so it moves in
   the same commit. `.github/workflows/lock.yml` fails the build otherwise.
3. Commit on `main`, then push an annotated tag `vX.Y.Z`.

The tag triggers `.github/workflows/publish.yml`, which builds, publishes to
TestPyPI, smoke-tests an install from there, publishes to PyPI, and creates the
GitHub Release from the tag annotation. Nothing publishes without a tag.

Two rules learned the hard way:

- **A dependency floor change does nothing until it is released.** Raising
  `holosdb>=0.23` in `pyproject.toml` left the published 0.24.1 metadata still
  saying `>=0.15`, so every `pip install` kept resolving the old floor while the
  repository read as fixed. Check the published metadata after releasing one.
- **Publish a dependency before pushing a bound that needs it.** 0.23.0's
  `shacl>=0.3.3` landed six hours before shacl 0.3.3 existed, and broke
  resolution on every branch until it did.

Both engines come from one wheel, `semops-system`
(https://github.com/pwin/SemopsSystem), not from `holosdb` and `shacl`. Its
bound is capped at the next minor on purpose, because a SemOps minor can
change an answer. To take a new one, move the bound and the lock together to
the `[platform]` version in SemOps System's `versions.toml`, which is the pin
every consumer shares, and run the parity tests on it before releasing.

## Direction: SemOps System is the suite's tooling

The standing goal is for SemOps System to be the main, and eventually the
only, RDF tooling in this suite: HOLOS for SPARQL, storage and the OWL 2 RL
closure, the SHACL engine for shapes, tarka for triplifying, and the embedded
check registry. Every change should move toward that and none away from it.
Nothing new goes through rdflib, owlrl, pyshacl, pyoxigraph or Jena.

What is still off SemOps, and why, is in `docs/ARCHITECTURE.md` under "What
rdflib still does". Re-measure it against the installed `semops-system`
before relying on it, and when a release closes a gap, move the job across
and update that section. 0.32.0 closed two (loading from text, OWL 2 RL)
and supplied the graph API that moving off rdflib's term model needs. Where
SemOps has no equivalent (OWL 2 DL reasoning), say so plainly and keep the
capability. pyshacl, pyoxigraph, owlrl and oxi-gen are dev-only parity
oracles that test SemOps' answers. Removing them removes that evidence, so
ask first.

## Severity

A check's severity is declared twice and the two must agree: `sh:resultSeverity`
in its `.rq` / `sh:severity` in its `.ttl`, and `default_severity` in
`registry.json`. The check's copy drives behaviour and `--fail-on`; the
registry's drives report badges and cucumber tags. Nothing validates the
agreement at runtime -- `tests/test_shacl_native_runner.py` does it at test
time. Set severity to what is true and use `--fail-on` to decide what blocks a
build; do not relabel a finding to get a green build.

That rule governs the *check's* declared severity, which is a claim about the
world and should not move to suit a deadline. A project reading the same
finding differently at different points in its own life is a separate thing,
and has its own mechanism: `--severity-policy` with `--stringency`, applied to
finished findings and never to a check file. It exists because the alternative
people reach for -- copying `sparql/` and `shapes/` and rewriting the
severities in place -- silently discards the policy whenever it reaches only
one of a dual-formulated check's two arms: the shape wins, in both directions,
and `sources` still reads `shacl+sparql` so nothing reports the disagreement.
Every re-mapping is printed on the run that did it and recorded in
`full_results.csv`'s `declared_severity`, so a policy can change what blocks a
build but cannot do it quietly. See `docs/SEVERITY_POLICY.md`.

See `docs/EXTENDING.md` for adding checks, and
`examples/riverside_library/README.md` for a worked example of adding
project-local ones.
