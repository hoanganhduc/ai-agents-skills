# Goal priority (`goal_priority.v1` + soft v2 fields)

Optional loop-local discipline so each primary path advances `loop_state.goal`
and `success_criteria`, instead of unbounded local residual sampling.

**Does not change stop conditions.** See `autonomous-loop-enforcement.md`.
**Never** writes `loop_state.status`. **Never** fail-closes `append-iteration`
for vocabulary (hard mode may warn/coerce only).

This file lives under **`canonical/templates/`** (not the policy skill directory)
so OpenClaw can still install the ARL policy `SKILL.md`.

## Enable

Active when the merged config has `"enabled": true`, or when a
config object exists and `AAS_AUTOLOOP_GOAL_PRIORITY=on` forces enable. Set
`"enabled": false` or `AAS_AUTOLOOP_GOAL_PRIORITY=off` to opt out.

This is the legacy v1 compatibility contract. Its executable defaults are
`"enabled": false` and `"discipline_mode": "soft"`. New loops default to Goal
Focus v2 in `enforce` mode independently of these v1 settings. See the
`goal-focus` template.

v1 is not only a pre-migration state: the scripted force-loop kit installs
`goal_priority` **enabled/hard alongside** Goal Focus v2 `enforce` as its
default pair (`force-loop/defaults/goal_priority.base.json`), and its
`apply-defaults` validator rejects `enabled: false` on a force-loop. On such
loops v1 supplies the campaign registry, closed-campaign discipline, and
goal-EV prompt text while v2 owns dispatch and review-before-bank. Migrating to
v2 merges — it does not disable — an existing `goal_priority.json`.
`goal-priority.example.json` shows the standalone (non-force-loop) defaults;
copying it onto a force-loop requires flipping `enabled`/`discipline_mode` to
the kit's pins.

- File: `{loop_dir}/goal_priority.json`
- Or: `loop_state.standing_orders.goal_priority`
- Env: `AAS_AUTOLOOP_GOAL_PRIORITY=on|off|1|0|true|false|yes|no`

Merge order: defaults → file → standing_orders (standing wins) → env (enabled only).

## Discipline modes

| Mode | Behavior |
|------|----------|
| `soft` (default) | v1 soft text + optional fields; no advance-deprecation warn |
| `advise` | + host warnings for bare `advance`; host local streak; REPLAN text |
| `hard` | advise + **rewrites** `next_preferred_path` and recovery **Next safe action** when REPLAN_REQUIRED (closed residual targeted, or local streak at cap). **Must not** refuse append or write `loop_state.status`. Under Goal Focus `enforce` the rewrite is not applied and the v1 prompt addon is not injected; only the advise+ warnings and the closed-residual `REPLAN_REQUIRED` warning remain |

Set `"discipline_mode": "soft"|"advise"|"hard"` in `goal_priority.json`.
Defaults are opt-in: `"enabled": false`, `"discipline_mode": "soft"`.

## Soft ledger fields

`append-iteration` optional flags:

- `--goal-contribution` (recommended vocabulary below)
- `--goal-contribution-detail`
- `--campaign-id`
- `--residual-id`
- `--scope-lock` (`encoding_only` | `goal_sc` | `manuscript` | `mixed`)
- `--local-without-goal-delta`
- `--local-without-goal-delta-tag`

## Recommended `goal_contribution` vocabulary

- `eliminate` — kill a candidate / no-go
- `construct` — new witness / lock / gadget
- `scope_lift` — strictly larger class closed
- `bridge` / `separate` — encoding ↔ goal membership
- `verify_trust` — dual-engine / independent audit
- `replan` — campaign/path change
- `formalize` — Lean/formal gate progress
- `operational` — infra only
- `advance` — allowed; discouraged as sole label in advise+

## Closed campaigns

`closed_campaigns` entries are objects, not bare ids:

```json
{
  "id": "finished-subproblem",
  "kind": "certified_host_classification",
  "forbid_as_sole_primary": true,
  "note": "Result certified and independently audited; keep only for regression."
}
```

With `forbid_as_sole_primary: true`, the host warns when the latest ledger
row's `campaign_id` (or the configured primary campaign) is a closed campaign.
REPLAN_REQUIRED itself is triggered by the committed path targeting closed
residual-inventory leaves or by the local streak cap, not by `closed_campaigns`
membership. `kind` and `note` are provenance for reviewers; the host reads only
`id` and `forbid_as_sole_primary`.

Two related fields ride the same config: `panel_rank_by_goal_ev` (default
`true`) asks panel target advice to rank candidate paths by expected
contribution to `loop_state.goal` rather than local interest, and
`next_campaigns_ordered` is the merged machine campaign order described under
Residual inventory below.

## Residual inventory (optional)

File: `{loop_dir}/residual_inventory.json`

```json
{
  "schema_version": "residual_inventory.v1",
  "host_signal_epoch_iteration": 248,
  "leaves": [
    {
      "id": "k2_lr",
      "campaign_id": "A2",
      "status": "open",
      "scope_lock": "encoding_only",
      "max_iterations_before_replan": null,
      "recovery_aliases": ["k2_lr"]
    }
  ]
}
```

- `host_signal_epoch_iteration`: rows before this iteration are not host-counted.
- Open leaves are listed in the drive/panel prompt when present.
- The merged machine campaign order uses defaults → `goal_priority.json` →
  `loop_state.standing_orders.goal_priority`; standing orders win. Markdown
  (OPEN_QUESTION, APPROACH_REGISTRY) remains advisory.

## Scope: encoding vs goal

After an encoding/GOAL separation, residual work with
`scope_lock: encoding_only` is **campaign** progress, not full goal resolution.

## Stop safety

REPLAN_REQUIRED text must never authorize `--decision stop|blocked`. The
headless driver owns stop conditions. Goal priority must not write
`loop_state.status`.

## Activation boundary (streak)

Streak counting starts at the first ledger record that sets any of
`goal_contribution`, `campaign_id`, or `local_without_goal_delta`. Hitting the
cap injects `REPLAN_REQUIRED` text; it does **not** stop the loop.

## Soft vs strict

v1/v2 soft injects prompt/panel text and validate **warnings**. It does not stop
the loop or hard-fail append.

## Example

See `goal-priority.example.json` next to this file (or `init --goal-priority-template`).
