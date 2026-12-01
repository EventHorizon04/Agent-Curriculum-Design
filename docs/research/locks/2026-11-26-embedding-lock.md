# Embedding lock record (2026-11-26)

This records the embedding instrument used for the phase-1 semantic-similarity threshold and, by the phase-2 method doc, for phase-2 F1. The designer confirmed `BAAI/bge-m3` on 2026-11-25. It is an **external measuring instrument**, not part of the system under test: no `src/` code imports an embedding model, which matches the phase-1 doc's "ไม่อยู่ในระบบ".

**Why a record.** The method doc requires the embedding model name and version to be fixed with the threshold (`ตั้งค่า`), and phase 2 must use the same model or F1 is not comparable. The HF cache's `refs/main` is mutable, so the revision is pinned explicitly rather than left to whatever the cache resolves to.

## Identity

| Field | Value |
|---|---|
| Model | `BAAI/bge-m3` |
| Revision | `5617a9f61b028005a4858fdac845db406aefb181` |
| Output | dense |
| Dimensions | 1024 |
| Max sequence | 8,192 tokens |
| Normalisation | L2, so cosine = dot product |
| Device | CPU |
| Source | local HF cache `~/.cache/huggingface/hub/models--BAAI--bge-m3`, `HF_HUB_OFFLINE=1` |

No download, no text leaves the machine, no API key involved.

## Runtime

| Package | Version |
|---|---|
| Python | 3.11.2 |
| sentence-transformers | 5.4.1 |
| torch | 2.11.0+cpu |
| transformers | 5.8.0 |
| numpy | 2.4.4 |

## Verification (2026-11-26)

- Re-encoding the first six labelled pairs reproduces the stored cosines: max absolute difference 0.00004, which is the 4-decimal rounding in `all_pairs.csv`.
- Encoding the same texts twice gives bit-identical vectors (max abs diff 0.0), so the measurement is deterministic on this machine.
- Vectors are unit length (max deviation from 1.0 = 1.2e-07, float32).

## What it produced

- 188 system × reference pairs scored across run 1 of each model × mode (6 sets, 47 system PLOs, 4 reference PLOs).
- Cosine range 0.45–0.83 across all pairs; the 30 drawn pairs span 0.5509–0.8268.
- Draw: up to 8 pairs per 0.1 band from 0.50, seed `20261125`. Bands 0.80–0.89 yielded 6, ≥0.90 yielded 0 because no pair reaches it.
- Deviations from the doc: 4 reference PLOs instead of 9 ("file 03"); 30 pairs instead of 30–50 because the high bands are thin; the workbook computes the threshold sweep in column **Q**, not "N54".

The local build manifest is `.scratch/phase1-model-runs/threshold/metadata.json` (gitignored, with sha256 of both CSVs). This file is the durable copy of the facts that matter.

## Reproduce

```powershell
uv run --no-project python -I .scratch/phase1-model-runs/scripts/threshold_pairs.py `
  .scratch/phase1-model-runs data/test_plo/Needs_to_PLO_TCISM.xlsx .scratch/phase1-model-runs/threshold
```

`threshold_pairs.py` passes `revision=EMBEDDING_REVISION`, so re-running with the same cache and seed rebuilds the same CSVs. If the cache is missing the pinned revision, the script fails rather than silently downloading another one.

Phase-2 F1 uses the same revision through `scripts/phase2_f1.py`:

```powershell
uv run --no-project python -I scripts/phase2_f1.py `
  --system <run.json> --reference <refs.csv> --threshold <ตั้งค่า B7> --out <dir>
```

It writes `matches.csv` (the audit trail of which draft matched which original PLO) and `row.json` (counts, coverage, precision, F1, input hashes) for `A_รายรอบ`: `matched_pairs` is typed into K; I (original PLOs, from `ตั้งค่า` B17:B19) and J (drafts, counted from `C_SMART`) are formulas and must equal the counts in `row.json`. The matcher takes the largest one-to-one matching above the threshold first, then the highest total cosine; a lower-cosine but larger matching wins because coverage asks how many original PLOs were reached at all.

## Change control

Changing the model, the revision, the normalisation or the dimension invalidates the threshold in `ตั้งค่า` B7 and every phase-2 F1 computed before the change. If a change is unavoidable, re-run the 30-pair sweep and record a new lock; do not mix values.
