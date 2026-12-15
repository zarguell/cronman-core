# cronman-core

A small, boring-first framework for scheduled jobs. Deterministic Python does the work; a bounded agent step runs only when there is something for it to do. Cron, files, filesystem locks, and logs are not broken, so cronman-core wraps them rather than replacing them.

This is the sanitized core of the scheduler behind [Tia N. List](https://zarguell.github.io/tia-n-list/) ([source](https://github.com/zarguell/tia-n-list)): the locking, logging, config, secrets, state, telemetry, and bounded agent-invocation primitives extracted from the private repo, with all site-specific jobs, configs, and incident notes removed.

## Philosophy

- **Deterministic cron jobs first.** Fetch, parse, diff, write, validate with plain code. If there is no new work, exit quickly without paying for an agent.
- **Agent only when there is work.** The agent gets a rendered prompt file and a bounded timeout; its output is advisory and staged through deterministic validation.
- **Boring infrastructure wins.** Cron schedules jobs. `flock` prevents overlap. One log file per UTC day with a stable symlink. JSON/JSONL state written atomically. Git history is the audit log.
- **Every failure is visible.** Uncaught failures and STUCK lock holders land in `state/<job>/failures.jsonl`, and an optional hook can forward them anywhere.

## Features

- `bin/cronman` CLI: `run <job> [--stage S] [--dry-run] [--force] [--state-root PATH]`, plus `list`.
- **Single-instance locking**: non-blocking `flock` per job, holder metadata (`pid`, `job`, `since`) in the lock file, and a stale-holder report when a lock outlives `CRONMAN_STALE_LOCK_H` (default 24h).
- **Logs**: `logs/<job>/YYYY-MM-DD.log` per UTC day plus an atomically replaced `latest.log` symlink that is safe under concurrent starts.
- **Interruption markers**: `mark_stage()`/`pop_interrupted()` let the next run detect a hard kill and record it.
- **Config loading**: `.env`-style files parsed literally (no shell sourcing, no command substitution). Process environment wins over file values by default.
- **Secrets lookup**: environment override first, then an optional external command (`CRONMAN_SECRET_CMD`), with retries and in-process caching. Values are never logged.
- **Bounded agent invocation**: timeout via `AGENT_TIMEOUT`; stdout/stderr drained into bounded tail buffers (constant memory even if the child prints gigabytes); a timeout returns `""` and logs `TIMEOUT` instead of wedging the job.
- **Atomic state helpers**: `read_json`, `write_json` (temp file + `os.replace`), `append_jsonl` (flush + fsync).
- **Failure telemetry**: `record_failure()` appends to `state/<job>/failures.jsonl` and optionally invokes `CRONMAN_FAILURE_HOOK` with the record as JSON on stdin.
- **Optional notification hook**: set `CRONMAN_NOTIFY_CMD` to receive `{"title", "priority", "message"}` JSON on stdin. No transport is hardcoded.
- **Deployment**: `deploy.sh` renders `cron.d/` templates (`{{USER}}`, `{{HOME}}`, `{{CRONMAN_ROOT}}`), creates job log directories, and installs files into `/etc/cron.d`.

## Quick start

Requires Python 3.10+. Runtime uses the standard library only; tests need `pytest`.

```bash
git clone https://github.com/zarguell/cronman-core
cd cronman-core

# Dry run the example job against an isolated runtime directory.
tmp="$(mktemp -d)"
CRONMAN_LOCK_DIR="$tmp/locks" bin/cronman run example --dry-run --state-root "$tmp/runtime"

# Run it for real (first run records state; a second same-day run skips).
CRONMAN_LOCK_DIR="$tmp/locks" bin/cronman run example --state-root "$tmp/runtime"
CRONMAN_LOCK_DIR="$tmp/locks" bin/cronman run example --state-root "$tmp/runtime"   # skipped
CRONMAN_LOCK_DIR="$tmp/locks" bin/cronman run example --force --state-root "$tmp/runtime"

# Tests
python3 -m pytest -q
```

## Architecture

```
cronman/
├── bin/cronman             # CLI shim used by cron.d entries
├── cronman/
│   ├── cli.py              # argument parsing, job discovery, crash net
│   ├── lib/
│   │   ├── job.py          # lock, logs, stage markers, safe_run
│   │   ├── env.py          # env helpers + literal .env parser
│   │   ├── secrets.py      # env override + external command lookup
│   │   ├── state.py        # atomic JSON/JSONL
│   │   ├── agentproc.py    # bounded subprocess runner (timeout + tail sinks)
│   │   ├── agent.py        # bounded agent adapter around agentproc
│   │   ├── telemetry.py    # failures.jsonl + optional hook
│   │   ├── notify.py       # optional notification hook
│   │   └── hooks.py        # shell-free hook runner
│   ├── jobs/
│   │   └── example.py      # minimal deterministic + optional agent job
│   └── tests/              # pytest suite for the core
├── config/example.env      # safe placeholder job config (tracked)
├── prompts/example.md      # version-controlled prompt template
├── cron.d/example          # cron.d template with placeholders
├── deploy.sh               # render + install cron.d templates
├── docs/architecture.md    # runtime flow, lock/log/state layout, failure handling
└── .github/workflows/tests.yml
```

Runtime files (gitignored) live under the repo root or `--state-root`:

```
logs/<job>/YYYY-MM-DD.log
logs/<job>/latest.log -> YYYY-MM-DD.log
state/<job>/run-state.json           # exists only while a stage is in progress
state/<job>/failures.jsonl
state/<job>/stale-lock.json          # stale-holder re-report throttle
state/<job>/<your job state files>
```

Locks default to the system temp dir; point `CRONMAN_LOCK_DIR` at a scratch directory for tests or isolated runs.

## Adding a job

1. Create `cronman/jobs/<name>.py` (underscores in filenames map to hyphens in job names). Provide `main(stage=None, dry_run=False, force=False, state_root=None) -> int`.

   ```python
   from ..lib.env import Env, repo_root
   from ..lib.job import Job, safe_run
   from ..lib.state import read_json, write_json

   CONFIG = "config/myjob.env"

   def main(stage=None, dry_run=False, force=False, state_root=None):
       Env.setup()
       Env.load_config(repo_root() / CONFIG, missing_ok=True)
       job = Job("myjob", root=state_root)
       if not job.run_guarded():
           return 0
       try:
           def body():
               job.mark_stage("fetch")
               if dry_run:
                   job.log("[dry-run] would fetch")
                   return 0
               data = read_json(job.state_path("state.json"), {})
               # ... deterministic work ...
               write_json(job.state_path("state.json"), data)
               job.clear_run_state()
               return 0
           return safe_run(job, body)
       finally:
           job.release()
   ```

   The CLI discovers jobs from `cronman/jobs/*.py` automatically.

2. Put configuration in `config/<name>.env`. Config files other than `example.env` are gitignored; track one explicitly if it contains no secrets. Read secrets with `Secrets.get("NAME")`; provide them via the environment or `CRONMAN_SECRET_CMD`.

3. Put prompts in `prompts/<name>.md` and pass the text to `Agent().run(prompt, log=job.log)`. The default agent timeout is 600s (`AGENT_TIMEOUT`).

4. Add `cron.d/<name>` using the placeholders (`{{USER}}`, `{{HOME}}`, `{{CRONMAN_ROOT}}`), one physical schedule line per entry. `deploy.sh` pre-creates `logs/<job>/` for every `cronman run <job>` it finds.

5. Run the job in dry-run mode and add tests for any new state transitions.

### Job contract

- Return `0` on success or a clean skip; nonzero on failure.
- Call `job.run_guarded()` before any work; a second concurrent run logs `SKIP: already running` and exits `0`.
- Use `job.mark_stage()` / `job.clear_run_state()` for jobs long enough to be interrupted; call `job.pop_interrupted()` at start to report a previous hard kill.
- Wrap the body in `safe_run(job, body, notifier=notifier)` so crashes are logged, recorded in `failures.jsonl`, and optionally notified.
- Honor `dry_run` and `state_root` everywhere: a dry run must not mutate state or call agents.

## Agent invocation

Two ways to select the agent command:

- Default adapter: `AGENT_BIN` (default `pi`) with optional `--provider`/`--model` from `AGENT_PROVIDER`/`AGENT_MODEL`, invoked as `<bin> ... -p <prompt>`.
- Full override: `AGENT_CMD`, split with `shlex` and never run through a shell. `{prompt}` in any token is replaced with the prompt; otherwise the prompt is appended as the final argument.

`Agent().run()` invokes `agentproc.run()`, which:

- kills the child on timeout and returns a `FakeTimeout` (rc 124); `Agent.run()` turns that into `""` and logs `TIMEOUT`;
- drains stdout/stderr in threads into bounded tail sinks (`AGENT_MAX_OUTPUT_CHARS`, default 4 Mi chars per stream), keeping the **end** of the output where final answers and tracebacks live;
- logs at most the last 4000 chars of each stream and reports dropped characters.

A timeout never raises and never leaves the job holding its lock forever.

## Safety and reliability

- **Lock, then work.** Non-blocking `flock` on `<lock_dir>/<job>.lock`. The loser logs a skip and exits cleanly. Lock metadata lets a later contender detect and record a stuck holder (`StaleLockHeld`) after `CRONMAN_STALE_LOCK_H`.
- **Logs cannot take a job down.** `latest.log` is swapped with an atomic temp-symlink + rename; symlink errors are swallowed.
- **Crash net.** The CLI catches uncaught job exceptions, logs `FATAL`, and records a failure under the same `--state-root` the job ran with.
- **No shell config injection.** `.env` files are parsed with a literal parser; no sourcing, no evaluation. Use environment variables or `CRONMAN_SECRET_CMD` for secrets.
- **Secrets stay out of logs.** `Secrets.get()` returns values only; retries are bounded and errors name the secret, never the value.
- **Failure telemetry never masks the original error.** `record_failure()` swallows write and hook errors after best-effort logging.
- **Hooks are optional and bounded.** `CRONMAN_FAILURE_HOOK` and `CRONMAN_NOTIFY_CMD` run without a shell, receive JSON on stdin, and have timeouts.

### Configuration reference

| Variable | Default | Purpose |
|---|---|---|
| `CRONMAN_ROOT` | repo root | Location of `config/`, `prompts/` |
| `CRONMAN_STATE_ROOT` | repo root | Runtime root for `logs/` and `state/` (overridden by `--state-root`) |
| `CRONMAN_LOCK_DIR` | system temp dir | Where `<job>.lock` files live |
| `CRONMAN_STALE_LOCK_H` | `24` | Age before a held lock is reported as stuck |
| `CRONMAN_PATH_PREFIX` | unset | Extra PATH entries prepended by `Env.setup()` |
| `CRONMAN_SECRET_CMD` | unset | External secret command (name appended, or `{name}` placeholder) |
| `CRONMAN_SECRET_TIMEOUT` | `30` | Secret command timeout in seconds |
| `CRONMAN_FAILURE_HOOK` | unset | Command receiving failure records as JSON on stdin |
| `CRONMAN_FAILURE_HOOK_TIMEOUT` | `15` | Failure hook timeout in seconds |
| `CRONMAN_NOTIFY_CMD` | unset | Command receiving notification payloads as JSON on stdin |
| `AGENT_BIN` | `pi` | Binary for the default agent adapter |
| `AGENT_PROVIDER`, `AGENT_MODEL` | unset | Optional `--provider`/`--model` values |
| `AGENT_CMD` | unset | Full command template replacing the default adapter |
| `AGENT_TIMEOUT` | `600` | Agent timeout in seconds |
| `AGENT_MAX_OUTPUT_CHARS` | `4194304` | Retained tail per output stream |

## Deployment

`cron.d/` files are templates, not installed files. Render and install with:

```bash
sudo ./deploy.sh                       # install rendered cron.d/* to /etc/cron.d
./deploy.sh --dest /tmp/rendered       # render to a scratch directory
```

`deploy.sh` resolves the cron user to the checkout owner (`SUDO_USER`-aware so `sudo ./deploy.sh` does not switch jobs to root), refuses unknown users, checks for unexpanded placeholders, creates `logs/<job>/` directories for redirect targets, and installs files with mode `0644`. Installed cron fragment files must not contain dots in their names and must be owned by root.

Example rendered entry (`cron.d/example`):

```cron
5 * * * * runner /opt/cronman-core/bin/cronman run example >> /opt/cronman-core/logs/example/cron.log 2>&1
```

Cron strips the last line of `/etc/cron.d` files unless it ends with a newline; keep templates newline-terminated and never use backslash line continuations in `cron.d` entries.

## Tests

```bash
python3 -m pytest -q
```

The suite covers lock exclusion, log creation and `latest.log` symlink races, config parsing and precedence, secret lookup and retries, bounded agent timeout and capture, atomic state writes, crash telemetry scoping, template rendering, and the example job's dry-run/real/stage behavior.

## Not included

This repository intentionally omits every personal or site-specific job, private configuration, credential, host path, webhook URL, and incident narrative from the scheduler it was extracted from. The agent adapter is provider-agnostic: configure your own `AGENT_CMD` and secret command.

## License

MIT — see [LICENSE](LICENSE).
