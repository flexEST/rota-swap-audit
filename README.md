# Rota Swap Audit

Validate proposed on-call trades before they go into your pager schedule. Swap requests may look valid on a single service's calendar while double-booking an engineer elsewhere, cutting their rest break short, or making someone cover a blackout. This offline reviewer keeps shifts fixed, changes only the proposed owners, and reports what differs before anyone applies the trade.

## Run it

Requires Python 3.10+ and no packages.

```sh
python3 rota_swap_audit.py examples/weekend.json
python3 -m unittest -v
```

The synthetic checkout/payments example starts with a clean rota. The trade leaves coverage intact but assigns Ari to checkout during their travel window. The report rejects the trade and shows that the noon checkout handoff would reverse. Try changing Ari's blackout to start at midnight (after checkout ends) to see an accepted trade.

## Plan format

| Field | Meaning |
| --- | --- |
| `minimum_rest_minutes` | Minimum separation between assignments for any one person, across all services. Zero permits back-to-back slots, never overlapping ones. |
| `coverage` | One `{service,start,end}` required coverage window per service. Split disconnected coverage windows into separate service labels if needed. |
| `slots` | Existing assignments as `{id,service,assignee,start,end}`. Each slot ID is unique. |
| `blackouts` | Optional `{assignee,start,end,reason?}` rows for planned unavailability. |
| `swaps` | Pairs `{left,right}` of existing slot IDs. Pairs must be disjoint; they swap owners, not times. |

Timestamps use ISO 8601 with explicit offsets or `Z`. Durations use UTC elapsed time; intervals include the start but exclude the end. The checker verifies coverage has exactly one slot throughout the requested window, and rejects slots outside that window. Give it the complete review window, including adjacent assignments on any service needed to check rest at its boundaries.

## Read the report

- `baseline_issues` separates pre-existing rota problems from the state being reviewed. Any issue in `proposed_issues`, including one inherited from the baseline, blocks acceptance.
- `changed_assignments` lists the updated owners. `changed_handoffs` lists affected contiguous ownership changes as outgoing/incoming pairs. A null pair means that handoff did not exist on that side of the comparison.
- Exit codes: **0** accepted, **1** policy failure, **2** unreadable or malformed plan. JSON is on stdout; input errors are on stderr.

This checks a proposed plan. It does not generate rotations, manage qualifications or escalation policies, or access a pager API.

MIT licensed.
