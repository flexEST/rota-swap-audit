#!/usr/bin/env python3
"""Audit proposed trades against fixed on-call coverage windows."""
import argparse
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path


def require(test, message):
    if not test:
        raise ValueError(message)


def obj(value, required, optional=()):
    require(isinstance(value, dict), "expected a JSON object")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    require(not missing, f"missing fields: {', '.join(sorted(missing))}")
    require(not extra, f"unknown fields: {', '.join(sorted(extra))}")
    return value


def seq(value):
    require(isinstance(value, list), "expected a JSON array")
    return value


def label(value):
    require(isinstance(value, str) and value.strip() and value == value.strip(),
            "expected a nonempty label without leading/trailing spaces")
    return value


def instant(value):
    require(isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?:Z|[+-][0-9]{2}:[0-9]{2})", value),
        "timestamps must include Z or an explicit UTC offset")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def span(row):
    start, end = instant(row["start"]), instant(row["end"])
    require(start < end, "start must precede end")
    return start, end


@dataclass(frozen=True)
class Slot:
    id: str
    service: str
    assignee: str
    start: datetime
    end: datetime


def parse(plan):
    obj(plan, ("minimum_rest_minutes", "coverage", "slots", "swaps"), ("blackouts",))
    minutes = plan["minimum_rest_minutes"]
    require(type(minutes) is int and 0 <= minutes <= 525600,
            "minimum_rest_minutes must be an integer in [0, 525600]")
    coverage = {}
    for row in seq(plan["coverage"]):
        obj(row, ("service", "start", "end"))
        service = label(row["service"])
        require(service not in coverage, f"duplicate coverage service: {service}")
        coverage[service] = span(row)
    require(coverage, "at least one coverage window is required")
    slots = {}
    for row in seq(plan["slots"]):
        obj(row, ("id", "service", "assignee", "start", "end"))
        name, service, person = map(label, (row["id"], row["service"], row["assignee"]))
        require(name not in slots, f"duplicate slot: {name}")
        require(service in coverage, f"unknown service in slot {name}: {service}")
        slots[name] = Slot(name, service, person, *span(row))
    blackouts = defaultdict(list)
    for row in seq(plan.get("blackouts", [])):
        obj(row, ("assignee", "start", "end"), ("reason",))
        blackouts[label(row["assignee"])].append((*span(row), label(row.get("reason", "unavailable"))))
    return coverage, slots, timedelta(minutes=minutes), blackouts


def apply(slots, swaps):
    proposed, replaced = slots.copy(), set()
    for row in seq(swaps):
        obj(row, ("left", "right"))
        left, right = label(row["left"]), label(row["right"])
        require(left != right, f"cannot swap a slot with itself: {left}")
        require(left in slots and right in slots, f"unknown slot in swap: {left}, {right}")
        require(left not in replaced and right not in replaced, "a slot may be swapped at most once")
        replaced.update((left, right))
        proposed[left] = replace(slots[left], assignee=slots[right].assignee)
        proposed[right] = replace(slots[right], assignee=slots[left].assignee)
    return proposed


def schedule(slots, key):
    groups = defaultdict(list)
    for slot in sorted(slots.values(), key=lambda v: (v.start, v.end, v.id)):
        groups[getattr(slot, key)].append(slot)
    return groups


def problems(coverage, slots, rest, blackouts):
    issues = []
    groups = schedule(slots, "service")
    for service, (start, end) in sorted(coverage.items()):
        cursor = start
        for slot in groups[service]:
            if slot.start < start or slot.end > end:
                issues.append(dict(code="outside_coverage", service=service, slot=slot.id))
            a, b = max(start, slot.start), min(end, slot.end)
            if a >= b:
                continue
            if a > cursor:
                issues.append(dict(code="coverage_gap", service=service, start=stamp(cursor), end=stamp(a)))
            if a < cursor:
                issues.append(dict(code="coverage_overlap", service=service, slot=slot.id,
                                   start=stamp(a), end=stamp(min(b, cursor))))
            cursor = max(cursor, b)
        if cursor < end:
            issues.append(dict(code="coverage_gap", service=service, start=stamp(cursor), end=stamp(end)))
    for person, rows in sorted(schedule(slots, "assignee").items()):
        active = []
        latest_nonoverlap = None
        for row in rows:
            for old in active:
                if old.end <= row.start:
                    if latest_nonoverlap is None or old.end > latest_nonoverlap.end:
                        latest_nonoverlap = old
                else:
                    issues.append(dict(code="assignment_overlap", assignee=person, first=old.id, next=row.id))
            active = [old for old in active if old.end > row.start]
            if latest_nonoverlap is not None:
                gap = row.start - latest_nonoverlap.end
                if gap < rest:
                    issues.append(dict(code="minimum_rest", assignee=person, first=latest_nonoverlap.id,
                                       next=row.id, gap_seconds=int(gap.total_seconds()),
                                       required_seconds=int(rest.total_seconds())))
            active.append(row)
            for start, end, reason in blackouts.get(person, ()):
                if row.start < end and start < row.end:
                    issues.append(dict(code="blackout", assignee=person, slot=row.id, reason=reason,
                                       start=stamp(max(row.start, start)), end=stamp(min(row.end, end))))
    return issues


def handoffs(slots):
    result = {}
    for service, rows in sorted(schedule(slots, "service").items()):
        for a, b in pairwise(rows):
            if a.end == b.start and a.assignee != b.assignee:
                result[(service, stamp(a.end), a.id, b.id)] = [a.assignee, b.assignee]
    return result


def audit(plan):
    coverage, slots, rest, blackouts = parse(plan)
    proposed = apply(slots, plan["swaps"])
    baseline_issues = problems(coverage, slots, rest, blackouts)
    issues = problems(coverage, proposed, rest, blackouts)
    before, after = handoffs(slots), handoffs(proposed)
    return {
        "ok": not issues, "baseline_issues": baseline_issues, "proposed_issues": issues,
        "changed_assignments": [
            dict(slot=k, service=slots[k].service, before=slots[k].assignee, after=proposed[k].assignee)
            for k in sorted(slots) if slots[k].assignee != proposed[k].assignee
        ],
        "changed_handoffs": [
            dict(service=k[0], at=k[1], outgoing_slot=k[2], incoming_slot=k[3],
                 before=before.get(k), after=after.get(k))
            for k in sorted(before.keys() | after.keys()) if before.get(k) != after.get(k)
        ],
    }


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON field: {key}")
        result[key] = value
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args(argv)
    try:
        report = audit(json.loads(args.plan.read_text(encoding="utf-8"), object_pairs_hook=unique_fields))
    except (OSError, ValueError, OverflowError) as exc:
        print(f"invalid plan: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
