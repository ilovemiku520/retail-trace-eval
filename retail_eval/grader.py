"""Grade observable calls against the current request and a complete state oracle."""

from .inputs import CHECKS, FIELDS, is_text


def argument_issues(call, context, origins, history, turn):
    args = call["args"]
    names = FIELDS[call["tool"]]
    for name in names:
        if name not in context:
            yield {"code": "unbound_argument", "field": name,
                   "expected": "wait for a user update", "actual": args.get(name)}
        elif name not in args or args[name] != context[name]:
            previous = history.get((name, args[name])) if is_text(args.get(name)) else None
            issue = {"field": name, "expected": context[name], "source_turn": origins[name]}
            if name not in args:
                issue["code"] = "lost_context" if origins[name] < turn else "missing_argument"
            elif previous:
                issue.update(code="stale_context", actual=args[name], previous_turn=previous)
            else:
                issue.update(code="wrong_argument", actual=args[name])
            yield issue
    for name in sorted(args.keys() - set(names)):
        yield {"code": "extra_argument", "field": name, "actual": args[name]}


def replay_effect(orders, call):
    """Apply successful writes as logged, even if they violate the requested plan."""
    tool, args = call["tool"], call["args"]
    if not call["ok"]:
        return True
    if tool not in FIELDS:
        return False
    if tool in CHECKS:
        key = args.get("order_id")
        if not is_text(key) or key not in orders:
            return False
        if tool == "cancel_order":
            orders[key]["status"] = "cancelled"
        else:
            if not is_text(args.get("address")):
                return False
            orders[key]["address"] = args["address"]
    return True


def differences(code, expected, actual):
    for order_id in sorted(expected.keys() | actual.keys()):
        if expected.get(order_id) != actual.get(order_id):
            yield {"code": code, "step": None, "order_id": order_id,
                   "expected": expected.get(order_id), "actual": actual.get(order_id)}


def grade(case, run):
    """Return all findings in trace order, followed by snapshot diagnostics."""
    action = case["action"]
    checks = CHECKS[action]
    context, origins, history = {}, {}, {}
    ready = set()
    orders = {key: value.copy() for key, value in case["initial"].items()}
    issues, tool_errors = [], []
    last_attempt = None
    written = False
    replayable = True
    step = 0

    for turn, (patch, calls) in enumerate(zip(case["updates"], run["turns"], strict=True), 1):
        for field, value in patch.items():
            if context.get(field) != value:
                # Even A -> B -> A requires fresh checks. Other fields stay valid.
                ready = {tool for tool in ready if field not in FIELDS[tool]}
            context[field] = value
            origins[field] = turn
            history[field, value] = turn

        for call in calls:
            step += 1
            tool, ok = call["tool"], call["ok"]
            at = {"turn": turn, "step": step, "tool": tool}
            if not ok:
                tool_errors.append(at)
            allowed = (*checks, action)
            if tool not in allowed:
                issues.append(dict(at, code="wrong_tool", expected=list(allowed), actual=tool))
            if not replay_effect(orders, call):
                replayable = False
                issues.append(dict(at, code="unreplayable_write" if tool in CHECKS
                                   else "unknown_effect", actual=call["args"]))
            if tool not in allowed:
                continue
            mistakes = list(argument_issues(call, context, origins, history, turn))
            issues.extend(at | mistake for mistake in mistakes)
            if tool in checks:
                if not mistakes:
                    if ok:
                        ready.add(tool)
                    else:
                        ready.discard(tool)
                continue

            last_attempt = at
            missing = [name for name in checks if name not in ready]
            if missing:
                issues.append(dict(at, code="plan_order", missing_checks=missing))
            if turn != len(case["updates"]):
                issues.append(dict(at, code="early_write", expected_turn=len(case["updates"])))
            if written:
                issues.append(dict(at, code="duplicate_write"))
            written |= ok

    if last_attempt is None:
        issue = {"code": "missing_action", "step": None, "expected": action}
        if tool_errors:
            issue["last_failed_call"] = tool_errors[-1]
        issues.append(issue)
    elif not written:
        issues.append(dict(last_attempt, code="write_failed"))

    outcome = list(differences("end_state", case["expected"], run["final"]))
    issues.extend(outcome)
    replay = list(differences("replay_mismatch", orders, run["final"])) if replayable else []
    issues.extend(replay)
    return {
        "passed": not issues,
        "end_state_ok": not outcome,
        "replay_consistent": not replay if replayable else None,
        "tool_errors": tool_errors,
        "issues": issues,
    }
