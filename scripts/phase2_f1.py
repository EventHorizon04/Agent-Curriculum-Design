"""Phase-2 F1: match draft PLOs to the original PLOs with BGE-M3 + the phase-1 threshold.

Method (phase-2 doc, section 5):
    coverage  = matched pairs / number of original PLOs
    precision = matched pairs / number of draft PLOs
    F1        = harmonic mean of the two

The matching is one-to-one. A pair may only match when its cosine is at or above
the phase-1 threshold (sheet `ตั้งค่า` B7). Among all one-to-one matchings the
script picks the one with the most pairs first, then the highest total cosine;
a lower-cosine but larger matching wins, because coverage is about how many
original PLOs were reached at all. Ties are broken deterministically by the
assignment solver, so the same inputs give the same pairs.

Embedding is the same instrument the phase-1 threshold was measured with:
`BAAI/bge-m3`, dense, L2-normalised, cosine = dot, loaded offline from the local
HF cache at a pinned revision. Nothing is downloaded and no text leaves the
machine.

Inputs:
    --system     run dump JSON with a `plos` list of {plo_id, statement_th}
    --reference  CSV (ref_id,statement_th) or JSON list of the same
    --threshold  the locked value from `ตั้งค่า` B7
    --out        directory for matches.csv and row.json

Outputs (per run):
    matches.csv  system_plo_id, ref_id, cosine
    row.json     counts, coverage, precision, F1, and the input hashes

In `A_รายรอบ` only K (matched pairs) is typed. I (original PLOs, from `ตั้งค่า`
B17:B19) and J (drafts, counted from `C_SMART`) are formulas; check they equal
`counts.reference_plos` and `counts.draft_plos`, or the sheet's F1 will differ.
Every PLO in the dump counts as a draft, `is_optional` included.

Do not run this on S1-S3 before the designer's go-ahead: phase 2 measures F1 on
those programs, so touching them early leaks the test set. This script only
reads what you pass it; it does not read `data/` on its own.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import linear_sum_assignment

EMBEDDING_MODEL = "BAAI/bge-m3"
EMBEDDING_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"


def load_reference(path: Path) -> list[tuple[str, str]]:
    """Read reference PLOs from a CSV (ref_id,statement_th) or a JSON list."""
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        refs = [(str(r["ref_id"]).strip(), str(r["statement_th"]).strip()) for r in rows]
    elif path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        refs = [(str(r["ref_id"]).strip(), str(r["statement_th"]).strip()) for r in data]
    else:
        raise SystemExit(f"reference must be .csv or .json, got {path.suffix}")
    if not refs:
        raise SystemExit("reference file has no rows")
    if any(not rid or not text for rid, text in refs):
        raise SystemExit("every reference row needs a non-empty ref_id and statement_th")
    ids = [rid for rid, _ in refs]
    if len(set(ids)) != len(ids):
        raise SystemExit("reference ids are not unique")
    return refs


def load_system(path: Path) -> tuple[str, list[tuple[str, str]]]:
    """Read a run dump and return its program id and (plo_id, statement) list."""
    dump = json.loads(path.read_text(encoding="utf-8"))
    plos = dump.get("plos")
    if not isinstance(plos, list) or not plos:
        raise SystemExit(f"{path} has no non-empty `plos` list")
    rows = [(str(p["plo_id"]).strip(), str(p["statement_th"]).strip()) for p in plos]
    if any(not pid or not text for pid, text in rows):
        raise SystemExit("every PLO needs a non-empty plo_id and statement_th")
    return str(dump.get("program_id", "")), rows


def match_one_to_one(sim: np.ndarray, threshold: float) -> list[tuple[int, int, float]]:
    """Maximise pair count above `threshold`, then total cosine; one-to-one.

    `sim` is (drafts x references). Returns (draft_index, ref_index, cosine).
    """
    if sim.ndim != 2:
        raise ValueError("sim must be 2-D")
    allowed = sim >= threshold
    if not allowed.any():
        return []
    # Each allowed pair carries a bonus larger than any possible similarity
    # total, so the solver buys cardinality before it buys cosine.
    bonus = float(max(sim.shape)) + 1.0
    weight = np.where(allowed, sim + bonus, 0.0)
    rows, cols = linear_sum_assignment(-weight)
    return [
        (int(i), int(j), float(sim[i, j])) for i, j in zip(rows, cols, strict=True) if allowed[i, j]
    ]


def f1_score(matched: int, n_reference: int, n_draft: int) -> tuple[float, float, float]:
    """Return (coverage, precision, F1) for a one-to-one matching."""
    if n_reference <= 0 or n_draft <= 0:
        raise ValueError("counts must be positive")
    coverage = matched / n_reference
    precision = matched / n_draft
    f1 = 0.0 if coverage + precision == 0 else 2 * coverage * precision / (coverage + precision)
    return coverage, precision, f1


_MODEL: Any = None


def _load_model() -> Any:
    """Load the pinned BGE-M3 once per process; a 54-run batch reuses it."""
    global _MODEL
    if _MODEL is None:
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from sentence_transformers import SentenceTransformer

        _MODEL = SentenceTransformer(EMBEDDING_MODEL, device="cpu", revision=EMBEDDING_REVISION)
    return _MODEL


def embed(texts: list[str]) -> np.ndarray:
    """Encode with the pinned BGE-M3, offline, on CPU. Imported lazily."""
    return _load_model().encode(texts, normalize_embeddings=True, batch_size=16)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def score(system: Path, reference: Path, threshold: float, out: Path) -> dict[str, Any]:
    """Score one run dump against its reference PLOs; write the files, return the row."""
    if not 0.0 < threshold <= 1.0:
        raise SystemExit("--threshold must be in (0, 1]")

    program_id, drafts = load_system(system)
    refs = load_reference(reference)

    texts = [t for _, t in drafts] + [t for _, t in refs]
    vectors = embed(texts)
    sim = vectors[: len(drafts)] @ vectors[len(drafts) :].T

    pairs = match_one_to_one(sim, threshold)
    coverage, precision, f1 = f1_score(len(pairs), len(refs), len(drafts))

    out.mkdir(parents=True, exist_ok=True)
    with (out / "matches.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["system_plo_id", "ref_id", "cosine"])
        for i, j, cos in pairs:
            w.writerow([drafts[i][0], refs[j][0], round(cos, 4)])

    row = {
        "program_id": program_id,
        "system_file": str(system),
        "reference_file": str(reference),
        "threshold": threshold,
        "embedding": {
            "model": EMBEDDING_MODEL,
            "revision": EMBEDDING_REVISION,
            "dimensions": int(vectors.shape[1]),
        },
        "counts": {
            "reference_plos": len(refs),
            "draft_plos": len(drafts),
            "matched_pairs": len(pairs),
        },
        "coverage": round(coverage, 4),
        "precision": round(precision, 4),
        "f1": round(f1, 4),
        "hashes": {"system": sha256(system), "reference": sha256(reference)},
    }
    (out / "row.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"program {program_id or '(none)'} | refs {len(refs)} | drafts {len(drafts)}"
        f" | threshold {threshold}"
    )
    print(
        f"matched {len(pairs)} | coverage {coverage:.4f} | precision {precision:.4f} | F1 {f1:.4f}"
    )
    print(f"wrote {out / 'matches.csv'} and {out / 'row.json'}")
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--system", type=Path, required=True, help="run dump JSON with a `plos` list")
    ap.add_argument("--reference", type=Path, required=True, help="CSV or JSON of original PLOs")
    ap.add_argument("--threshold", type=float, required=True, help="locked value from ตั้งค่า B7")
    ap.add_argument("--out", type=Path, required=True, help="output directory")
    args = ap.parse_args(argv)

    score(args.system, args.reference, args.threshold, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
