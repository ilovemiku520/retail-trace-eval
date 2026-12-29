"""Compare runs by case ID. Keep all failing traces paired for human review."""

import json
from collections import Counter

from .grader import grade
from .inputs import FIELDS

SIDES = ("baseline", "changed")
TRANSITIONS = {
    (True, False): "regressed",
    (False, False): "still_failing",
    (False, True): "fixed",
    (True, True): "stable_pass",
}


def summarize(rows, side):
    results = [row[side] for row in rows]
    # Count affected cases, not repeated findings within the same case.
    counts = Counter(code for r in results for code in {i["code"] for i in r["issues"]})
    return {
        "passed": sum(r["passed"] for r in results),
        "end_state_ok": sum(r["end_state_ok"] for r in results),
        "replay_consistent": sum(r["replay_consistent"] is True for r in results),
        "tool_errors": sum(len(r["tool_errors"]) for r in results),
        "cases_by_issue": dict(sorted(counts.items())),
    }


def compare(cases, baseline, changed):
    """Inputs must already have been checked by load_rows against the same cases."""
    rows, review = [], []
    for key in sorted(cases):
        before = grade(cases[key], baseline[key])
        after = grade(cases[key], changed[key])
        transition = TRANSITIONS[before["passed"], after["passed"]]
        row = {"case_id": key, "transition": transition, "baseline": before, "changed": after}
        rows.append(row)
        if transition != "stable_pass":
            review.append({
                **row, "case": cases[key],
                "traces": {"baseline": baseline[key], "changed": changed[key]},
            })
    summary = {side: summarize(rows, side) for side in SIDES}
    totals = Counter(row["transition"] for row in rows)
    summary["transitions"] = {name: totals[name] for name in TRANSITIONS.values()}
    summary["cases"] = len(rows)
    return {"summary": summary, "results": rows}, review


def evidence(issue):
    where = "final"
    if issue["step"] is not None:
        tool = issue["tool"]
        display = tool if tool in FIELDS else json.dumps(tool)
        where = f"turn {issue['turn']} step {issue['step']} {display}"
    detail = {k: v for k, v in issue.items() if k not in ("step", "turn", "tool", "code")}
    suffix = " " + json.dumps(detail, sort_keys=True) if detail else ""
    return f"{where}  {issue['code']}{suffix}"


def render(report):
    summary = report["summary"]
    lines = [
        f"Retail trace comparison | {summary['cases']} paired cases",
        "run           passed   state OK   replay OK   failed calls",
    ]
    for side in SIDES:
        s = summary[side]
        lines.append(f"{side:<12}{s['passed']:>8}{s['end_state_ok']:>11}"
                     f"{s['replay_consistent']:>12}{s['tool_errors']:>15}")
    lines += ["", "   ".join(f"{k} {v}" for k, v in summary["transitions"].items()), ""]
    for row in report["results"]:
        lines.append(f"{row['transition']:<14} {row['case_id']}")
        for side in SIDES:
            issues = row[side]["issues"]
            if issues:
                codes = dict.fromkeys(i["code"] for i in issues)
                others = list(codes)[1:]
                suffix = "  + " + ", ".join(others) if others else ""
                lines.append(f"  {side:<8} {evidence(issues[0])}{suffix}")
    return "\n".join(lines) + "\n"


def export(directory, report, review, summary):
    # Refuse to replace inputs or mix evidence left by an earlier comparison.
    directory.mkdir(parents=True, exist_ok=False)
    for name, content in (
        ("summary.txt", summary),
        ("report.json", json.dumps(report, indent=2, sort_keys=True) + "\n"),
        ("review.jsonl", "".join(json.dumps(r, sort_keys=True) + "\n" for r in review)),
    ):
        (directory / name).write_text(content, encoding="utf-8", newline="\n")
