# Architecture

cronman-core is one CLI shim, a handful of stdlib helpers, and one directory
of job modules. There is no daemon, no database, and no scheduler of its own:
the operating system's cron starts `bin/cronman run <job>`, and the framework
provides the primitives that make that safe.

## Run flow

```
cron.d/<job>
   │  shell: bin/cronman run <job> [--stage S] [--dry-run] [--force] [--state-root R]
   ▼
cronman.cli.main
   │  discovers cronman/jobs/<job>.py, imports it, calls main(...)
   ▼
job.main
   ├─ Env.setup() / Env.load_config(config/<job>.env)
   ├─ Job("<job>", root=state_root)     → log dir + latest.log symlink
   ├─ job.run_guarded()                 → non-blocking flock on <lock_dir>/<job>.lock
   ├─ job.pop_interrupted()             → report a prior hard kill (optional)
   ├─ job.mark_stage("<stage>")         → state/<job>/run-state.json
   ├─ safe_run(job, body, notifier=...) → crash → log + notify + failures.jsonl
   ├─ optional Agent().run(prompt)      → bounded subprocess, tail-capped output
   ├─ job.clear_run_state()
   └─ job.release()
```

Any exception escaping `job.main` is caught by the CLI crash net, which logs
`FATAL` and appends a failure record under the same runtime root.

## Locking

`cronman.lib.job.acquire()` opens `<CRONMAN_LOCK_DIR>/<job>.lock` (system temp
dir by default) and attempts `flock(LOCK_EX | LOCK_NB)`.

- On success it writes JSON metadata `{pid, job, since, label}` into the file
  and returns the open handle; the lock lives as long as the handle stays open.
- On contention (`BlockingIOError`) it reads the holder metadata from the same
  open file without truncating it. If the holder has been running longer than
  `CRONMAN_STALE_LOCK_H` (default 24h), it logs a `STUCK:` line and records a
  `StaleLockHeld` failure (throttled to one per holder every 6h via
  `state/<job>/stale-lock.json`).
- The losing run logs `SKIP: already running` and exits `0`.

A flock dies with its process, so a crashed holder never leaves a permanent
lock. The stale-holder check is for the harder case: a holder that is alive
but wedged inside a call that is not progressing.

## Logs

`Job(name)` creates `logs/<name>/` and sets `log_path` to
`logs/<name>/YYYY-MM-DD.log` (UTC date). Each `job.log(msg)` line is
`<ISO-UTC-timestamp> <msg>`.

`logs/<name>/latest.log` is a relative symlink to today's file. It is updated
by creating a temporary symlink and `os.replace()`-ing it over the old link, so
two instances starting at the same instant (for example at a UTC date rollover)
cannot fail each other with `FileExistsError`. Symlink failures are swallowed:
a broken log symlink must not take a job down.

## State

Everything a job remembers between runs lives under `state/<name>/`:

- `run-state.json` — stage marker written by `mark_stage()` and removed by
  `clear_run_state()`. If it still exists when a new run acquires the lock,
  the previous holder died mid-stage; `pop_interrupted()` consumes it so the
  job can record a `ProcessInterrupted` failure.
- `failures.jsonl` — structured failure records (see below).
- `stale-lock.json` — throttle marker for stale-holder reports.
- Job-specific JSON/JSONL files, written through `cronman.lib.state`:
  - `write_json()` writes to a temp file in the destination directory and
    swaps it in with `os.replace()`; readers see the old file or the new file,
    never a partial write.
  - `append_jsonl()` writes one line, flushes, and fsyncs before returning.

`--state-root` (or `CRONMAN_STATE_ROOT`) redirects the runtime root holding
both `logs/` and `state/`. Use it for tests, scratch runs, or a staging tree so
a dry run never touches production state.

## Failure records

`safe_run()` and `telemetry.record_failure()` write one JSON line per failure:

```json
{"ts": "...", "job": "...", "stage": "...", "err_class": "...", "detail": "...", "excerpt": "..."}
```

`excerpt` is truncated to the last 4000 characters. If
`CRONMAN_FAILURE_HOOK` is set, the same JSON object is also written to that
command's stdin (no shell; command split with `shlex`; bounded timeout).
Neither the state write nor the hook can raise into the caller.

## Bounded agent calls

`Agent` builds an argv (either the default `pi`-style CLI or `AGENT_CMD`) and
passes it to `agentproc.run()`:

- stdout and stderr are each read by a dedicated daemon thread into a `_Tail`
  sink that holds at most `limit` characters (default 4 Mi chars per stream).
  Memory use is constant regardless of child output volume. Dropped character
  counts are reported on the result and logged.
- `proc.wait(timeout=...)`; on expiry the child is killed, the pipes are
  drained/joined, a `TIMEOUT` line is logged, and a `FakeTimeout` result
  (returncode 124, empty stdout) is returned instead of raising.
- Only the last 4000 characters of each stream are replayed through the `log`
  callback.

`Agent.run()` returns stdout, or `""` if the run timed out or failed. Callers
treat empty output as "no agent result" and keep their deterministic state.

## Config parsing

`.env`-style files under `config/` are parsed line by line. No shell is
invoked: values are never evaluated, expanded, or executed. Existing process
environment variables take precedence over file values unless `override=True`.
This makes config files safe to edit from code, UIs, or agents without turning
them into shell input.

## Secrets

`Secrets.get(name)` checks the environment first, then runs
`CRONMAN_SECRET_CMD` (with `{name}` substitution or the name appended). The
command is split with `shlex`, run without a shell, retried on failure, and its
trimmed stdout is cached in-process. Errors name the secret, never its value.

## Hooks

`CRONMAN_FAILURE_HOOK` and `CRONMAN_NOTIFY_CMD` are optional external commands
receiving JSON on stdin. They run without a shell, with timeouts, and any error
is caught and logged. cronman-core does not hardcode a transport (webhook,
chat bot, mailer); wire whichever one you use in a short script.
