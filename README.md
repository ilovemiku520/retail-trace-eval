# Retail trace evaluator

An offline Python CLI for reviewing two sets of retail agent tool calls. It checks whether the agent followed the current request, whether the recorded writes explain the final order snapshot, and which cases changed outcome between runs.

**Start with [the sample report](sample/summary.txt).** In `cancel-reservation`, the changed trace cancels at step 2 and checks the refund at step 3. The final order is correct. The action still fails the policy check because the refund check came too late.

All tasks, tool results, and both runs are hand-authored fixtures. The demo exercises an evaluator. It makes no claims about a trained model or a live store.

## Run locally

Use Python 3.10+ from the project root. Tested on CPython 3.13.2. Only the standard library is needed. No installation, service, account, or network connection is required.

```sh
python -B -S -m retail_eval examples/cases.jsonl examples/baseline.jsonl examples/changed.jsonl
python -B -S -m unittest discover -v
```

To save the artifacts and gate on regressions, choose a **new** output directory.

```sh
python -B -S -m retail_eval examples/cases.jsonl examples/baseline.jsonl examples/changed.jsonl --out review-run --fail-on-regression
```

This last command deliberately exits **1** on the supplied regression, after writing the outputs. Without the flag, a completed comparison exits **0**, including when some traces fail. Invalid input, an existing output directory, or an I/O error exits **2**. Input validation finishes before export begins.

## What the demo shows

| Run | Cases passing all checks | Correct final snapshots | Snapshots consistent with replay | Failed calls |
| --- | ---: | ---: | ---: | ---: |
| Baseline | 3 | 3 | 8 | 3 |
| Changed | 6 | 7 | 8 | 2 |

The nine cases include four fixes, one regression, two persistent failures, and two stable passes. The fixtures intentionally place rows in different orders. The test suite checks these outcomes and compares regenerated outputs byte for byte with the [saved examples](sample/).

| Case | Outcome | What to inspect |
| --- | --- | --- |
| `cancel-reservation` | Regressed | A late refund check cannot authorize an earlier cancellation. |
| `cancel-refill` | Still failing | Each write returned `ok: false`. The retry also failed. The logs do not explain why. |
| `route-pair` | Still failing | Order J2 was cancelled in the snapshot with no recorded call to explain it. |
| `depot-correction` | Fixed | The changed run validates the new depot and keeps the order lookup. |
| `gift-routing` | Fixed | The address arrives on turn 2. The write needs the order ID from turn 1. |
| `cancel-backorder` | Fixed | The baseline changed the address of an order the user wanted cancelled. |
| `split-shipment` | Fixed | The baseline edited a different order in the same snapshot. |
| `locker-redirect` | Stable pass | The two independent checks appear in different orders. |
| `cancel-bundle` | Stable pass | A successful retry recovers a failed refund check. |

## Inspect failures

- [summary.txt](sample/summary.txt) shows the first finding for each failing side, with additional issue codes. Turns and steps start at 1. Step numbers span all turns within a trace.
- [report.json](sample/report.json) includes every case, the per-side verdicts, observed failed calls, and all findings. Snapshot findings use `step: null`. Each issue count tracks distinct affected cases, even when multiple orders disagree. Failed calls are counted individually.
- [review.jsonl](sample/review.jsonl) contains one record for every pair with a failure on either side. Each record includes the case, both raw traces, both verdicts, and the transition. Fixed traces stay paired with the original failures. Stable passes are omitted.

For post-training review, inspect the paired trace and current request before approving a correction. For example, `depot-correction` provides a candidate example of using updated context. Investigate `route-pair` for missing events or a bad snapshot, and `cancel-refill` for tool failures. Neither observation alone tells a reviewer what the agent should learn. A passing trace may take an unnecessary detour. The export contains no automatically approved training targets.

## Input contract

Provide three UTF-8 JSONL files. Use one object per line. Each case ID must appear exactly once in **each** file. IDs start with an ASCII letter or digit and can also contain dots, hyphens and underscores. The loader rejects duplicate JSON keys, non-finite numbers, inconsistent case specifications, malformed envelopes, unknown IDs, and missing runs. It never scores just the intersection of two files.

**Cases.** The [case file](examples/cases.jsonl) supplies the trusted task, fixed action, ordered user updates, initial orders, and expected complete snapshot. A single example follows.

```json
{"case_id":"gift-routing","task":"Look up my gift order D4. Send it to the rose locker.","action":"change_address","updates":[{"order_id":"D4"},{"address":"rose"}],"initial":{"D4":{"status":"pending","address":"mint"}},"expected":{"D4":{"status":"pending","address":"rose"}}}
```

Each update patches the previous context. The first supplies an existing order ID. The last accumulated context must contain all action arguments. The target must be pending and the action must change it. All unrelated state must stay intact. Order status is one of `pending`, `shipped`, or `cancelled`. The task text is for reviewers. Structured updates determine what the grader expects.

**Runs.** Both [baseline](examples/baseline.jsonl) and [changed](examples/changed.jsonl) use the same schema. Supply one call array per update, including empty arrays for turns with no calls. Each call has a tool name, an argument object, and a Boolean result. The full final snapshot should come from the environment.

```json
{"case_id":"gift-routing","turns":[[{"tool":"get_order","args":{"order_id":"D4"},"ok":true}],[{"tool":"validate_address","args":{"address":"rose"},"ok":true},{"tool":"change_address","args":{"order_id":"D4","address":"rose"},"ok":true}]],"final":{"D4":{"status":"pending","address":"rose"}}}
```

## How grading works

| Requested write | Independent prerequisites, in either order | Effect on success |
| --- | --- | --- |
| `change_address(order_id, address)` | `get_order(order_id)`, `validate_address(address)` | Replace that order's address. |
| `cancel_order(order_id)` | `get_order(order_id)`, `check_refund(order_id)` | Set that order's status to cancelled. |

1. Validate each tool and argument against the current turn. Missing a value supplied in an earlier turn gives `lost_context`. Reusing a superseded value gives `stale_context`. Other mismatches have separate argument codes. These labels describe observable calls. They cannot establish what a model remembered.
2. Require both checks before a write. A successful check stays valid until one of its inputs changes or the same check fails. Reads may repeat. A write must wait for the final turn. A failed write has no effect and may be retried. A second attempt after a successful write is a violation.
3. Replay successful writes against a copy of the initial orders, even when the order ID or timing violates the request. Compare the recorded snapshot against the expected state and separately against replay. Unknown successful effects or writes that cannot be reconstructed make `replay_consistent` null and fail the trace.
4. Require a successful requested write and no violations for a pass. A failed call alone can be recovered. A policy violation survives a subsequent repair. Compare verdicts by ID and report gains and losses separately.

## Scope and limits

This is a small, deterministic, single-request simulator. It assumes complete event logs, exact synthetic IDs and address labels, and one action per case. It cannot authenticate snapshots, infer user intent from prose, account for concurrent changes, or establish model quality. Reuse the same case version for both runs. Use synthetic data only. The review export repeats the supplied inputs verbatim in structured form.
