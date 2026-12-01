from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("phase2_f1", ROOT / "scripts" / "phase2_f1.py")
assert _spec is not None and _spec.loader is not None
f1mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(f1mod)


def test_matching_prefers_more_pairs_over_one_high_cosine_pair() -> None:
    # A weight-only assignment would take (0,0)=0.99 and leave one pair; the
    # method wants coverage, so the two lower pairs must win.
    sim = np.array([[0.99, 0.20], [0.20, 0.10]])
    pairs = f1mod.match_one_to_one(sim, threshold=0.15)
    assert len(pairs) == 2
    assert {(i, j) for i, j, _ in pairs} == {(0, 1), (1, 0)}


def test_matching_respects_the_threshold() -> None:
    sim = np.array([[0.80, 0.20], [0.30, 0.70]])
    pairs = f1mod.match_one_to_one(sim, threshold=0.75)
    assert pairs == [(0, 0, pytest.approx(0.80))]


def test_matching_is_one_to_one() -> None:
    sim = np.array([[0.90, 0.85, 0.10], [0.88, 0.86, 0.20]])
    pairs = f1mod.match_one_to_one(sim, threshold=0.50)
    rows = [i for i, _, _ in pairs]
    cols = [j for _, j, _ in pairs]
    assert len(rows) == len(set(rows)) == 2
    assert len(cols) == len(set(cols)) == 2


def test_matching_handles_more_drafts_than_references() -> None:
    sim = np.array([[0.90], [0.80], [0.20]])
    pairs = f1mod.match_one_to_one(sim, threshold=0.50)
    assert pairs == [(0, 0, pytest.approx(0.90))]


def test_matching_returns_nothing_when_every_pair_is_below_threshold() -> None:
    sim = np.array([[0.40, 0.45], [0.30, 0.20]])
    assert f1mod.match_one_to_one(sim, threshold=0.50) == []


def test_f1_score_is_the_harmonic_mean_of_coverage_and_precision() -> None:
    coverage, precision, f1 = f1mod.f1_score(matched=2, n_reference=4, n_draft=2)
    assert coverage == pytest.approx(0.5)
    assert precision == pytest.approx(1.0)
    assert f1 == pytest.approx(2 * 0.5 * 1.0 / 1.5)


def test_f1_score_with_no_matches_is_zero() -> None:
    assert f1mod.f1_score(matched=0, n_reference=4, n_draft=3) == (0.0, 0.0, 0.0)


def test_load_reference_reads_csv_and_json(tmp_path: Path) -> None:
    csv_path = tmp_path / "refs.csv"
    csv_path.write_text("ref_id,statement_th\nR1,หนึ่ง\nR2,สอง\n", encoding="utf-8")
    assert f1mod.load_reference(csv_path) == [("R1", "หนึ่ง"), ("R2", "สอง")]

    json_path = tmp_path / "refs.json"
    json_path.write_text(
        json.dumps([{"ref_id": "R1", "statement_th": "หนึ่ง"}], ensure_ascii=False),
        encoding="utf-8",
    )
    assert f1mod.load_reference(json_path) == [("R1", "หนึ่ง")]


def test_load_reference_rejects_duplicate_ids(tmp_path: Path) -> None:
    path = tmp_path / "refs.csv"
    path.write_text("ref_id,statement_th\nR1,หนึ่ง\nR1,สอง\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="not unique"):
        f1mod.load_reference(path)


def test_load_system_rejects_an_empty_plo_list(tmp_path: Path) -> None:
    path = tmp_path / "run.json"
    path.write_text(json.dumps({"program_id": "p", "plos": []}), encoding="utf-8")
    with pytest.raises(SystemExit, match="no non-empty"):
        f1mod.load_system(path)


def test_main_writes_the_row_that_the_sheet_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    system = tmp_path / "run.json"
    system.write_text(
        json.dumps(
            {
                "program_id": "S1",
                "plos": [
                    {"plo_id": "PLO1", "statement_th": "ก"},
                    {"plo_id": "PLO2", "statement_th": "ข"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reference = tmp_path / "refs.csv"
    reference.write_text("ref_id,statement_th\nR1,ก\nR2,ข\n", encoding="utf-8")

    vectors = np.array([[1.0, 0.0], [0.0, 1.0], [1.0, 0.0], [0.0, 1.0]])
    monkeypatch.setattr(f1mod, "embed", lambda texts: vectors)

    out = tmp_path / "out"
    code = f1mod.main(
        [
            "--system",
            str(system),
            "--reference",
            str(reference),
            "--threshold",
            "0.5",
            "--out",
            str(out),
        ]
    )
    assert code == 0

    row = json.loads((out / "row.json").read_text(encoding="utf-8"))
    assert row["counts"] == {"reference_plos": 2, "draft_plos": 2, "matched_pairs": 2}
    assert row["coverage"] == 1.0
    assert row["precision"] == 1.0
    assert row["f1"] == 1.0

    matches = (out / "matches.csv").read_text(encoding="utf-8-sig").splitlines()
    assert matches[0] == "system_plo_id,ref_id,cosine"
    assert len(matches) == 3


def test_main_rejects_a_threshold_outside_the_unit_interval(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="threshold"):
        f1mod.main(
            [
                "--system",
                str(tmp_path / "x.json"),
                "--reference",
                str(tmp_path / "y.csv"),
                "--threshold",
                "0",
                "--out",
                str(tmp_path),
            ]
        )
