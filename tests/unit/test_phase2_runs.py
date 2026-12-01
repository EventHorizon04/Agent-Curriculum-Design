from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path
from typing import Any

import httpx
import openpyxl
import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("phase2_runs", ROOT / "scripts" / "phase2_runs.py")
assert _spec is not None and _spec.loader is not None
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)

MODEL_CELLS = [
    "z-ai/glm-5.3-flash (OpenRouter)",
    "qwen/qwen3.8-flash (OpenRouter)",
    "deepseek/deepseek-v4.1-flash-1017 (OpenRouter)",
]
MODE_TH = {"single": "ตัวแทนเดี่ยว", "multi": "พหุตัวแทน"}


def _combos() -> list[tuple[int, str, int, str]]:
    return [
        (k, m, p, n)
        for k in range(3)
        for m in ("single", "multi")
        for p in range(1, 4)
        for n in (1, 2, 3)
    ]


def make_workbook(path: Path, *, mutate: Any = None, literal_first: bool = False) -> Path:
    wb = openpyxl.Workbook()
    st = wb.active
    st.title = "ตั้งค่า"
    for i, text in enumerate(MODEL_CELLS):
        st.cell(row=3 + i, column=2, value=text)
    ws = wb.create_sheet("รหัสสุ่ม")
    ws.append(["ลำดับ", "รหัส", "แบบจำลอง", "รูปแบบ", "หลักสูตร", "รอบ", "สุ่มตรวจซ้ำ"])
    rows = []
    for i, (k, m, p, n) in enumerate(_combos(), start=1):
        model = f"=ตั้งค่า!$B${3 + k}"
        if literal_first and i == 1:
            model = MODEL_CELLS[k]
        rows.append(
            [i, f"X{i:02d}", model, MODE_TH[m], f"S{p}", n, "ตรวจซ้ำ" if i % 5 == 0 else None]
        )
    if mutate:
        mutate(rows)
    for r in rows:
        ws.append(r)
    ws.append([None] * 7)
    ws.append(["note text"])
    wb.save(path)
    return path


# ------------------------------------------------------------------------ plan


def test_plan_maps_model_mode_program_run(tmp_path: Path) -> None:
    rows = pr.read_plan(make_workbook(tmp_path / "w.xlsx"))
    assert len(rows) == 54
    first = rows[0]
    assert first["model_key"] == "M1" and first["model_id"] == "z-ai/glm-5.3-flash"
    assert (first["mode"], first["program"], first["run"]) == ("single", "S1", 1)
    last = rows[-1]
    assert last["model_key"] == "M3" and last["model_id"] == "deepseek/deepseek-v4.1-flash-1017"
    assert last["mode"] == "multi" and last["program"] == "S3" and last["run"] == 3
    assert rows[4]["recheck"] is True and rows[0]["recheck"] is False


def test_plan_accepts_literal_model_value(tmp_path: Path) -> None:
    rows = pr.read_plan(make_workbook(tmp_path / "w.xlsx", literal_first=True))
    assert rows[0]["model_key"] == "M1"


def test_plan_rejects_unknown_mode(tmp_path: Path) -> None:
    def mutate(rows: list[list[Any]]) -> None:
        rows[3][3] = "อื่นๆ"

    with pytest.raises(pr.PlanError, match="unknown mode"):
        pr.read_plan(make_workbook(tmp_path / "w.xlsx", mutate=mutate))


def test_plan_rejects_duplicate_code(tmp_path: Path) -> None:
    def mutate(rows: list[list[Any]]) -> None:
        rows[1][1] = rows[0][1]

    with pytest.raises(pr.PlanError, match="unique"):
        pr.read_plan(make_workbook(tmp_path / "w.xlsx", mutate=mutate))


def test_plan_rejects_missing_combination(tmp_path: Path) -> None:
    def mutate(rows: list[list[Any]]) -> None:
        rows[1][5] = rows[0][5]  # same combo twice, another missing

    with pytest.raises(pr.PlanError):
        pr.read_plan(make_workbook(tmp_path / "w.xlsx", mutate=mutate))


def test_plan_rejects_53_rows(tmp_path: Path) -> None:
    def mutate(rows: list[list[Any]]) -> None:
        rows.pop()

    with pytest.raises(pr.PlanError, match="53"):
        pr.read_plan(make_workbook(tmp_path / "w.xlsx", mutate=mutate))


# ------------------------------------------------------------------------- DSN


def test_swap_db_keeps_driver_and_query() -> None:
    dsn = "postgresql+asyncpg://user:s3cr%40t@localhost:5432/curriculum_agent?ssl=disable"
    out = pr.swap_db(dsn, "curriculum_phase2")
    assert out == "postgresql+asyncpg://user:s3cr%40t@localhost:5432/curriculum_phase2?ssl=disable"
    assert pr.sync_dsn(out).startswith("postgresql://")


def test_swap_db_rejects_bad_name_without_leaking_password() -> None:
    dsn = "postgresql+asyncpg://user:hunter2@localhost:5432/x"
    with pytest.raises(ValueError) as exc:
        pr.swap_db(dsn, "Bad-Name; drop")
    assert "hunter2" not in str(exc.value)
    with pytest.raises(ValueError) as exc2:
        pr.swap_db("hunter2", "ok_name")
    assert "hunter2" not in str(exc2.value)


def test_parse_pairs() -> None:
    assert pr.parse_pairs(["S1=a", "S2=b"], "--base") == {"S1": "a", "S2": "b"}
    for bad in (["S1"], ["S9=x"], ["S1="]):
        with pytest.raises(pr.PlanError):
            pr.parse_pairs(bad, "--base")
    with pytest.raises(pr.PlanError, match="twice"):
        pr.parse_pairs(["S1=a", "S1=b"], "--base")


def test_mismatched_slots_names_only_enabled_differing_slots() -> None:
    slots = [
        ["extraction", "openrouter", "m/x"],
        ["clustering", "openrouter", "m/other"],
        ["validation", "", ""],  # disabled
        ["plo_review", "ollama", "m/x"],
    ]
    bad = pr.mismatched_slots(slots, "openrouter", "m/x")
    assert bad == ["clustering: openrouter/m/other", "plo_review: ollama/m/x"]


# ------------------------------------------------------------------- fake API


class FakeApi:
    """Just enough of the backend for run_attempt."""

    def __init__(self, fail_jobs: list[tuple[int, str]] | None = None, plos: int = 3) -> None:
        self.fail_jobs = fail_jobs or []  # (copy number, kind) that fail
        self.plos = plos
        self.copies = 0
        self.modes: dict[str, str] = {}
        self.jobs: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[tuple[str, str]] = []

    def _add_jobs(self, pid: str, kinds: list[str]) -> None:
        n = int(pid.rsplit("-", 1)[1])
        for kind in kinds:
            failed = (n, kind) in self.fail_jobs
            self.jobs[pid].insert(
                0,
                {
                    "kind": kind,
                    "status": "failed" if failed else "succeeded",
                    "error_th": "พัง" if failed else None,
                    "result": {"k": kind},
                    "created_at": "2026-12-01T10:00:00+00:00",
                    "finished_at": "2026-12-01T10:00:05+00:00",
                },
            )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append((method, path))
        parts = path.strip("/").split("/")  # programs, pid, ...
        if method == "POST" and path.endswith("/copy"):
            body = json.loads(request.content)
            self.copies += 1
            pid = f"run-{self.copies}"
            self.modes[pid] = body["agent_mode"]
            self.jobs[pid] = []
            return httpx.Response(200, json={"program_id": pid})
        pid = parts[1]
        mode = self.modes[pid]
        if method == "POST" and path.endswith("/needs/run"):
            self._add_jobs(
                pid,
                ["single_needs"] if mode == "single" else ["skill_extraction", "need_combination"],
            )
            return httpx.Response(202, json={})
        if method == "POST" and path.endswith("/plos/run"):
            assert json.loads(request.content) == {}
            self._add_jobs(
                pid, ["single_plos"] if mode == "single" else ["plo_synthesis", "plo_review"]
            )
            return httpx.Response(202, json={})
        if method == "POST" and path.endswith("/plos/report/run"):
            self._add_jobs(pid, ["plo_report"])
            return httpx.Response(202, json={})
        if path.endswith("/jobs/"):
            return httpx.Response(200, json=self.jobs[pid])
        if path.endswith("/usage"):
            return httpx.Response(
                200,
                json={
                    "total": {"prompt_tokens": 100, "completion_tokens": 40, "reasoning_tokens": 10}
                },
            )
        if path.endswith("/evidence/"):
            return httpx.Response(200, json=[{"evidence_id": "e1"}])
        if path.endswith("/needs/"):
            return httpx.Response(200, json=[{"need_id": "n1", "statement_th": "ต้องการ"}])
        if path.endswith("/plos/superseded"):
            return httpx.Response(200, json=[])
        if path.endswith("/plos/report"):
            return httpx.Response(404, json={"detail": "none"})
        if path.endswith("/plos/"):
            plos = [{"plo_id": f"PLO{i}", "statement_th": f"ผลลัพธ์ {i}"} for i in range(self.plos)]
            return httpx.Response(200, json=plos)
        return httpx.Response(404)


def client_for(api: FakeApi) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(api), base_url="http://test")


def attempt(api: FakeApi, mode: str) -> tuple[dict[str, Any], dict[str, Any]]:
    with client_for(api) as c:
        return pr.run_attempt(
            c, "base", mode, job_timeout=1, poll_interval=0, sleep=lambda _s: None
        )


@pytest.mark.parametrize("mode", ["single", "multi"])
def test_attempt_success(mode: str) -> None:
    rec, snap = attempt(FakeApi(), mode)
    assert rec["ok"] is True and rec["failure"] is None
    assert rec["usage"]["prompt_tokens"] == 100
    expected = {kind for _, _, kinds in pr.STEPS[mode] for kind in kinds}
    assert set(snap["jobs"]) == expected
    assert len(snap["plos"]) == 3 and snap["report"] is None and snap["superseded"] == []


def test_attempt_failed_job_records_reason() -> None:
    rec, snap = attempt(FakeApi(fail_jobs=[(1, "need_combination")]), "multi")
    assert rec["ok"] is False
    assert rec["failure"] == {"where": "need_combination", "status": "failed", "error_th": "พัง"}
    assert "plo_synthesis" not in snap["jobs"]


def test_attempt_zero_plos_is_not_ok() -> None:
    rec, _ = attempt(FakeApi(plos=0), "single")
    assert rec["ok"] is False and rec["failure"]["where"] == "plos"


def test_attempt_timeout() -> None:
    api = FakeApi()
    orig = api._add_jobs

    def stuck(pid: str, kinds: list[str]) -> None:
        orig(pid, kinds)
        api.jobs[pid][0]["status"] = "running"

    api._add_jobs = stuck  # type: ignore[method-assign]
    with client_for(api) as c:
        rec, _ = pr.run_attempt(c, "base", "single", job_timeout=0.02, poll_interval=0.001)
    assert rec["ok"] is False and rec["failure"]["status"] == "timeout"


def test_copy_http_error_is_start_failure() -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(409, text="busy")),
        base_url="http://test",
    )
    rec, _ = pr.run_attempt(client, "base", "single", job_timeout=1, poll_interval=0)
    assert rec["failure"] == {"where": "copy", "status": 409, "error_th": "busy"}


ROW = {
    "code": "X01",
    "order": 1,
    "model_key": "M1",
    "model_id": "m/x",
    "mode": "multi",
    "program": "S1",
    "run": 1,
    "recheck": False,
}


def run_rows(api: FakeApi, out: Path, rows: list[dict[str, Any]] | None = None, **kw: Any) -> None:
    with client_for(api) as c:
        pr.execute_rows(
            c, rows or [ROW], {"S1": "base"}, out, "openrouter",
            job_timeout=1, poll_interval=0, sleep=lambda _s: None, **kw,
        )  # fmt: skip


def read_runs(out: Path) -> list[dict[str, str]]:
    with (out / "runs.csv").open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_fail_once_then_succeed(tmp_path: Path) -> None:
    api = FakeApi(fail_jobs=[(1, "plo_review")])
    run_rows(api, tmp_path)
    dump = json.loads((tmp_path / "runs" / "X01.json").read_text(encoding="utf-8"))
    assert dump["ok"] is True and len(dump["attempts"]) == 2
    assert dump["attempts"][0]["ok"] is False and dump["program_id"] == "run-2"
    row = read_runs(tmp_path)[0]
    assert row["สถานะการรัน"] == "สำเร็จ" and row["จำนวนครั้งที่รันใหม่"] == "1"
    assert row["Token ทุกครั้งที่รัน (นำเข้า+ส่งออก)"] == "280"
    assert "plo_review" in row["หมายเหตุ"]


def test_two_failures_stay_failed_and_are_not_rerun(tmp_path: Path) -> None:
    api = FakeApi(fail_jobs=[(1, "plo_review"), (2, "plo_review"), (3, "plo_review")])
    run_rows(api, tmp_path)
    assert api.copies == 2
    assert read_runs(tmp_path)[0]["สถานะการรัน"] == "ล้มเหลว"
    run_rows(api, tmp_path)  # resume: budget spent
    assert api.copies == 2
    run_rows(api, tmp_path, rerun_failed=True)  # fresh budget: copy 3 fails, copy 4 passes
    assert api.copies == 4


def test_resume_skips_ok_dump_and_reruns_not_ok(tmp_path: Path) -> None:
    api = FakeApi()
    run_rows(api, tmp_path)
    assert api.copies == 1
    run_rows(api, tmp_path)
    assert api.copies == 1  # ok dump skipped
    path = tmp_path / "runs" / "X01.json"
    dump = json.loads(path.read_text(encoding="utf-8"))
    dump["ok"] = False
    dump["attempts"][0]["ok"] = False
    path.write_text(json.dumps(dump), encoding="utf-8")
    run_rows(api, tmp_path)
    assert api.copies == 2
    assert json.loads(path.read_text(encoding="utf-8"))["ok"] is True


# --------------------------------------------------------------- csv, export


def fake_dump(out: Path, code: str, *, ok: bool = True, optional: bool = False) -> None:
    plos = [{"plo_id": "P1", "statement_th": "หนึ่ง", "is_optional": False}]
    if optional:
        plos.append({"plo_id": "P2", "statement_th": "สอง", "is_optional": True})
    needs = [
        {"need_id": "n1", "statement_th": "ก"},
        {"need_id": "n2", "statement_th": "ข", "merged_into": "n9"},
        {"need_id": "n3", "statement_th": "ค", "excluded_at": "2026-12-01T00:00:00"},
    ]
    attempt_rec = {
        "ok": ok,
        "failure": None if ok else {"where": "plos", "status": "empty", "error_th": None},
        "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 500_000},
        "wall_seconds": 12,
    }
    pr.write_json_atomic(
        out / "runs" / f"{code}.json",
        {
            "code": code,
            "plan": {**ROW, "code": code, "model_id": "m/x", "program": "S2"},
            "ok": ok,
            "attempts": [attempt_rec],
            "program_id": f"pid-{code}",
            "plos": plos,
            "needs": needs,
        },
    )


def test_runs_csv_counts_optional_and_cost(tmp_path: Path) -> None:
    fake_dump(tmp_path, "X02", optional=True)
    fake_dump(tmp_path, "X01", ok=False)
    pr.write_runs_csv(tmp_path)
    rows = read_runs(tmp_path)
    assert [r["รหัส"] for r in rows] == ["X01", "X02"]
    assert rows[1]["ร่าง PLOs (ข้อ)"] == "2" and rows[1]["ค่าใช้จ่าย (USD)"] == ""
    assert rows[0]["สถานะการรัน"] == "ล้มเหลว" and "plos" in rows[0]["หมายเหตุ"]
    prices = {"m/x": {"prompt_usd_per_mtok": 0.2, "completion_usd_per_mtok": 1.0}}
    pr.write_runs_csv(tmp_path, prices)
    assert read_runs(tmp_path)[1]["ค่าใช้จ่าย (USD)"] == "0.700000"


def test_export_is_blind_and_active_only(tmp_path: Path) -> None:
    fake_dump(tmp_path, "X02", optional=True)
    fake_dump(tmp_path, "X01", ok=False)
    counts = pr.export_blind(tmp_path)
    assert counts == {"X02": (2, 1)}
    for name in ("C_SMART.csv", "needs.csv"):
        text = (tmp_path / "blind" / name).read_text(encoding="utf-8-sig")
        for banned in ("m/x", "multi", "single", "M1", "ตัวแทน"):
            assert banned not in text
    with (tmp_path / "blind" / "needs.csv").open(encoding="utf-8-sig", newline="") as f:
        needs = list(csv.reader(f))
    assert needs == [["รหัส", "Need ข้อที่", "ข้อความ Need"], ["X02", "1", "ก"]]
    with (tmp_path / "blind" / "C_SMART.csv").open(encoding="utf-8-sig", newline="") as f:
        smart = list(csv.reader(f))
    assert [r[:2] for r in smart[1:]] == [["X02", "1"], ["X02", "2"]]


def test_out_dir_gets_gitignore(tmp_path: Path) -> None:
    out = pr.ensure_out(tmp_path / "a" / "b")
    assert (out / ".gitignore").read_text(encoding="utf-8").strip() == "*"


def test_migrate_passes_url_in_process_and_hides_it_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command

    seen: dict[str, Any] = {}

    def fake_upgrade(cfg: Any, rev: str) -> None:
        seen["x"] = cfg.cmd_opts.x
        seen["rev"] = rev

    monkeypatch.setattr(command, "upgrade", fake_upgrade)
    url = "postgresql+asyncpg://u:s3cret@h:5432/curriculum_phase2"
    pr.migrate(url)
    assert seen == {"x": [f"url={url}"], "rev": "head"}

    def boom(cfg: Any, rev: str) -> None:
        raise RuntimeError(f"cannot connect to {url}")

    monkeypatch.setattr(command, "upgrade", boom)
    with pytest.raises(SystemExit) as exc:
        pr.migrate(url)
    assert "s3cret" not in str(exc.value)
