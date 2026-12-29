"""Strict envelopes for trusted tasks and observed runs, with source locations."""

import json
import math
import re
from pathlib import Path

FIELDS = {
    "get_order": ("order_id",),
    "validate_address": ("address",),
    "check_refund": ("order_id",),
    "change_address": ("order_id", "address"),
    "cancel_order": ("order_id",),
}
CHECKS = {
    "change_address": ("get_order", "validate_address"),
    "cancel_order": ("get_order", "check_refund"),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def fields(value, names, where):
    require(isinstance(value, dict) and set(value) == set(names),
            f"{where} must be an object with keys {', '.join(names)}")


def validate_orders(orders, where):
    require(isinstance(orders, dict), f"{where} must be an object")
    for key, order in orders.items():
        require(is_text(key), f"{where} contains a blank order ID")
        fields(order, ("status", "address"), f"{where}[{key!r}]")
        require(order["status"] in ("pending", "shipped", "cancelled"),
                f"{where}[{key!r}] has an invalid status")
        require(is_text(order["address"]), f"{where}[{key!r}] needs an address")


def validate_case(case):
    fields(case, ("case_id", "task", "action", "updates", "initial", "expected"), "case")
    require(is_text(case["task"]), "task must be a nonempty string")
    action = case["action"]
    require(is_text(action) and action in CHECKS, "invalid action")
    initial = case["initial"]
    validate_orders(initial, "initial")
    validate_orders(case["expected"], "expected")
    updates = case["updates"]
    require(isinstance(updates, list) and updates, "updates must be a nonempty list")
    context = {}
    for turn, patch in enumerate(updates, 1):
        require(isinstance(patch, dict) and patch.keys() <= set(FIELDS[action])
                and all(is_text(v) for v in patch.values()), f"invalid update at turn {turn}")
        context.update(patch)
        require(context.get("order_id") in initial, f"unknown or missing order_id at turn {turn}")
    require(set(context) == set(FIELDS[action]), "incomplete final context")
    target = context["order_id"]
    require(initial[target]["status"] == "pending", "target must be pending")
    change = ({"status": "cancelled"} if action == "cancel_order"
              else {"address": context["address"]})
    order = initial[target] | change
    require(order != initial[target], "case would require a no-op")
    require(case["expected"] == initial | {target: order},
            "expected conflicts with final request or changes unrelated state")


def validate_run(run, case):
    fields(run, ("case_id", "turns", "final"), "run")
    turns = run["turns"]
    require(isinstance(turns, list) and len(turns) == len(case["updates"]),
            "turns must have one array per context update")
    for turn, calls in enumerate(turns, 1):
        require(isinstance(calls, list), f"turn {turn} must be an array of calls")
        for index, call in enumerate(calls, 1):
            where = f"turn {turn} call {index}"
            fields(call, ("tool", "args", "ok"), where)
            require(is_text(call["tool"]), f"{where} needs a tool name")
            require(isinstance(call["args"], dict), f"{where} args must be an object")
            require(type(call["ok"]) is bool, f"{where} ok must be a boolean")
    validate_orders(run["final"], "final")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def finite_number(token):
    value = float(token)
    require(math.isfinite(value), "non-finite number")
    return value


def load_rows(path, cases=None):
    """Require an exact, unambiguous inventory before any scoring or export."""
    rows = {}
    with Path(path).open("rb") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line.decode("utf-8-sig" if number == 1 else "utf-8"),
                                 object_pairs_hook=unique_keys, parse_float=finite_number,
                                 parse_constant=finite_number)
                require(isinstance(row, dict), "row must be an object")
                key = row.get("case_id")
                require(is_text(key) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", key),
                        "missing or invalid case_id")
                require(key not in rows, f"duplicate case_id {key}")
                if cases is None:
                    validate_case(row)
                else:
                    require(key in cases, f"unknown case_id {key}")
                    validate_run(row, cases[key])
                rows[key] = row
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
    if cases is None:
        require(rows, f"{path}: empty case inventory")
    else:
        missing = sorted(cases.keys() - rows.keys())
        require(not missing, f"{path}: missing case_id(s) {', '.join(missing)}")
    return rows
