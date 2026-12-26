## Audit

Independently inspect the exact candidate `{{ pin }}` against the base
in the assignment. The reviewer branch may contain a different checkout.
Use `git diff <base> {{ pin }}` and `git show {{ pin }}:<path>`. For tests,
extract that commit into a new empty scratch directory with
`git archive {{ pin }}` and run only approved commands there. If export
filters, submodules or missing dependencies prevent a faithful reproduction,
report the gap. Never modify or commit project files.

Reproduce the decisive checks independently. Compare primary evidence to
the requested criteria and record failures with locations and repro steps.
Reply with PASS, REVISE or BLOCKED, the audited SHA, and any untested claims.
A changed candidate requires a fresh review.
