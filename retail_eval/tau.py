"""Review write attempts in historical tau-bench retail trajectories."""

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.request import HTTPRedirectHandler, build_opener

from .inputs import finite_number, is_text, require, unique_keys

REVISION = "59a200c6d575d595120f1cb70fea53cef0632f6b"
SOURCE = f"https://raw.githubusercontent.com/sierra-research/tau-bench/{REVISION}"
POLICY = "d539fd2a46a8b8dd2e934ff9ed92f43e9f6b56bc7a718db8d2803ba8ad8f6bf7"
ARCHIVES = {
    "gpt-4o-retail.json": "df01707894836168ff0ec9616b0bf08f66c7e5afcf313e5fe4f7a2f5c2ec938b",
    "sonnet-35-new-retail.json": "0df526398e9d2720c32d340815cffb04fe8c4f8a61b1f4f84bf3bb558f760131",
}
IDENTITY = {"find_user_id_by_email", "find_user_id_by_name_zip"}
REQUIRED_STATUS = {
    "cancel_pending_order": "pending",
    "modify_pending_order_items": "pending",
    "modify_pending_order_address": "pending",
    "modify_pending_order_payment": "pending",
    "return_delivered_order_items": "delivered",
    "exchange_delivered_order_items": "delivered",
}
WRITES = set(REQUIRED_STATUS) | {"modify_user_address"}
OTHER = {"calculate", "get_product_details", "get_user_details", "list_all_product_types",
         "think", "transfer_to_human_agents"}
TOOLS = IDENTITY | WRITES | OTHER | {"get_order_details"}
SAMPLE = Path(__file__).resolve().parents[1] / "sample" / "tau.md"


@dataclass(frozen=True)
class Finding:
    step: int
    tool: str
    ok: bool
    reasons: tuple[str, ...]
    evidence: tuple[int, str] | None


@dataclass(frozen=True)
class Episode:
    task_id: int
    trial: int
    reward: int
    writes: int
    failed: int
    findings: tuple[Finding, ...]


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique_keys, parse_float=finite_number,
                      parse_constant=finite_number)


def calls(messages):
    """Use adjacency, then check IDs. An ID can occur again later."""
    require(isinstance(messages, list) and len(messages) > 1, "empty trajectory")
    system = messages[0]
    require(isinstance(system, dict) and system.get("role") == "system"
            and is_text(system.get("content")), "missing retail policy")
    require(hashlib.sha256(system["content"].encode()).hexdigest() == POLICY,
            "unexpected policy version")
    stream = iter(messages[1:])
    for message in stream:
        require(isinstance(message, dict) and message.get("role") in ("user", "assistant"),
                "unexpected message or unpaired result")
        batch = message.get("tool_calls")
        if batch is None or batch == []:
            continue
        require(message["role"] == "assistant" and isinstance(batch, list) and len(batch) == 1,
                "expected a single assistant call")
        call = batch[0]
        require(isinstance(call, dict) and is_text(call.get("id"))
                and isinstance(call.get("function"), dict), "invalid tool call")
        fn = call["function"]
        name = fn.get("name")
        require(is_text(name) and name in TOOLS, "unexpected retail tool")
        result = next(stream, None)
        require(isinstance(result, dict) and result.get("role") == "tool"
                and result.get("tool_call_id") == call["id"] and result.get("name") == name
                and (is_text(result.get("content"))
                     or (name == "think" and result.get("content") == "")),
                "missing or mismatched tool result")
        args = fn.get("arguments")
        if isinstance(args, str):
            args = decode(args)
        require(isinstance(args, dict), "invalid tool arguments")
        yield name, args, result["content"]


def audit(row):
    require(isinstance(row, dict), "expected an episode object")
    for key in ("task_id", "trial"):
        require(type(row.get(key)) is int and row[key] >= 0, f"invalid {key}")
    require(type(row.get("reward")) in (int, float) and row["reward"] in (0, 1),
            "expected a recorded binary reward")
    identified = False
    statuses = {}
    findings = []
    writes = failed = 0
    for step, (name, args, content) in enumerate(calls(row.get("traj")), 1):
        ok = not content.startswith("Error:")
        if name in IDENTITY and ok:
            identified = True
        if name in REQUIRED_STATUS or name == "get_order_details":
            order = args.get("order_id")
            require(is_text(order), f"missing order ID at tool {step}")
        if name in WRITES:
            writes += 1
            failed += int(not ok)
            reasons = [] if identified else ["missing_identity"]
            evidence = None
            if name in REQUIRED_STATUS:
                evidence = statuses.get(order)
                if evidence is None:
                    reasons.append("missing_status")
                elif evidence[1] != REQUIRED_STATUS[name]:
                    reasons.append("wrong_status")
            if reasons:
                findings.append(Finding(step, name, ok, tuple(reasons), evidence))
        # The result can inform later decisions, never its own prerequisites.
        if ok and (name == "get_order_details" or name in REQUIRED_STATUS):
            snapshot = decode(content)
            require(isinstance(snapshot, dict) and snapshot.get("order_id") == order
                    and is_text(snapshot.get("status")), f"invalid order result at tool {step}")
            statuses[order] = step, snapshot["status"]
    return Episode(row["task_id"], row["trial"], int(row["reward"]), writes, failed,
                   tuple(findings))


def read_episodes(raw):
    rows = decode(raw)
    require(isinstance(rows, list) and rows, "expected a nonempty JSON array")
    by_key = {}
    for number, row in enumerate(rows, 1):
        try:
            episode = audit(row)
            key = episode.task_id, episode.trial
            require(key not in by_key, "duplicate task/trial")
            by_key[key] = episode
        except ValueError as exc:
            raise ValueError(f"episode {number}: {exc}") from exc
    return [by_key[key] for key in sorted(by_key)]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("unexpected download redirect")


def load_archive(name, directory):
    if directory is None:
        url = f"{SOURCE}/historical_trajectories/{name}"
        with build_opener(NoRedirect).open(url, timeout=60) as response:
            raw = response.read(32 * 1024 * 1024)
    else:
        raw = (directory / name).read_bytes()
    require(hashlib.sha256(raw).hexdigest() == ARCHIVES[name], f"{name}: SHA-256 mismatch")
    return read_episodes(raw)


def report(runs):
    lines = [
        "# Retail write audit",
        "",
        "Task and trial IDs follow the source. Tool positions start at 1 within each episode.",
        "Reward is the recorded outcome. Flags identify attempts to review, including rejected calls.",
        "",
        "| Archive | Tasks | Episodes | Reward 1 | Writes attempted | Rejected | Flagged calls "
        "| Flagged calls accepted | Flagged episodes | Flagged episodes with reward 1 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, run in runs.items():
        flagged = [e for e in run if e.findings]
        hits = [hit for e in flagged for hit in e.findings]
        counts = (len({e.task_id for e in run}), len(run), sum(e.reward for e in run),
                  sum(e.writes for e in run), sum(e.failed for e in run), len(hits),
                  sum(h.ok for h in hits), len(flagged), sum(e.reward for e in flagged))
        lines.append(f"| {label} | " + " | ".join(map(str, counts)) + " |")
    for label, run in runs.items():
        lines.extend(["", f"## {label}", "", "| Task | Trial | Tool # | Write | Prior status "
                      "(tool #) | Flag | Result | Reward |",
                      "| ---: | ---: | ---: | --- | --- | --- | --- | ---: |"])
        for e in run:
            for hit in e.findings:
                prior = "-"
                if hit.evidence:
                    step, status = hit.evidence
                    # Only print known status labels, never arbitrary tool output.
                    if status not in {"pending", "delivered", "pending (item modified)",
                                      "exchange requested", "return requested", "processed",
                                      "cancelled"}:
                        status = "other"
                    prior = f"{status} ({step})"
                outcome = "accepted" if hit.ok else "rejected"
                lines.append(f"| {e.task_id} | {e.trial} | {hit.step} | {hit.tool} | {prior} | "
                             f"{', '.join(hit.reasons)} | {outcome} | {e.reward} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fetch", action="store_true", help="read both pinned files from GitHub")
    source.add_argument("--archive-dir", type=Path, help="read both pinned files offline")
    source.add_argument("--run", type=Path, help="audit a compatible local JSON array offline")
    parser.add_argument("--check", action="store_true", help="compare pinned replay with sample/tau.md")
    args = parser.parse_args(argv)
    if args.run and args.check:
        parser.error("--check requires --archive-dir or --fetch")
    try:
        if args.run:
            runs = {"Local run": read_episodes(args.run.read_bytes())}
        else:
            runs = {name: load_archive(name, args.archive_dir) for name in ARCHIVES}
        text = report(runs)
        if args.check:
            if text != SAMPLE.read_text(encoding="utf-8"):
                print("Replay differs from sample/tau.md", file=sys.stderr)
                return 1
            print("PASS: both archives match sample/tau.md")
        else:
            print(text, end="")
    except (ValueError, OSError, HTTPException, RecursionError) as exc:
        print(f"Invalid input or download: {ascii(str(exc))}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
