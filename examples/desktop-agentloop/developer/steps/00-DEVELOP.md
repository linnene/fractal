## Develop

Verify that the parent of the seed commit is the assigned base
`{{ pin }}`. Refuse unrelated edits or a dirty starting tree.
Implement the requested change and run the authorized checks. Inspect
the diff and use `fractal commit "<summary>"` for the scoped result.
Verify the committed content and clean status. Reply with the full
candidate SHA from `git rev-parse HEAD` or a blocked report. For a
revision, identify each review finding addressed and what remains.
