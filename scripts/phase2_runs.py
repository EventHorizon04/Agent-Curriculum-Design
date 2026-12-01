"""Phase-2 driver: 54 blind runs (3 LLMs x 2 modes x 3 programs x 3 runs).

Subcommands (run from the repo root, through `uv run`):

    init-db   create the separate research database and migrate it
    serve     start the backend on that database, for entering S1-S3 in the UI
    run       execute the planned runs, one backend per model, and dump each run
    export    write the blind CSVs scorers work from (no model, no mode)
    f1        score every ok dump against its reference PLOs (BGE-M3, offline)

The plan comes from sheet `รหัสสุ่ม` of the research workbook. Every run is an
`evidence_only` copy of a base program in the run's `agent_mode`, then needs ->
PLOs -> report, with the same job kinds the phase-1 relock script used.

Nothing here prints or writes a DSN, a password or an API key. The output
directory holds curriculum text, so it carries its own `.gitignore` (`*`).
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = Path(".scratch/phase2-runs")
DEFAULT_DB = "curriculum_phase2"
DB_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

SETTINGS_SHEET = "ตั้งค่า"
PLAN_SHEET = "รหัสสุ่ม"
MODEL_KEYS = ("M1", "M2", "M3")
MODES = {"ตัวแทนเดี่ยว": "single", "พหุตัวแทน": "multi"}
PROGRAMS = ("S1", "S2", "S3")
RUNS = (1, 2, 3)
EXPECTED_ROWS = len(MODEL_KEYS) * len(MODES) * len(PROGRAMS) * len(RUNS)
MAX_ATTEMPTS = 2  # the protocol allows one re-run of a failed run

# Same job kinds per mode as the phase-1 relock script.
STEPS: dict[str, list[tuple[str, dict[str, Any] | None, list[str]]]] = {
    "single": [
        ("/needs/run", None, ["single_needs"]),
        ("/plos/run", {}, ["single_plos"]),
        ("/plos/report/run", None, ["plo_report"]),
    ],
    "multi": [
        ("/needs/run", None, ["skill_extraction", "need_combination"]),
        ("/plos/run", {}, ["plo_synthesis", "plo_review"]),
        ("/plos/report/run", None, ["plo_report"]),
    ],
}
IN_PROGRESS = ("pending", "running", "queued")

RUNS_CSV_HEADER = [
    "รหัส",
    "สถานะการรัน",
    "จำนวนครั้งที่รันใหม่",
    "program_id",
    "ร่าง PLOs (ข้อ)",
    "Token นำเข้า",
    "Token ส่งออก",
    "ค่าใช้จ่าย (USD)",
    "เวลา (วินาที)",
    "Token ทุกครั้งที่รัน (นำเข้า+ส่งออก)",
    "หมายเหตุ",
]
F1_SUMMARY_HEADER = [
    "รหัส",
    "PLOs เดิม (ข้อ)",
    "ร่าง PLOs (ข้อ)",
    "คู่ที่จับได้ (จากโปรแกรม)",
    "Coverage",
    "Precision",
    "F1",
]


class PlanError(ValueError):
    """The workbook plan or a CLI argument is unusable."""


# ----------------------------------------------------------------- output dir


def ensure_out(out: Path) -> Path:
    """Create the private output dir with a `.gitignore` of `*`."""
    out.mkdir(parents=True, exist_ok=True)
    ignore = out / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    return out


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


# ------------------------------------------------------------------------ plan


def _model_id(cell_text: str) -> str:
    """`z-ai/glm-5.3-flash (OpenRouter)` -> `z-ai/glm-5.3-flash`."""
    return cell_text.split(" (", 1)[0].strip()


def read_plan(workbook: Path) -> list[dict[str, Any]]:
    """Read and validate the 54-row plan from sheet `รหัสสุ่ม`."""
    import openpyxl

    wb = openpyxl.load_workbook(workbook, data_only=False)
    if SETTINGS_SHEET not in wb.sheetnames or PLAN_SHEET not in wb.sheetnames:
        raise PlanError(f"workbook needs sheets `{SETTINGS_SHEET}` and `{PLAN_SHEET}`")
    settings_ws = wb[SETTINGS_SHEET]
    model_texts: dict[str, str] = {}
    for offset, key in enumerate(MODEL_KEYS):
        text = settings_ws.cell(row=3 + offset, column=2).value
        if not isinstance(text, str) or not text.strip():
            raise PlanError(f"`{SETTINGS_SHEET}` B{3 + offset} (model {key}) is empty")
        model_texts[key] = text.strip()
    formula = re.compile(rf"^=\s*{re.escape(SETTINGS_SHEET)}!\$?B\$?([345])$")

    def model_key(cell: object) -> str:
        if isinstance(cell, str):
            text = cell.strip()
            if (m := formula.match(text)) is not None:
                return MODEL_KEYS[int(m.group(1)) - 3]
            for key, full in model_texts.items():
                if text == full or text == _model_id(full):
                    return key
        raise PlanError(f"unrecognised model cell: {cell!r}")

    rows: list[dict[str, Any]] = []
    plan_ws = wb[PLAN_SHEET]
    for r in plan_ws.iter_rows(min_row=2, values_only=True):
        order = r[0]
        if isinstance(order, float) and order.is_integer():
            order = int(order)
        if not isinstance(order, int) or isinstance(order, bool):
            continue  # footer note or blank row
        mode_text = str(r[3]).strip() if r[3] is not None else ""
        if mode_text not in MODES:
            raise PlanError(f"row {order}: unknown mode {mode_text!r}")
        program = str(r[4]).strip() if r[4] is not None else ""
        if program not in PROGRAMS:
            raise PlanError(f"row {order}: unknown program {program!r}")
        try:
            run = int(r[5])
        except (TypeError, ValueError):
            raise PlanError(f"row {order}: run is not a number: {r[5]!r}") from None
        if run not in RUNS:
            raise PlanError(f"row {order}: run {run} not in {RUNS}")
        key = model_key(r[2])
        rows.append(
            {
                "code": str(r[1]).strip() if r[1] is not None else "",
                "order": order,
                "model_key": key,
                "model_id": _model_id(model_texts[key]),
                "mode": MODES[mode_text],
                "program": program,
                "run": run,
                "recheck": bool(r[6]) if len(r) > 6 and r[6] is not None else False,
            }
        )
    if len(rows) != EXPECTED_ROWS:
        raise PlanError(f"plan has {len(rows)} rows, expected {EXPECTED_ROWS}")
    codes = [row["code"] for row in rows]
    if any(not c for c in codes) or len(set(codes)) != len(codes):
        raise PlanError("plan codes must be non-empty and unique")
    combos = [(r["model_key"], r["mode"], r["program"], r["run"]) for r in rows]
    if len(set(combos)) != len(combos):
        raise PlanError("a (model, mode, program, run) combination appears twice")
    expected = {
        (k, m, p, n) for k in MODEL_KEYS for m in MODES.values() for p in PROGRAMS for n in RUNS
    }
    missing = sorted(expected - set(combos))
    if missing:
        raise PlanError(f"plan is missing combinations, first: {missing[0]}")
    return rows


def write_plan_csv(out: Path, rows: list[dict[str, Any]]) -> None:
    header = ["code", "order", "model_key", "model_id", "mode", "program", "run", "recheck"]
    write_csv(out / "plan.csv", header, [[r[h] for h in header] for r in rows])


def parse_pairs(items: list[str], label: str) -> dict[str, str]:
    """Parse `S1=value` items into a dict; a bad form or a repeated key is an error."""
    pairs: dict[str, str] = {}
    for item in items:
        key, sep, value = item.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or key not in PROGRAMS or not value:
            raise PlanError(f"{label} must look like S1=value with S1..S3, got {item!r}")
        if key in pairs:
            raise PlanError(f"{label} {key} given twice")
        pairs[key] = value
    return pairs


def select_rows(
    rows: list[dict[str, Any]], models: list[str] | None, codes: list[str] | None
) -> list[dict[str, Any]]:
    if models:
        bad = [m for m in models if m not in MODEL_KEYS]
        if bad:
            raise PlanError(f"unknown model key(s): {', '.join(bad)}")
        rows = [r for r in rows if r["model_key"] in models]
    if codes:
        known = {r["code"] for r in rows}
        bad = [c for c in codes if c not in known]
        if bad:
            raise PlanError(f"code(s) not in the plan selection: {', '.join(bad)}")
        rows = [r for r in rows if r["code"] in codes]
    return rows


# ------------------------------------------------------------------------- DSN


def swap_db(dsn: str, db: str) -> str:
    """Replace the database name in a DSN; driver, credentials and query stay."""
    if not DB_NAME_RE.fullmatch(db):
        raise ValueError(f"database name {db!r} must match {DB_NAME_RE.pattern}")
    parts = urlsplit(dsn)
    if not parts.scheme or not parts.netloc:
        # Never echo the DSN: it carries the password.
        raise ValueError("the configured database DSN is not a URL")
    return urlunsplit(parts._replace(path=f"/{db}"))


def sync_dsn(dsn: str) -> str:
    return dsn.replace("+asyncpg", "", 1)


def configured_dsn() -> str:
    from curriculum_agent.config import settings

    return settings.postgres_dsn


# ------------------------------------------------------------- backend process


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex(("127.0.0.1", port)) == 0


def backend_env(
    db: str,
    port: int,
    *,
    provider: str | None = None,
    model_id: str | None = None,
    base: dict[str, str] | None = None,
) -> dict[str, str]:
    """Environment for a backend child; the DSN reaches it only through here."""
    env = dict(os.environ if base is None else base)
    env["POSTGRES_DSN"] = swap_db(configured_dsn(), db)
    env["API_PORT"] = str(port)
    env["API_RELOAD"] = "false"
    env["PYTHONIOENCODING"] = "utf-8"
    if model_id is not None:
        env["LLM_CACHE_ENABLED"] = "false"
        env["PIPELINE_PROVIDER"] = provider or ""
        env["PIPELINE_MODEL"] = model_id
    return env


def mismatched_slots(slots: list[list[str]], provider: str, model_id: str) -> list[str]:
    """Enabled slots that do not resolve to (provider, model_id), as readable strings."""
    return [
        f"{label}: {prov}/{model}"
        for label, prov, model in slots
        if prov and (prov != provider or model != model_id)
    ]


def resolve_slots(env: dict[str, str]) -> list[list[str]]:
    """Ask a child process which (slot, provider, model) the backend would use."""
    code = "import json; from curriculum_agent.llm import _slots; print(json.dumps(_slots()))"
    proc = subprocess.run(
        [sys.executable, "-c", code], env=env, cwd=ROOT, capture_output=True, text=True
    )
    if proc.returncode != 0:
        # Settings errors can quote input values; show nothing from the child.
        raise SystemExit(f"could not resolve the LLM slots (child exit {proc.returncode})")
    last = [ln for ln in proc.stdout.splitlines() if ln.strip()][-1]
    return [list(map(str, s)) for s in json.loads(last)]


def guard_model(env: dict[str, str], provider: str, model_id: str) -> None:
    bad = mismatched_slots(resolve_slots(env), provider, model_id)
    if bad:
        raise SystemExit(
            "slots do not resolve to the planned model; aborting before any run: " + "; ".join(bad)
        )


class Backend:
    """The API as a child process; always stopped on exit, Ctrl+C included."""

    def __init__(self, env: dict[str, str], log_path: Path, port: int) -> None:
        self.env, self.log_path, self.port = env, log_path, port
        self.proc: subprocess.Popen[bytes] | None = None
        self._log: Any = None

    def __enter__(self) -> Backend:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = self.log_path.open("wb")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "curriculum_agent.api"],
            env=self.env,
            cwd=ROOT,
            stdout=self._log,
            stderr=subprocess.STDOUT,
        )
        return self

    def wait_healthy(self, timeout: float = 240.0) -> None:
        assert self.proc is not None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise SystemExit(f"backend exited early (code {self.proc.returncode}); see log")
            try:
                if httpx.get(f"http://127.0.0.1:{self.port}/health", timeout=5).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(2)
        raise SystemExit("backend did not become healthy in time; see log")

    def __exit__(self, *exc: object) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self._log is not None:
            self._log.close()


def make_client(port: int) -> httpx.Client:
    from curriculum_agent.config import settings

    headers = {"X-API-Key": settings.api_key.get_secret_value()} if settings.api_key else {}
    return httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=120, headers=headers)


# --------------------------------------------------------------------- one run


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _span(job: dict[str, Any]) -> float:
    a = datetime.fromisoformat(job["created_at"])
    b = datetime.fromisoformat(job["finished_at"]) if job.get("finished_at") else a
    return round((b - a).total_seconds(), 1)


def wait_kind(
    client: httpx.Client,
    program_id: str,
    kind: str,
    *,
    timeout: float,
    poll_interval: float,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any] | None:
    """Poll the program's jobs until one of `kind` is no longer in progress."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            jobs = client.get(f"/programs/{program_id}/jobs/").json()
        except (httpx.HTTPError, ValueError):
            jobs = []
        job = next((j for j in jobs if j.get("kind") == kind), None)
        if job is not None and job.get("status") not in IN_PROGRESS:
            return job
        if time.monotonic() >= deadline:
            return None
        sleep(poll_interval)


def _get_json(client: httpx.Client, path: str, default: Any) -> Any:
    try:
        r = client.get(path)
        return r.json() if r.status_code < 300 else default
    except (httpx.HTTPError, ValueError):
        return default


def snapshot(client: httpx.Client, pid: str) -> dict[str, Any]:
    base = f"/programs/{pid}"
    return {
        "usage": _get_json(client, f"{base}/usage", {}),
        "evidence": _get_json(client, f"{base}/evidence/", []),
        "needs": _get_json(client, f"{base}/needs/", []),
        "plos": _get_json(client, f"{base}/plos/", []),
        "superseded": _get_json(client, f"{base}/plos/superseded", []),
        "report": _get_json(client, f"{base}/plos/report", None),
    }


def run_attempt(
    client: httpx.Client,
    base_id: str,
    mode: str,
    *,
    job_timeout: float,
    poll_interval: float,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One attempt: copy, run every step, wait every job. Returns (record, snapshot)."""
    started = _now()
    t0 = time.monotonic()
    pid: str | None = None
    failure: dict[str, Any] | None = None
    jobs: dict[str, Any] = {}
    try:
        r = client.post(
            f"/programs/{base_id}/copy", json={"mode": "evidence_only", "agent_mode": mode}
        )
        if r.status_code >= 300:
            failure = {"where": "copy", "status": r.status_code, "error_th": r.text[:300]}
        else:
            pid = r.json()["program_id"]
        for path, body, kinds in STEPS[mode] if failure is None else []:
            url = f"/programs/{pid}{path}"
            r = client.post(url) if body is None else client.post(url, json=body)
            if r.status_code >= 300:
                failure = {"where": path, "status": r.status_code, "error_th": r.text[:300]}
                break
            for kind in kinds:
                job = wait_kind(
                    client,
                    str(pid),
                    kind,
                    timeout=job_timeout,
                    poll_interval=poll_interval,
                    sleep=sleep,
                )
                if job is None:
                    jobs[kind] = {"timeout": True}
                    failure = {"where": kind, "status": "timeout", "error_th": None}
                    break
                jobs[kind] = {
                    "status": job["status"],
                    "seconds": _span(job),
                    "error_th": job.get("error_th"),
                    "result": job.get("result"),
                }
                if job["status"] != "succeeded":
                    failure = {
                        "where": kind,
                        "status": job["status"],
                        "error_th": job.get("error_th"),
                    }
                    break
            if failure is not None:
                break
    except httpx.HTTPError as exc:
        failure = {"where": "http", "status": type(exc).__name__, "error_th": None}
    snap = snapshot(client, pid) if pid else {}
    if failure is None and not snap.get("plos"):
        failure = {"where": "plos", "status": "empty", "error_th": None}
    snap = {"program_id": pid, "jobs": jobs, **snap}
    record = {
        "program_id": pid,
        "ok": failure is None,
        "failure": failure,
        "started_at": started,
        "finished_at": _now(),
        "wall_seconds": round(time.monotonic() - t0),
        "usage": (snap.get("usage") or {}).get("total", {}),
    }
    return record, snap


# ------------------------------------------------------------------ dumps, CSV


def load_dumps(out: Path) -> list[dict[str, Any]]:
    paths = sorted((out / "runs").glob("*.json"))
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths]


def cost_usd(usage: dict[str, Any], prices: dict[str, Any] | None, model_id: str) -> float | None:
    """Prompt and completion tokens at the model's price.

    Providers bill reasoning tokens inside `completion_tokens`, so adding
    `reasoning_tokens` here would count them twice; they stay in the dump only.
    """
    price = (prices or {}).get(model_id)
    if not price:
        return None
    return (
        usage.get("prompt_tokens", 0) * price["prompt_usd_per_mtok"] / 1e6
        + usage.get("completion_tokens", 0) * price["completion_usd_per_mtok"] / 1e6
    )


def _failure_note(attempts: list[dict[str, Any]]) -> str:
    notes = []
    for i, a in enumerate(attempts, start=1):
        f = a.get("failure")
        if f:
            notes.append(
                f"attempt {i}: {f.get('where')} {f.get('status')} {f.get('error_th') or ''}".strip()
            )
    return " | ".join(notes)


def write_runs_csv(out: Path, prices: dict[str, Any] | None = None) -> None:
    rows: list[list[Any]] = []
    for d in sorted(load_dumps(out), key=lambda d: d["code"]):
        attempts = d.get("attempts") or []
        last = attempts[-1] if attempts else {}
        usage = last.get("usage") or {}
        cost = cost_usd(usage, prices, (d.get("plan") or {}).get("model_id", ""))
        all_tokens = sum(
            (a.get("usage") or {}).get("prompt_tokens", 0)
            + (a.get("usage") or {}).get("completion_tokens", 0)
            for a in attempts
        )
        rows.append(
            [
                d["code"],
                "สำเร็จ" if d.get("ok") else "ล้มเหลว",
                max(len(attempts) - 1, 0),
                d.get("program_id") or "",
                len(d.get("plos") or []),
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0),
                "" if cost is None else f"{cost:.6f}",
                last.get("wall_seconds", ""),
                all_tokens,
                _failure_note(attempts),
            ]
        )
    write_csv(out / "runs.csv", RUNS_CSV_HEADER, rows)


def execute_rows(
    client: httpx.Client,
    rows: list[dict[str, Any]],
    bases: dict[str, str],
    out: Path,
    provider: str,
    *,
    job_timeout: float,
    poll_interval: float = 10.0,
    prices: dict[str, Any] | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    rerun_failed: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Run each row, resuming from dumps; write the dump and refresh runs.csv per row."""
    ensure_out(out)
    for row in rows:
        path = out / "runs" / f"{row['code']}.json"
        prior: list[dict[str, Any]] = []
        if path.exists():
            old = json.loads(path.read_text(encoding="utf-8"))
            if old.get("ok"):
                print(f"{row['code']} skip (ok)", flush=True)
                continue
            prior = old.get("attempts") or []
            if len(prior) >= max_attempts and not rerun_failed:
                print(f"{row['code']} skip (failed {len(prior)} times, kept as failed)", flush=True)
                continue
        budget = max_attempts if rerun_failed or not prior else max_attempts - len(prior)
        attempts = list(prior)
        snap: dict[str, Any] = {}
        for _ in range(budget):
            record, snap = run_attempt(
                client,
                bases[row["program"]],
                row["mode"],
                job_timeout=job_timeout,
                poll_interval=poll_interval,
                sleep=sleep,
            )
            attempts.append(record)
            if record["ok"]:
                break
        ok = bool(attempts and attempts[-1]["ok"])
        write_json_atomic(
            path,
            {
                "code": row["code"],
                "plan": row,
                "provider": provider,
                "ok": ok,
                "attempts": attempts,
                **snap,
            },
        )
        write_runs_csv(out, prices)
        usage = attempts[-1]["usage"]
        print(
            f"{row['code']} ok={ok} attempts={len(attempts)} plos={len(snap.get('plos') or [])}"
            f" prompt={usage.get('prompt_tokens', 0)}"
            f" completion={usage.get('completion_tokens', 0)}"
            f" wall={attempts[-1]['wall_seconds']}s",
            flush=True,
        )


def active_needs(needs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [n for n in needs if not n.get("merged_into") and not n.get("excluded_at")]


def export_blind(out: Path) -> dict[str, tuple[int, int]]:
    """Write blind/C_SMART.csv and blind/needs.csv from ok dumps; return counts per code."""
    smart: list[list[Any]] = []
    needs: list[list[Any]] = []
    counts: dict[str, tuple[int, int]] = {}
    for d in sorted(load_dumps(out), key=lambda d: d["code"]):
        if not d.get("ok"):
            continue
        plos = d.get("plos") or []
        active = active_needs(d.get("needs") or [])
        smart += [[d["code"], i, p["statement_th"]] for i, p in enumerate(plos, start=1)]
        needs += [[d["code"], i, n["statement_th"]] for i, n in enumerate(active, start=1)]
        counts[d["code"]] = (len(plos), len(active))
    write_csv(out / "blind" / "C_SMART.csv", ["รหัส", "PLO ข้อที่", "ข้อความร่าง PLO"], smart)
    write_csv(out / "blind" / "needs.csv", ["รหัส", "Need ข้อที่", "ข้อความ Need"], needs)
    return counts


def load_prices(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    for model, p in data.items():
        if not {"prompt_usd_per_mtok", "completion_usd_per_mtok"} <= set(p):
            raise PlanError(
                f"prices for {model} need prompt_usd_per_mtok and completion_usd_per_mtok"
            )
    return data


# -------------------------------------------------------------------- commands


def cmd_init_db(args: argparse.Namespace) -> int:
    import psycopg
    from psycopg import sql

    target = swap_db(configured_dsn(), args.db)
    admin = swap_db(sync_dsn(configured_dsn()), "postgres")
    try:
        with psycopg.connect(admin, autocommit=True) as conn:
            exists = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (args.db,)
            ).fetchone()
            if exists is None:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(args.db)))
    except psycopg.Error as exc:
        raise SystemExit(
            f"could not reach postgres ({type(exc).__name__}); are the services up?"
        ) from None
    print(f"database {args.db}: {'already existed' if exists else 'created'}", flush=True)
    migrate(target)
    print(f"database {args.db}: migrated to head", flush=True)
    return 0


def migrate(url: str) -> None:
    """`alembic -x url=<url> upgrade head`, in this process.

    In-process rather than a child, so the URL (it carries the password) never
    appears on a command line where the process list would show it.
    """
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.cmd_opts = argparse.Namespace(x=[f"url={url}"])
    try:
        command.upgrade(cfg, "head")
    except Exception as exc:
        # The exception text can quote the URL; name the type only.
        raise SystemExit(f"alembic upgrade failed ({type(exc).__name__})") from None


def cmd_serve(args: argparse.Namespace) -> int:
    if port_in_use(args.port):
        raise SystemExit(f"port {args.port} is already in use; stop that backend first")
    env = backend_env(args.db, args.port)
    print(
        f"backend on http://127.0.0.1:{args.port} using database {args.db}; Ctrl+C stops",
        flush=True,
    )
    try:
        return subprocess.call([sys.executable, "-m", "curriculum_agent.api"], cwd=ROOT, env=env)
    except KeyboardInterrupt:
        return 0


def cmd_run(args: argparse.Namespace) -> int:
    out = ensure_out(args.out)
    plan = read_plan(args.workbook)
    write_plan_csv(out, plan)
    models = args.models.split(",") if args.models else None
    codes = args.codes.split(",") if args.codes else None
    rows = select_rows(plan, models, codes)
    if not rows:
        raise SystemExit("nothing selected")
    bases = parse_pairs(args.base, "--base")
    need = sorted({r["program"] for r in rows} - set(bases))
    if need:
        raise SystemExit(f"--base missing for: {', '.join(need)}")
    prices = load_prices(args.prices)
    for key in MODEL_KEYS:
        group = [r for r in rows if r["model_key"] == key]
        if not group:
            continue
        model_id = group[0]["model_id"]
        print(f"== {key}: {len(group)} run(s)", flush=True)
        env = backend_env(args.db, args.port, provider=args.provider, model_id=model_id)
        guard_model(env, args.provider, model_id)
        if port_in_use(args.port):
            raise SystemExit(f"port {args.port} is already in use; stop that backend first")
        with Backend(env, out / "logs" / f"backend-{key}.log", args.port) as backend:
            backend.wait_healthy()
            with make_client(args.port) as client:
                for program in sorted({r["program"] for r in group}):
                    pid = bases[program]
                    if client.get(f"/programs/{pid}").status_code != 200:
                        raise SystemExit(f"base program for {program} not found in the database")
                    ev = _get_json(client, f"/programs/{pid}/evidence/", [])
                    if not ev:
                        raise SystemExit(f"base program for {program} has no evidence")
                execute_rows(
                    client,
                    group,
                    bases,
                    out,
                    args.provider,
                    job_timeout=args.job_timeout,
                    prices=prices,
                    rerun_failed=args.rerun_failed,
                )
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    ensure_out(args.out)
    counts = export_blind(args.out)
    for code, (n_plo, n_need) in counts.items():
        print(f"{code}: {n_plo} PLOs, {n_need} active Needs")
    print(f"wrote {args.out / 'blind'}")
    return 0


def _load_f1() -> Any:
    spec = importlib.util.spec_from_file_location(
        "phase2_f1", Path(__file__).with_name("phase2_f1.py")
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cmd_f1(args: argparse.Namespace) -> int:
    ensure_out(args.out)
    refs = parse_pairs(args.refs, "--refs")
    f1mod = _load_f1()
    rows: list[list[Any]] = []
    for d in sorted(load_dumps(args.out), key=lambda d: d["code"]):
        if not d.get("ok"):
            continue
        program = d["plan"]["program"]
        if program not in refs:
            raise SystemExit(f"--refs missing for {program}")
        dump_path = args.out / "runs" / f"{d['code']}.json"
        r = f1mod.score(dump_path, Path(refs[program]), args.threshold, args.out / "f1" / d["code"])
        c = r["counts"]
        rows.append(
            [
                d["code"],
                c["reference_plos"],
                c["draft_plos"],
                c["matched_pairs"],
                r["coverage"],
                r["precision"],
                r["f1"],
            ]
        )
    write_csv(args.out / "f1" / "summary.csv", F1_SUMMARY_HEADER, rows)
    print(f"wrote {args.out / 'f1' / 'summary.csv'} ({len(rows)} runs)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser, db: bool = False) -> None:
        p.add_argument("--out", type=Path, default=DEFAULT_OUT)
        if db:
            p.add_argument("--db", default=DEFAULT_DB)

    p = sub.add_parser("init-db", help="create and migrate the research database")
    common(p, db=True)
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("serve", help="start the backend on the research database")
    common(p, db=True)
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("run", help="execute the planned runs")
    common(p, db=True)
    p.add_argument("--workbook", type=Path, required=True)
    p.add_argument("--base", action="append", default=[], help="S1=program_id (repeat per program)")
    p.add_argument("--port", type=int, default=8021)
    p.add_argument("--provider", default="openrouter")
    p.add_argument("--models", help="comma list of M1,M2,M3")
    p.add_argument("--codes", help="comma list of codes, e.g. X01,X07")
    p.add_argument("--prices", type=Path, help="JSON of USD per million tokens per model id")
    p.add_argument("--job-timeout", type=float, default=7200)
    p.add_argument(
        "--rerun-failed", action="store_true", help="give a twice-failed run a fresh budget"
    )
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("export", help="write the blind CSVs")
    common(p)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("f1", help="score ok dumps against reference PLOs")
    common(p)
    p.add_argument("--refs", action="append", default=[], help="S1=PATH (repeat per program)")
    p.add_argument("--threshold", type=float, required=True)
    p.set_defaults(func=cmd_f1)
    return ap


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (PlanError, ValueError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    sys.exit(main())
