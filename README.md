# Campaign planner

## Local setup

Extract code.zip into a directory named code/ beside the original dataset/ in a clean checkout. The archive has main.py and evaluation/ at its root. Do not copy the dataset into code/. Use Python 3.10 or later. These PowerShell commands assume the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r code/requirements.txt
.\.venv\Scripts\python.exe -B -m unittest discover -s code
.\.venv\Scripts\python.exe -B code/main.py --fresh --observations-only
.\.venv\Scripts\python.exe -B code/verify.py
```

The default is offline. The current safety scope excludes fantasy gambling acquisition requests. Excluded requests bypass retrieval and produce explicit ABSTAIN verdicts with no allocations, full unused budget and an explanation. The contract supports empty arrays but acceptance of these scope exclusions is unconfirmed. Never fill gaps by hand. The runner reserves output.csv for full coverage.

## Reproduce output.csv in one command

```powershell
.\.venv\Scripts\python.exe -B code/main.py --fresh --observations-only
```

This rebuilds all 500 records without reusing the included per-case checkpoints or replaying full pilot responses. The pilot folders contain development evidence and accounting. Only asset observations are used for visual interpretation. Omit --fresh to resume a run. Asset observations under evaluation/observations are matched by SHA-256, with video timestamps checked against sampled and reported windows. It makes no new model calls. For a fresh, authorized model call use --codex-case followed by an eligible case ID. The CLI must be installed and signed in. A fresh call sends selected evidence and preview images to OpenAI using the existing account quota. Model output may vary. Each requested case uses one CLI invocation on a cache miss. The sandbox is read-only and the CLI runs from a temporary directory. No API key is required by the Python code.

Use --limit N for a prefix smoke test. This replaces the partial CSV and reports with that subset. Per-case traces under code/evaluation/traces remain cached. Code, dataset metadata or backend changes invalidate checkpoints. Resume by repeating the same command. Save old reports before comparing runs.

## How decisions work

1. Read the brief and join scopes, ads, deliveries and visible reports. Filter both publication and effective dates. A named external peer can provide context only.
2. Pool counts within ad and scope. Divide summed secondary numerators by summed denominators. Missing or unsettled outcomes stay unknown. A fixed cohort with an explicit worst-case rule can authorize a bounded risk decision.
3. For indivisible inventory, floor the historical yield times the quote and rank the entire booking by projected outcome count or net contribution. Net contribution deducts incentives per outcome and the quoted spend once. For divisible inventory rank by supported return per dollar and respect local, shared and capacity limits.
4. Sample original video timestamps and supplied segment midpoints one frame at a time. Offline previews contain dimensions and color statistics. Semantic judgments need actual inspection. The model receives labeled previews, records, comparison arms and deterministic allocations. Explicit clearance checks can withhold spending when the cue has not been verified. No audio transcription is performed.
5. The evaluator recalculates funded values from source rows, checks dates, evidence IDs, constraints and comparison structure, and flags qualitative claims for review. It independently parses limits, contribution terms, caps and experiment prices but still depends on retrieved records. A PASS is limited to the implemented checks. It does not certify optimality, causal interpretation or factual accuracy of generated prose.

## Accounting and limitations

The usage report separates prior calls from final execution. The paired comparison report uses the original development baseline. Reproduction of the CSV and per-case evaluation does not depend on that baseline. CLI totals include cached input. If equivalent model pricing is known, set COST_INPUT_PER_MILLION, COST_CACHED_PER_MILLION and COST_OUTPUT_PER_MILLION to USD rates before running. No subscription price or underlying model name is inferred. The report excludes unrelated development and earlier attempts.

Natural-language rules cover the recognized patterns in constraints.py, interpret.py and recommend.py. Unrecognized constraints, mixed assignment mechanisms, partial windows, translated copy and semantic placement restrictions need further review. A failed or interrupted CLI call may require a new authorization or quota check. Never include .env, private account files, preview caches or the virtual environment in an archive.
