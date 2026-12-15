#!/usr/bin/env python3
"""cronman CLI: cronman run <job> [--stage S] [--dry-run] [--force] [--state-root PATH]"""
from __future__ import annotations

import argparse
import importlib
import sys
import traceback
from pathlib import Path


def discover_jobs() -> list[str]:
    """Job names from cronman/jobs/*.py (underscores map to hyphens)."""
    jobs_dir = Path(__file__).resolve().parent / "jobs"
    if not jobs_dir.is_dir():
        return []
    return sorted(
        path.stem.replace("_", "-")
        for path in jobs_dir.glob("*.py")
        if not path.name.startswith("_")
    )


def _record_crash(job_name: str, exc: Exception, state_root: str | None = None) -> None:
    """Best-effort log + failures.jsonl record for an uncaught job crash."""
    try:
        from .lib.job import Job
        from .lib.telemetry import record_failure
        job = Job(job_name, root=state_root)
        job.log(f"FATAL {type(exc).__name__}: {exc}")
        record_failure(job, "main", type(exc).__name__, str(exc),
                       traceback.format_exc())
    except Exception:
        traceback.print_exc()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="cronman",
        description="Boring-first scheduled job runner.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run one job")
    run.add_argument("job", help="job name (module under cronman/jobs/)")
    run.add_argument("--stage", help="run only one stage of the job")
    run.add_argument("--dry-run", action="store_true",
                     help="print planned actions; do not mutate state or call agents")
    run.add_argument("--force", action="store_true",
                     help="ignore skip-if-done-today guards")
    run.add_argument("--state-root", default=None,
                     help="root directory for logs/ and state/ "
                          "(default: CRONMAN_STATE_ROOT or repo root)")

    sub.add_parser("list", help="list available jobs")

    args = ap.parse_args(argv)

    if args.cmd == "list":
        for name in discover_jobs():
            print(name)
        return 0

    jobs = discover_jobs()
    if args.job not in jobs:
        available = ", ".join(jobs) if jobs else "(none)"
        print(f"cronman: unknown job {args.job!r}; available: {available}",
              file=sys.stderr)
        return 2

    module_name = "cronman.jobs." + args.job.replace("-", "_")
    try:
        mod = importlib.import_module(module_name)
    except ModuleNotFoundError:
        print(f"cronman: job module {module_name!r} not found", file=sys.stderr)
        return 2
    if not hasattr(mod, "main"):
        print(f"cronman: job {args.job!r} has no main()", file=sys.stderr)
        return 2
    try:
        code = mod.main(stage=args.stage, dry_run=args.dry_run,
                        force=args.force, state_root=args.state_root)
        return int(code or 0)
    except Exception as exc:
        _record_crash(args.job, exc, args.state_root)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
