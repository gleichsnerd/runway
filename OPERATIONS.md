# Operator guide

## Install

Run `python3 -B build_runtime.py NEW_DIRECTORY` from the reviewed source to stage just the plugin, Desktop assets, license and operator guides. Keep tests, release tools and scheduler launchers in the source checkout. Scan the staged directory before installing. Desktop normalizes whitespace before validation; raw intake expects single-line text.

Board writes support a single trusted local operator using named boards under `~/.hermes/kanban/boards`. The controller checks only the target's local path and board.json for conflicts. Worker contexts, board overrides and nonstandard roots are unsupported. This check does not lock a database across processes. Before restoring, replacing, migrating or remapping a board, pause the controller and planning jobs, let in-flight writes finish, then verify project, workspace, ownership, holds and reserves before resuming. Do not use unattended writes where others can replace boards concurrently.

These instructions cover `v1.1.0-rc.9`. Start in the [Runway checkout](README.md#try-it-without-a-live-board) with Hermes Agent, Kanban and plugin CLI support. Choose **one** coordinator. This example uses an existing named profile `lead` and the standard profile layout. Adjust both variables for your machine. Use a fresh plugin directory. Back up existing installations rather than copying over them. Run the [upgrade preflight](UPGRADE_DOCTOR.md) before promotion.

```bash
PROFILE=lead
ROOT="$HOME/.hermes/profiles/$PROFILE"
umask 077
set -e
mkdir -p "$ROOT/plugins" "$ROOT/staff-runway" "$ROOT/scripts"
python3 -B build_runtime.py "$ROOT/plugins/staff-runway"
# Launchers and examples come from the full reviewed source, not the plugin directory.
cp -n staff_runway_tick.py staff_runway_brief.py "$ROOT/scripts/"
cp -n config.example.json "$ROOT/staff-runway/config.json"
hermes -p "$PROFILE" plugins doctor --ci "$ROOT/plugins/staff-runway"
hermes -p "$PROFILE" plugins enable staff-runway --no-allow-tool-override
```

Edit `$ROOT/staff-runway/config.json` before continuing. Replace every example path and identifier. Use absolute paths, not `~`. Keep `release` false while checking your setup.

| Setting | Meaning |
| --- | --- |
| `coordinator`, `cli` | Profile slug and absolute path from `command -v hermes` |
| `staff` | Worker profile slugs shared across the boards |
| `target` | Successors per worker, excluding the current task (1–10) |
| `escalate_seconds` | Time in the same uncovered state before the role appears in `overdue` |
| `boards` | Map board slugs to distinct Kanban database paths, project IDs, exact workspace directories and release permissions |

Run `hermes -p "$PROFILE" runway status` for a read-only check. Look for `unowned` tasks and `invalid` reserves. Under `staff`, `running` means claimed, `ready` means waiting for dispatch, and `next` counts a single unambiguous chain of same-owner successors plus valid reserves. A fork or competing assignments can produce `collision-risk`; concurrent claims produce `conflict`. A gap requests attention via `wakeAgent`; it does not prove an agent ran.

Keep the checkout separate from private profile data. Only the coordinator should be able to edit settings, scripts and state. Use trusted workspaces. The coordinator prompt is not a sandbox.

Board writes require the local Hermes executable at `~/.local/bin/hermes`. The file and its directories up to the home directory must belong to the current user or root, must not be symbolic links and must not allow group or public writes. Other layouts do not support admission in this build. The controller invokes Hermes directly, without a shell, to unblock a verified reserve or create a blocked planning request. Review both capabilities before enabling them.

For local-only operation, omit agent jobs. If you enable an agent, its model provider can receive project context. Review what the brief contains before enabling delivery.

## Enroll one task

First confirm `hermes -p "$PROFILE" runway status` matches the board. Set `release: true` only on a trusted board where the coordinator is authorized to release work. Choose an idle worker and a real approved task. Substitute your values below. Do not stage an existing hold.

```bash
hermes -p "$PROFILE" kanban --board example create '[runway] Review the draft' \
  --assignee reviewer --created-by "$PROFILE" --project p_example \
  --workspace dir:/home/example/projects/example --initial-status blocked \
  --body 'Read the approved draft and return review notes only.' \
  --max-runtime 30m --idempotency-key review-example-01
```

Attach any review children before enrollment. Set `TASK` to the returned ID and verify the card before running the last two commands.

```bash
hermes -p "$PROFILE" kanban --board example show "$TASK" --json
hermes -p "$PROFILE" runway reserve example "$TASK"
hermes -p "$PROFILE" runway status
```

## What qualifies

Only the coordinator may opt an approved board into `release: true`. Use a trusted profile and an isolated board with trusted operators. Create a new `[runway] ` root using `hermes kanban --board SLUG create` with `--initial-status blocked`, explicit `--created-by` coordinator slug, assignee, project, dir workspace, nonempty acceptance body, idempotency key and bounded runtime (at most 2h). Attach any independent downstream checks before enrollment. Verify all fields, absence of parents, disjoint output paths and approvals. Never tag human holds. Run `hermes runway reserve SLUG TASK_ID` to pin the exact staged root and its links and event history. Only an untouched created/blocked root qualifies. Titles alone never authorize anything. A subsequent comment, changed content or new dependency invalidates it. To withdraw, pause scheduling, remove the private pin from reserves.json and verify the board before resuming. Never edit Kanban SQLite.

`hermes runway tick` is a **live** admission, not a preview. A private coordinator lock serializes ticks. It checks all boards again, releases eligible reserves within the effective execution policy via the Hermes CLI, and reads back the owner and state. After 75 seconds remaining admissions wait for the next tick. Normal Hermes dispatch still controls startup. No cross-board transaction exists: an independent writer can race the check; this plugin detects but does not kill overlapping workers. Do not schedule other allocators for the same roster. In serial mode existing Ready work for the same owner blocks reserve release. Unowned work, conflicts, invalid reservations, idle roles, insufficient serial successors and missing pickup all request attention. A target of two means two beyond the current card. Scheduled, held and external prerequisites don't count. Branches are treated conservatively.

## Schedule

For local-only scheduling use just the first command. Check the Python path before scheduling. The second command adds an optional agent job with a **pre-run script**, not a change monitor. A planning run must not monopolize the controller's scheduler claim. Customize `coordinator.txt` with local boundaries. For new jobs only, in Bash:

```sh
hermes -p "$PROFILE" cron create 'every 2m' --name 'Runway controller' --script staff_runway_tick.py --no-agent --interpreter /usr/bin/python3 --workdir "$ROOT/staff-runway" --deliver local --catch-up off
hermes -p "$PROFILE" cron create 'every 5m' "${REVIEWED_PROMPT:?Review and set the planning prompt first}" --name 'Runway planning' --script staff_runway_brief.py --interpreter /usr/bin/python3 --workdir "$ROOT" --deliver inbox --no-wrap-response
```

For an existing planning job, preserve its ID and review the current instructions before editing. Use the brief as a pre-run script rather than a change monitor. Verify schedule, destination, runs and board pickup after resuming. Use a stable interpreter. Both scripts use their location to resolve the profile. Native completion and block observers mark transitions where Hermes loads those hooks. The next tick reconciles the live graph even without a marker. This is not synchronous dispatch. Only healthy runs emit wakeAgent=false. Gaps persist across restarts in gaps.json; last.json records role-only counts, overdue roles, and the tick. An agent handles judgment, not queue eligibility. A missing or six-minute-old report wakes the coordinator. If the agent cannot plan work, it must record a constraint; it cannot be guaranteed to create meaningful work.

## Optional PM planning

Set top-level `planner` to a roster slug and add a `planning` scope string on each permitted release-enabled board. With an idle planner and an uncovered specialist, the coordinator can issue one fixed read-only planning task for new non-PM, non-coordinator completions from the last day. Only the least recently served eligible board is selected per pass. An open planning task prevents a repeat on that board. The default `plan_cooldown` is 7200 seconds per board. Proposals never authorize implementation. Disable by removing `planner`. Verify the workspace rules and scope before enabling. The scheduler can request plans and release reviewed reserves, not guarantee a source of new useful work.

## Troubleshooting

- **Destination rejected:** Use a lowercase board slug of 1–64 characters and the existing workspace's absolute, canonical directory path. Never redirect an existing reserve to a different board.
- **Timeout or lost reply:** Pause the controller. A failed CLI response does not prove the write failed. Inspect the original board's task, owner, events and holds, or look up the planning request by its original idempotency key. Reconcile any completed change before resuming. Do not retry while the outcome is unknown.

- **Idle with a reserve:** Check `invalid`, the project and workspace, worker queue, last tick and any post-approval edits. A title is not authorization.
- **Ready but not running:** Check Hermes dispatch and worker capacity. Do not release a second assignment.
- **Stale report:** Check controller cron runs, interpreter, file permissions and database paths. The brief requests attention if `last.json` is missing or at least six minutes old. A successful scheduler exit alone is not proof of a fresh report.
- **Privacy:** Keep `config.json`, `last.json`, `gaps.json`, `planning.json`, `reserves.json`, `lock` and `completion` local. The report includes staff slugs. Do not post reports publicly.

## Rollback

Pause both jobs first (disabling native hooks alone will not stop scripts). Restore prior job settings or keep them paused, then disable the plugin. Existing assignments remain intact. No instance data or task contents are shipped in this package.

## Contributing

Run the [test command](README.md#try-it-without-a-live-board) and include a regression case for scheduling changes. Use synthetic board data only. Do not submit real board files, prompts, account details, task IDs or runtime reports. Check Kanban schema compatibility after Hermes upgrades.

## Execution mode

Set `execution_mode` in the private coordinator configuration or run `hermes runway mode parallel` (default) or `hermes runway mode serial`. Run `hermes runway mode` with no argument to inspect the result. The command takes the coordinator lock, updates only this preference and reads it back. It never changes limits or scheduler jobs. Explicit serial survives upgrades. The new default does not infer permissions from an old installation.

Status, Doctor and the planner brief report `execution.configured`, `execution.effective` and `execution.restrictions`. A mode change invalidates the previous planning snapshot. Serial drains existing overlaps without killing or starting additional work for those owners. Other eligible specialists can continue. Parallel permits multiple independent claims for one owner within shared budgets. Exclusive access still serializes conflicting work. Neither setting lifts project, review or deployment gates. Without managed authority, the ordinary serial path remains available; uncertainty in managed state stops admission, not a fallback retry.

### Review registration

For a controlled board with an approved common read-only workload, the coordinator can register `hermes runway reserve BOARD TASK --review SHA256 AUTHOR`. Use the verified lowercase artifact digest and independent producer profile. This generates a task-specific claim and context from the trusted pin, not from prose. The active `managed_ready` policy must include a `review_template` with exactly `resources` (all read) and `cost` covering every shared input and budget dimension. Example for an isolated read-only workload: `{"resources":{"fixture":"read"},"cost":{"cpu":1}}`. Keep `permits` as an empty object if using only the template. A changed template, epoch or pin invalidates the registration. Do not use this for varying resources, unverified bytes or unisolated sessions. Template registration is not permission to change a non-reserve or observe-only board into a reserve.

### Managed Ready admission

Every configured board, including observe-only boards, must expose task phases, current run pointers and attempt history. Managed admission refuses unknown phases, missing evidence or disagreement with the task snapshot. Each Running task must point to exactly one open Running attempt for the same task and owner, and vice versa. Other phases must have no current attempt. Closed history alone does not occupy a slot. These per-board reads are not a cross-board transaction.

Runway controls unblock, not worker dispatch. The existing coordinator lock covers rechecking, recording intent, issuing the standard CLI unblock, verifying the task and retiring the reserve. Do not add a second writer. No host patch, scheduler hook, direct task-table writes or worker launches. Ready is not pickup. Verify a matching bound worker separately.

Use managed admission only with explicit authority and a genuinely closed portfolio: all contending work must be declared, resource names globally canonical, and competing manual/automated promotions excluded. The plugin cannot prevent an external writer from racing its CLI. An opt-in declaration does not establish that guarantee. Do not enable on an open portfolio. Ordinary serial admission is unchanged when the managed policy and journal are absent.

`managed_ready` is a trusted coordinator policy, not card data. It requires the single authorized `board`, an opaque `epoch`, exclusive control (`exclusive` true), an absolute `until` in UTC seconds, `limits` (slots and positive named budgets), and `permits` keyed by the exact coordinator reserve fingerprint. Each permit pins `task`, `owner`, unique isolated `context`, `resources` (opaque global lock name to read/write), `cost` matching all named budgets and `kind` (review or implementation). Review permits require distinct `author`, immutable `artifact` SHA-256 and read-only resources. Implementation requires a declared write. Include every shared input and output, including shared paths, caches and workspace state. The issuer must verify actual bytes, authority, review independence, session isolation and scope before issuing a permit. There is no permission inference from a title or an idle label.

Managed admission uses declared resource limits rather than a fixed number of assignments per specialist. Active claims consume the same limits across specialists. Undeclared occupancy on any configured board, uncertainty, changed pins, expired approval or conflicting resources stop additional promotion. Recheck before each unblock. A completed task frees capacity; verify worker termination independently before treating completion as final. Pending, missing or blocked outcomes are not automatic retries. Keep `ready-claims.json` with reserve data. Under exclusive control, reconcile uncertain attempts against actual history, verify cessation and drain the batch before retiring the journal and disabling policy. Removing policy alone while a journal exists stops admission. No blind deletion or automatic reset.

## Bounded provider recovery

The existing coordinator cycle owns preflight. No new scheduler or command is run by status, the watch or Doctor. With no explicit provider permission, Runway immediately surfaces a decision rather than waiting forever for an unowned health check. Check `provider_escalations` in `hermes runway status`; the host must deliver the normal staffing report. Runway does not send notifications by itself.

For a private, authorized coordinator, `provider_checks` in configuration maps a registered specialist profile to a primary provider (`openai-codex`, `anthropic` or `openrouter`) and an absolute UTC expiry (`until`, integer seconds). Only opt in with permission to run `hermes -p PROFILE usage --provider PRIMARY --json` under that profile. This queries account usage, not task inference. Host authentication may refresh credentials. Never put keys in the policy. The command receives no task text. The response must be fresh, match the provider and show available windows. No provider fallback or inference call is made by Runway. A successful response proves neither model availability nor permission to retry.

Allow at most one check per cycle. First check after 60 seconds, then waits of 120 and 240 seconds, respecting longer `metadata.retry_after` seconds. Three checks or ten minutes from the first failure ends automatic checking. Record intent in `provider-checks.json` before calling out or unblocking; interrupted operations require reconciliation. Preserve this file across restarts. Content refusals always require reassessment. A terminal `gave_up` or authentication-only failure never resumes automatically. Incomplete history cannot establish what happened on another provider.

For a non-exhausted transient failure, first verify the original run ended, all side effects and costs are reconciled, the follow-up is idempotent and independently authorized, and the host actually restricts the worker to the approved primary. Only then attest `primary_only: true` for this profile. Runway cannot enforce host routing or switch off an external fallback chain. Do not attest a route with an unverified fallback. When the failure mixes authentication or billing with transport overload, require structured matching `primary_provider`, `primary_failure: transient` and `fallback_failure: authentication` or `billing` on the source attempt. Do not reconstruct missing history or invent approvals.

Use `hermes runway reserve BOARD NEW_TASK --recover-from FAILED_TASK RUN_ID` on a separate, fresh, coordinator-owned reserve with the same owner and project. Do not first register it as an ordinary reserve. The source must have exactly one recognized failed attempt since success, a matching terminal event and no newer holds. The existing controller revalidates both pins, current policy, capacity and cooldown. A fresh positive preflight can then admit that successor once through the normal gate. Changed history, revoked authority, an uncertain write or a missed pickup requires reconciliation. Observe-only boards remain observe-only. This mechanism never reopens exhausted work, creates a successor, raises retry limits or changes the release gate.

## Portfolio review accounting (candidate, offline only)

The legacy single-board policy remains unchanged. For a closed read-only review portfolio, use `boards` instead of `board` in the same trusted resource policy. List exactly the configured board names once each. The existing shared limits, epoch, expiry and exclusive-control prerequisites still apply. Use one complete `review_template` and empty `permits`. The board and task together identify a reservation. Legacy journal keys cannot be silently migrated. Reconcile outstanding work before changing policy. A common template is appropriate only for homogeneous, independently authorized read-only work with all resources declared.

Release-enabled boards use the existing review reserve command. For an observe-only board the coordinator can record a capacity hold with `hermes runway hold-review BOARD TASK SHA256 AUTHOR`. This is **not** automatic enrollment, a promotion or permission to execute. Independently check the exact task, scope, authority, immutable input, matching owner and isolation before use. A pending hold blocks competing admission until the separate coordinator action is reconciled. Untracked Ready, Running or Review work, a changed identity or a missing attempt blocks admission. Never remove journal entries to make space.

The coordinator lock excludes cooperating Runway writers only. It is not a Hermes pre-claim hook. Do not activate this path where manual, review, restart or other claim writers can bypass accounting. No live overlap or isolation is established by a recorded hold or Ready status.

### Reservation-first portfolio candidate

Use this only in a disposable closed environment. Portfolio mode requires `snapshot_reviews: true` and a read-only review template that fits inside the global limits. The existing `execution_mode` is still the preference. Serial continues to consume charges but forbids new overlapping admissions for the same specialist.

Before staging, the coordinator runs `hermes runway prepare-review BOARD FILE SHA256` against one approved local immutable input (up to 64 MiB). Use the returned workspace as the new task's directory. The command makes a separate private directory, a read-only copy called `input`, and a private `scratch` directory. It does not create a card, launch a worker, extract the input, or sandbox the host. Keep that directory until the final attempt and all unsettled claims are reconciled. A workspace is charged as one context and its input is rehashed on admission and subsequent active scans. File modes and digests are not a substitute for operating-system confinement.

An optional `occupancy` mapping under the managed policy describes already-existing workloads, not eligibility. Each covered board names an exact `project`, `owner`, worst-case `resources` and `cost` for all matching work in its configured directory. Only use a verified upper bound. Unmatched work blocks the closed portfolio; the plugin never upgrades an external claim into a managed permission. Budget and lock conflicts stop incompatible proposals. Consult `execution.external_claims` alongside the normal status report.

The final preflight rereads the entire native inventory after reservation and withdraws the new claim if the policy, input or capacity changed before release. Unknown effects after the release boundary keep their original charge. No readback can prevent a nonparticipating writer racing the final check. Do not rely on this mechanism for all-path enforcement or claim live worker overlap from it.

### Managed reviews only (offline candidate)

For read-only snapshot portfolios the explicit alternative `authority: managed-reviews` replaces, rather than accompanies, `exclusive: true`. This option does not apply to the single-board policy, individual permits, or writes. Never infer this authority from a missing field or failed check. Do not change authority on outstanding claims. The coordinator serializes its own reservations and rechecks them before release. This is not a lock over other schedulers.

Known outside workloads consume their verified resource envelope. Oversubscription reports `observed-over-capacity` and stops further Runway admissions without cancelling running work. Unknown occupancy blocks admission pending reconciliation. No outside event is interpreted as an operator authorization. Observe-only holds do not launch tasks. Keep exclusive operations outside this policy. No live trial or deployment is authorized by this option.

### Portfolio engineering (offline candidate)

Keep `authority: managed-reviews` read-only. With separately verified exclusive control of the entire portfolio, a trusted coordinator can instead use the closed `boards` policy with `exclusive: true`, no `authority` field, `snapshot_reviews: true`, empty `permits`, the read-only review template and an `implementation_cost` object using every non-slot budget dimension. Do not configure this on a host where other writers can race admission. The setting is an assertion, not proof of control. Untracked work blocks this mode, even with an occupancy envelope.

For an independently authorized build, use `prepare-review BOARD FILE SHA256` to make a separate immutable-input copy and private scratch directory for each assignment. Use the returned directory as the card workspace. Verify the full assignment, approved input, owner, write boundaries and resource set first. On a release-enabled board the coordinator may then use `hermes runway reserve BOARD TASK --implementation SHA256 --write api --read schema`. Repeat flags for additional global resource IDs. At least one write is mandatory. Use consistent, canonical IDs for the same resources across projects, including shared build outputs; an ID is not a path matcher. Include every overlapping resource. Never use distinct labels for aliases. Do not combine with review or recovery flags.

The coordinator derives the claim from that approval, input, exact staged row and shared cost template. A read conflicts with a writer; writes conflict with readers and other writers. Separate workspaces and disjoint declared resources may proceed for one owner within the global budget. A ready claim is not a worker start. The scheduler does not infer write sets from descriptions, enforce filesystem confinement, create Git worktrees, merge outputs or authorize deployment. Require verified isolated workers and independent integration review before use outside a disposable fixture.