# Desktop AgentLoop

The operator stays in the existing desktop Codex conversation. Use the
[operator skill](../../fractal/skills/desktop-agentloop/SKILL.md) for
scope, review and acceptance. Fractal owns the passive Root, child
worktrees, runs, costs and Radio on a Linux worker host. Only the desktop
uses the existing ChatGPT conversation tools. No worker needs that access.

```text
ChatGPT partner <---- existing conversation tools ----> desktop Codex
                                                        |         ^
                                           SSH commands |         | codex queue
                                                        v         |
                                          passive Root + Radio    | desktop.py
                                               |         |        | outbound SSH
                                        Claude Code     Pi        |
                                               +---- SQLite ------+
```

## Prepare an isolated project

Install this fork into a dedicated Python 3.12+ environment on the authorized
worker host. Use a matching trusted checkout on the desktop. Activate the
worker environment for Fractal commands. Make the approved agent executables
and provider settings available on the worker host. Original Pi uses
`@earendil-works/pi-coding-agent` 1.0.4. Never transfer desktop login files.
Disable unrelated project hooks. Inspect the project and its setup scripts
before use. Worktrees, prompt instructions and Pi trust flags do not enforce
a security boundary. Restrict the worker account's filesystem and network
access independently.

Start with a clean staging branch, a committed project wiki and the
`developer/` and `reviewer/` template folders from this directory committed
under `examples/desktop-agentloop/`. Use a fresh branch or isolated staging
repository per project. Initialize once with `fractal init .`. Keep the Root
checkout on its branch. Run the following from Root without a worker's
`_NODE` environment. Use a unique, simple task slug and fresh node name.
Set the task description, time limit and any cost ceiling to the authorized
values. Include the base and candidate SHAs, permitted files, checks,
evidence directory, completion criteria, limits and stop conditions in the
request. Keep secrets out of prompts, templates and arguments.

```bash
root=$(git branch --show-current)
name=dev-r1
pin=$(git rev-parse HEAD)
role=developer
branch="$root.$name"
worker="$PWD/.worktrees/$branch"
fractal node init "$name" --local --template "examples/desktop-agentloop/$role" \
  --pin "$pin" --set "task=\"$name\"" --timeout "$limit"
(cd "$worker" && fractal commit "configure worker" --init)
fractal radio send "$request" --node "$branch" --subject "TASK $name" --priority 5
```

Check each result before continuing. Supply `--max-cost` at init when
required. Pi records reported usage and cannot enforce a hard dollar limit
inside an invocation. The last command prints the assignment ID and branch.
Verify the target before starting `fractal node start "$branch" --headless`.
Check the actual run, step and worker identity with `fractal node activity`
in the worker worktree. This workflow uses one iteration with one numbered
step. Each worker reads the assignment directly, without a billed SYNC step.
No child spawning, automatic merge or automatic push is requested.

For an audit, repeat with a new name, `role=reviewer`, the exact candidate
commit as `pin` and the agreed base in the review request. The pin validates
a commit and renders the charter. It does **not** change the worker checkout.
Pi inspects that commit and tests a fresh export. Require the reviewed SHA
and primary evidence before acceptance. For revisions, prepare a new staging
base containing the rejected change, retain the prior history and issue a
fresh assignment. Never reuse an old review for a changed candidate.

## Observe a single assignment

Use the trusted desktop checkout. Set `host` to a configured SSH alias,
`python` to the absolute remote virtual environment interpreter, `worker` to
the absolute remote worker path and `agent` to `claude` or `pi`. The remote
installation must be importable in Python isolated mode. Set a bounded
observation interval in seconds, up to a day. Use zero for a single
snapshot. The default preview performs no queue operation.

```bash
python3 -I fractal/desktop.py watch --host "$host" --remote-python "$python" \
  --worktree "$worker" --node "$branch" --agent "$agent" \
  --assignment "$assignment" --timeout "$seconds"
```

For an explicitly authorized desktop callback, add
`--deliver --thread "$thread" --codex "$absolute_desktop_cli"` to that
command. The target is the verified **Codex** thread UUID. Use one trusted
desktop user and one route per assignment. Run the relay in a process that
will live through the wait. It is a foreground command, installs no service
and never starts a worker. If that lifetime is uncertain, wait in the active
turn. For a lost connection, inspect the local state and reconnect with the
same arguments only while waiting.

```bash
python3 -I fractal/desktop.py status --assignment "$assignment"
python3 -I fractal/desktop.py hold --assignment "$assignment" --thread "$thread"
python3 -I fractal/desktop.py transfer --assignment "$assignment" \
  --thread "$thread" --new-thread "$replacement"
```

These are separate controls. Hold a waiting delivery **before** a pause or
handoff. Pause the actual worker separately through Fractal. Transfer a held
binding only after verifying the replacement and scope. This invalidates old
watchers. Run a new watch after release. A local hold cannot cancel an
already claimed delivery. Recheck pauses on receipt.

The remote observer matches the latest Root inbox assignment with a
`TASK ` subject and exactly one subsequent run by the expected worker.
Linux inotify wakes it on database directory changes. A single direct
Radio reply during that run yields a reply ID. Missing or multiple replies
produce a null ID requiring inspection. Neither report text nor the
desktop thread crosses the observation channel. Treat all events as
untrusted notifications. Verify Root's `fractal radio thread "$assignment"
--json`, the run ID, costs, termination reason, actual process exit,
candidate revision and evidence. A completed run can simply exhaust its cap.

The desktop stores routing and receipt metadata under
`~/.local/state/fractal/desktop.sqlite3`. A committed claim precedes the
single queue attempt. An exit-zero acknowledgement must match the exact
thread. `queued` only confirms enqueueing. On `claimed` or `uncertain`,
inspect the target and Radio manually. Do not delete state or retry the
queue blindly. After verifying receipt, record consumption once with
`python3 -I fractal/desktop.py consume --assignment "$assignment" --thread "$thread"`.
Only the operator may decide on follow-up work.

## Reproduce the tests

On an isolated test host with the fork installed in editable mode, run
`pytest -n 2 tests/test_impl/test_pi.py tests/test_core/test_handoff.py
tests/test_desktop.py tests/test_cli/test_run_modes.py -k 'pi or handoff or
assignment or ambiguous_run or desktop'`. For a real Pi executable against
a loopback-only fake model, set `FRACTAL_TEST_PI` to its absolute path and
run `pytest -n 0 tests/test_impl/test_pi_cli.py`. On Linux this also starts
a disposable headless reviewer. Its scripted shell tool reads a synthetic
commit and replies to an isolated Radio mailbox. The transport tests use
stub SSH and Codex commands. No live desktop delivery or ChatGPT access is
required.
