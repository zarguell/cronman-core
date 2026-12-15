"""example job — deterministic state update + optional bounded agent call.

Flow:
  1. Load config/example.env (process environment wins over file values).
  2. Deterministic stage: skip if already ran today unless --force; otherwise
     increment the run counter in state/example/state.json and append one
     JSONL history record.
  3. Agent stage (optional, EXAMPLE_AGENT_ENABLED=1): render prompts/example.md
     with the deterministic summary and pass it to the bounded Agent runner.
     With the flag off, no external process is started.

--dry-run logs/prints what would happen without mutating state or calling the
agent. --stage deterministic or --stage agent runs one stage only.
"""
from __future__ import annotations

import os
import sys

from ..lib.agent import Agent
from ..lib.env import Env, repo_root
from ..lib.job import Job, iso_ts, safe_run, today
from ..lib.notify import Notifier
from ..lib.state import append_jsonl, read_json, write_json
from ..lib.telemetry import record_failure

CONFIG_PATH = "config/example.env"
PROMPT_PATH = "prompts/example.md"
STAGES = (None, "deterministic", "agent")


def _truthy(value) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def run_job(job: Job, stage=None, dry_run: bool = False, force: bool = False) -> int:
    if not dry_run:
        prev = job.pop_interrupted()
        if prev:
            where = prev.get("stage") or "unknown"
            job.log(f"RECOVER: previous run interrupted during {where}")
            record_failure(job, where, "ProcessInterrupted",
                           "previous run ended before completion")

    state_path = job.state_path("state.json")
    history_path = job.state_path("history.jsonl")
    agent_path = job.state_path("agent-summary.json")

    state = read_json(state_path, default={}) or {}
    if not isinstance(state, dict):
        state = {}
    greeting = os.environ.get("EXAMPLE_GREETING", "example")
    run_summary = str(state.get("last_summary")
                      or f"{greeting}: no runs recorded yet")

    if stage in (None, "deterministic"):
        last_date = state.get("last_run_date")
        if last_date == today() and not force:
            msg = f"already ran today ({today()}); pass --force to run again"
            job.log(f"SKIP: {msg}")
            print(f"example: skipped — {msg}")
            return 0
        if not dry_run:
            job.mark_stage("deterministic")
        try:
            runs = int(state.get("runs", 0)) + 1
        except (TypeError, ValueError):
            runs = 1
        run_summary = f"{greeting} from run #{runs} on {today()}"
        if dry_run:
            job.log(f"[dry-run] would record run #{runs}: {run_summary}")
            print(f"[dry-run] example: would record run #{runs} ({run_summary})")
        else:
            write_json(state_path, {
                "runs": runs,
                "last_run_date": today(),
                "last_summary": run_summary,
            })
            append_jsonl(history_path, {
                "ts": iso_ts(),
                "runs": runs,
                "summary": run_summary,
            })
            job.log(f"recorded run #{runs}: {run_summary}")

    if stage in (None, "agent"):
        if not dry_run:
            job.mark_stage("agent")
        if not _truthy(os.environ.get("EXAMPLE_AGENT_ENABLED", "0")):
            job.log("agent step disabled (EXAMPLE_AGENT_ENABLED=0)")
        elif not (repo_root() / PROMPT_PATH).is_file():
            job.log(f"agent step skipped: prompt not found: {PROMPT_PATH}")
        elif dry_run:
            job.log(f"[dry-run] would call bounded agent with {PROMPT_PATH}")
            print(f"[dry-run] example: would call bounded agent with {PROMPT_PATH}")
        else:
            prompt = (repo_root() / PROMPT_PATH).read_text(encoding="utf-8")
            prompt = prompt.replace("{{summary}}", run_summary)
            output = Agent().run(prompt, log=job.log).strip()
            if not output:
                job.log("agent step returned no output; keeping deterministic state only")
            else:
                write_json(agent_path, {"ts": iso_ts(), "summary": output})
                job.log("agent summary: " + output[:500].replace("\n", " "))
    return 0


def main(stage=None, dry_run: bool = False, force: bool = False,
         state_root=None) -> int:
    Env.setup()
    Env.load_config(repo_root() / CONFIG_PATH, missing_ok=True)
    job = Job("example", root=state_root)

    if stage not in STAGES:
        msg = f"unknown stage {stage!r}; expected 'deterministic' or 'agent'"
        job.log(f"ERROR {msg}")
        print(f"example: {msg}", file=sys.stderr)
        return 2

    if not job.run_guarded():
        return 0
    try:
        def _body():
            code = run_job(job, stage=stage, dry_run=dry_run, force=force)
            if code == 0 and not dry_run:
                job.clear_run_state()
            return code

        return safe_run(job, _body, notifier=Notifier("example"), priority=3)
    except Exception:
        if not dry_run:
            job.clear_run_state()
        return 1
    finally:
        job.release()
