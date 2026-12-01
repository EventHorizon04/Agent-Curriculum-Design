# Handoff: phase-1 similarity threshold (2026-11-25)

Picking this up? Read this file. Then read the designer's method doc for phase 1, section 7: `docs/research/วิธีดำเนินการระยะที่ 1 ปรับจูนและตรึงระบบ.pdf`. Then read `.scratch/phase1-model-runs/README.md`, which is local only.

## Where phase 1 stands

The method doc lists three phase-1 outputs:

| Phase-1 output | State |
|---|---|
| Prompts locked (single + multi) | Done. Tag `research-lock-phase1-r2-2026-11-16`. Record: `docs/research/locks/2026-11-16-phase1-relock.md`. |
| HITL, 8 items | Done. Excel sheet `ระยะ1_HITL` passes 8/8. |
| 3 LLMs × 2 modes pass | Done. GLM 5.3 flash, Qwen 3.8 flash and DeepSeek v4.1 flash-1017 each pass 3/3 in both modes. Report: `.scratch/reports/2026-11-19-stability-probes.md`. Excel `ระยะ1_จูน` rows 22–33. |
| **Semantic-similarity threshold** | **In progress.** The labelling set is in the sheet and is waiting for the researcher's labels. |

Branch: `feat/four-agent-pipeline`. Origin is at `d7c42b9` and everything up to there is pushed.

The two method PDFs in `docs/research/`, this file, the F1 smoke report, the embedding lock and `phase2_f1.py` with its test were committed on 2026-12-01 at the designer's request.

## The threshold work so far

This follows method doc section 7.

**Reference.** Sheet `PLO_from_Needs` of `data/test_plo/Needs_to_PLO_TCISM.xlsx` has **4 PLOs**. The doc expected "file 03" with 9.
- The designer confirmed that this sheet is the Thai–Chinese pilot's reference.
- The program input is the same one used in every phase-1 run (`program` in the copy DB).
- The stakeholder input is in sheet `Needsในเล่ม` of the same workbook.
- Record "4, not 9" as a deviation.

**System PLOs.** One set per model × mode, run 1 of each, 47 PLOs in total.
- GLM: multi `program-run-15`, single `program-run-12` (copy DB).
- Qwen and DeepSeek: the 2026-11-18 smoke runs.

**Embedding.** `BAAI/bge-m3`: dense vectors, normalised, cosine. It is loaded offline from the local HF cache (`~/.cache/huggingface/hub/models--BAAI--bge-m3`), so nothing is downloaded and no text leaves the machine.
- Pinned revision `5617a9f61b028005a4858fdac845db406aefb181`, 1024-dim, L2-normalised, 8,192-token limit, CPU. Runtime: sentence-transformers 5.4.1, torch 2.11.0+cpu, transformers 5.8.0, numpy 2.4.4.
- Verified 2026-11-26: re-encoding the first six labelled pairs reproduces the stored cosines (max |diff| 0.00004, i.e. 4-dp rounding); repeat-encode max abs diff 0.0.
- `threshold_pairs.py` now passes `revision=...` so the cache's mutable `refs/main` cannot change the numbers silently.
- Manifest with these facts plus sha256 of both CSVs: `threshold/metadata.json`.

**Draw.**
- All 188 pairs were scored. Cosine runs 0.45–0.83.
- Up to 8 pairs were drawn at random from each 0.1 band, starting at 0.50.
- Per band:

  | Band | Pairs drawn |
  |---|---|
  | 0.50–0.59 | 8 |
  | 0.60–0.69 | 8 |
  | 0.70–0.79 | 8 |
  | 0.80–0.89 | 6 (all there were) |
  | ≥0.90 | 0 (none exist) |

- That gives **30 pairs**. Order is shuffled with seed `20261125`.

**Excel.** File: OneDrive `Documents/ตารางบันทึกผล_คัดเลือกLLM.xlsx`.
- Sheet `ระยะ1_เกณฑ์`, rows 4–33:
  - B, C, D, E and F are filled.
  - Columns **B, C and F are hidden**, as doc 7.4 requires.
  - G (researcher 1/0) and H (notes) are empty.
- Sheet `ตั้งค่า`: B6 = `BAAI/bge-m3 @5617a9f (dense, cosine, 1024 มิติ)`, C6 = 25/11/2026. **B7 is empty.** (B6 completed on 26 Nov with the revision and dimension; C6 keeps the model-choice date.)

**Files** (all in `.scratch/phase1-model-runs/`, which carries its own `.gitignore` of `*`):
- `threshold/all_pairs.csv`: every pair, with its cosine and a Hungarian flag.
- `threshold/labelling_set.csv`: maps each pair number to its run, `plo_id` and `ref_id`.
- `threshold/metadata.json`: the build manifest — pinned revision, 1024 dims, runtime versions, seed, bands, sha256 of both CSVs.
- `scripts/threshold_pairs.py`: builds the set. Run it from the repo root with `uv run --no-project python -I <script> .scratch/phase1-model-runs data/test_plo/Needs_to_PLO_TCISM.xlsx .scratch/phase1-model-runs/threshold`. It now pins `EMBEDDING_REVISION`. The repo `.venv` has sentence-transformers, torch, scipy and openpyxl.
- `scripts/fill_threshold.py`: writes the set into the sheet.
- The dumps of all 18 runs: `glm/`, `qwen/`, `deepseek/`.

**Durable records added 2026-11-26:**
- `docs/research/locks/2026-11-26-embedding-lock.md` — identity, runtime, verification, reproduce commands, change control.
- `scripts/phase2_f1.py` — phase-2 F1: pinned BGE-M3, threshold from `ตั้งค่า` B7, largest one-to-one matching above the threshold, writes `matches.csv` + `row.json` for `A_รายรอบ` I–N. Tests: `tests/unit/test_phase2_f1.py` (12 pass). Not run on S1–S3.
- `threshold/refs_tcism.csv` — the 4 reference PLOs exported from the answer key for the F1 script.
- `threshold/smoke/<model>-<mode>/` — F1 smoke run on the six phase-1 run-1 dumps with a stand-in threshold of 0.70, verified against `all_pairs.csv` (cosines, one-to-one, brute-force cardinality). Report: `.scratch/reports/2026-11-26-f1-smoke.md`. Placeholder numbers, not research results.
- `smoke-f1/` — Claude Code's independent smoke run of all 18 dumps (runs 1–3), same threshold of 0.70. Its run-1 numbers match `threshold/smoke/` exactly. Details are in the addendum of the same report.

**Two corrections from the cross-check (2026-11-26):**
- **Only column K of `A_รายรอบ` is typed.**
  - I and J are formulas: I is `ตั้งค่า` B17:B19, and J is the count of `C_SMART` rows for that code.
  - Before trusting N, check per run that I = `counts.reference_plos` and J = `counts.draft_plos`.
- **The "แบบจำลอง" column of `รหัสสุ่ม` is not empty.**
  - It holds formulas (`=ตั้งค่า!$B$3` and so on). openpyxl drops cached values, so a `data_only` read shows `None`.
  - The real issue is blinding. The code → model key sits in an open sheet, but doc section 4.10 says to reveal it only after scoring. Decide whether to move it to a sealed file or hide the sheet before anyone scores.

## Next steps

1. **The researcher labels G4:G33.** The question is "do these two describe the same competency?" (1 = yes, 0 = no). The researcher does this, not an agent.
   - The background agent `5ac5db41` ("Phase 1 threshold labels") started from this file answered it on 2026-11-26: it read the handoff, peeked at the Excel copy, confirmed the state, and is now `blocked` waiting — it found `ตั้งค่า` **B8 "วันที่ตรึงชุดคำสั่ง (Prompt)" empty** and proposed filling B8 = 16/11/2026 together with B7/C7 in one Excel round. Its prompt was truncated at "Its open", so it saw only part of the handoff; no repo file was touched (verified: git status unchanged, its only Excel copy is its own scratchpad `wb.xlsx`, which differs from the live workbook by exactly the one B6 cell this session wrote).
2. **Unhide B, C and F.** The sheet's sweep (J 0.50–0.95, K–P counts/Accuracy/F1) marks the best threshold in column **Q**. The doc says "N54", which does not match the current sheet; Q is what the sheet computes.
   - If labels come out nearly all 0 or all 1, there is no usable cut. Say so; do not pick one.
   - Doc 9 offers a fallback: embedding proposes the pairs, the researcher judges every pair, and no threshold is used. That changes chapter 3 in 3 places, so it is the designer's call.
3. **The assistant types the threshold and the date into `ตั้งค่า` B7/C7** once the researcher picks the value from column Q. Doc 7.6 says not to use a formula link, so it is a literal value plus a date.
4. **Record it:**
   - Obsidian `01 Workspaces/Agentic AI/Research Plan.md`, the ระยะ 1 line "รันระบบด้วย LLM ทั้ง 3 ตัว … หาค่าเกณฑ์ embedding".
   - `02 Logs/Agentic AI - Update notes.md`.
   - Note the deviations: 4 reference PLOs rather than 9; 30 pairs, because the high bands are thin.
5. **Then get ready for phase 2.** Phase 2's method doc section 3 is the checklist. It is gated on **ethics approval** and is not started.

## Open questions for the designer — **resolved 2026-11-26**

- **Embedding model.** Confirmed: `BAAI/bge-m3`, dense cosine. It is an external measuring instrument, not part of the system under test (matches doc line 39: "ไม่อยู่ในระบบ"). Same model must be used in phase 2. Excel `ตั้งค่า` B6/C6 already carry it.
- **TCISM data.** Factual answer: a **real curriculum of one institution** (name withheld), not mock. That contradicts the doc's "ข้อมูลจำลอง only" and its prohibition on real curriculum documents, so:
  - record as a deviation in chapter 3 and describe it as "หลักสูตรนำร่อง (ปกปิดชื่อสถาบัน)";
  - verify the ethics approval scope covers internal institutional documents (not yet confirmed);
  - the `.gitignore` comment is accurate — leave it;
  - never widen this to other real data, and keep S1–S3 untouched until go-ahead.
- **Who types B7/C7.** The assistant, once the researcher picks the threshold from column Q.
- **Phase-2 decisions locked 2026-11-26.** API = OpenRouter (name it in the data-access section, no-training setting); "SD close" = 1 point; a failed run may be re-run once, with the failure logged; Kappa < 0.60 → re-define the rubric with the advisor and re-score all 54 sets; phase 2.5 is not used; SMART and Need criteria go in the appendix.
- **Deviations to record.** 4 reference PLOs not 9; 30 pairs (≥0.90 band empty); sheet computes the sweep in column **Q**, not "N54".

## Designer decisions of 2026-12-01 (the 26 Nov open list, now closed)

- **Optional PLOs count as drafts.** All PLOs in a run are drafts, `is_optional` included, so coverage is compared on the same footing. `phase2_f1.py` already does this. The `C_SMART` entry rule is: one row per PLO in the dump, optional ones too.
- **Blinding key: the `รหัสสุ่ม` sheet is hidden** (done 2026-12-01). A hidden sheet is not a seal: anyone can unhide it, so whoever scores must not unhide it before doc 4.10's reveal step.
- **Ethics: approved, and the scope covers the internal institutional documents** (the designer's answer). The S1–S3 gate is open on the ethics side. The pipeline may run on S1–S3 for phase 2 itself; tuning on them is still forbidden (doc 9).
- **The master workbook is now `docs/research/ตารางบันทึกผล_คัดเลือกLLM.xlsx`** in this repo, not the OneDrive copy. It is excluded by `.git/info/exclude` (it carries TCISM and S1–S3 text), as is `docs/research/reference_needs_draft.md`. The OneDrive file is stale (it lacks B17:C19 and `D_Need`); do not edit it.
- **`ตั้งค่า` B8 = 16/11/2026** (done 2026-12-01).

Still open: G4:G33 labels → B7/C7; the researcher approving the Reference Needs draft (17/15/12); the S1–S3 personal-data check.

## Rules that bite here

- **`data/` is not in the tracked `.gitignore`.** It is excluded only by `.git/info/exclude`, which is local to this clone. It holds S1–S3 (phase-2 test programs transcribed from real curriculum books) and the TCISM answer key.
  - **Never stage `data/`.**
  - Ethics is approved (2026-12-01). Running the phase-2 pipeline on S1–S3 is allowed; tuning anything on them is not. Phase 2 measures F1 on those programs, so tuning on them would leak.
- **The single-mode dumps contain cut TCISM evidence text.** They are in the `steps` observations. Never move them anywhere git can see.
- **Doc 9 forbids the AI that tunes prompts from reading reference file 03.** This session's assistant read the TCISM reference PLOs and the S1–S3 reference PLOs on 2026-11-25. That was after the lock (16 Nov), and no prompt has changed since. If phase 2.5 (re-tuning prompts) happens, account for that exposure.
- **Excel.** Since 2026-12-01 the master is `docs/research/ตารางบันทึกผล_คัดเลือกLLM.xlsx` (excluded from git), and the designer edits it too.
  - Copy it to the scratchpad, edit with openpyxl, and save to a new file.
  - Copy it back **only if the master's hash still equals the copy you started from**.
  - If it is open in Excel the copy fails with "Device or resource busy". Ask them to close it.
  - openpyxl drops cached formula values. Excel recalculates when the file is opened.
- **Copy DB `curriculum_phase1`.** Reach it through `scripts/copy_db_run.py <script>`, which swaps the database name in `POSTGRES_DSN` without printing it. The shared DB `curriculum_agent` is not to be modified without the designer's OK.
  - The copy DB still holds `program`, `program-2` and `program-run-1..17`.
  - The GLM lock runs are multi `program-run-15..17` and single `program-run-12..14`.
  - Run every alembic command with `-x url=`.
- **Never print or commit secrets, `.env`, `.env.demo` or `dist/`.** The repo is public.
- Push only when the designer says so, and only the commits they named.
- The worktree is shared, so never switch branches. Run `git branch --show-current` before every commit and stage by explicit path. Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Reply in Thai, terse (pordee mode).

## Running processes at handoff

- Vite on :5173 and the mock frontend on :5174, both started from this session.
- The backend on :8000 runs against the shared DB.
- The test backends on :8011 and :8012 are stopped.
