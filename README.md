# Runway

[Runway Doctor](UPGRADE_DOCTOR.md) · `hermes runway doctor` checks the current installation and boards. Preview safe profile repairs with `hermes runway doctor --fix --dry-run`, then apply with `hermes runway doctor --fix`. The staffing report checks for scheduler policy drift after upgrades. [Review legacy jobs](UPGRADE_DOCTOR.md#migrating-legacy-jobs-after-an-upgrade) before adopting any changes.

**One team, multiple Kanban boards.** Runway helps [Hermes Agent](https://hermes-agent.nousresearch.com/docs) coordinate shared workers across projects.

**Parallel is the default preference.** Run `hermes runway mode` to see the configured and effective modes and any restrictions. `hermes runway mode serial` opts out; `hermes runway mode parallel` restores resource-based admission. These commands never dispatch tasks.

[Setup](OPERATIONS.md#install) · [Automatic handoffs](OPERATIONS.md#enroll-one-task) · [Troubleshooting](OPERATIONS.md#troubleshooting) · [MIT license](LICENSE)

## Try it without a live board

The tests run locally with Python 3.10+, SQLite and POSIX file locks. No model required. The full Desktop tests use the Hermes host FastAPI and TestClient dependencies. See DESKTOP.md.

```bash
# From the source checkout, compare this hash with the independently reviewed release commit before running tests.
git rev-parse HEAD
git status --porcelain
```

Stop if the hash differs or any changes are listed. Use a disposable environment for the test suite.

```bash
python3 -B -m unittest -q
python3 -B upgrade_doctor.py < upgrade.example.json
```

## Check your team

After [setup](OPERATIONS.md#install), run this read-only command with your coordinator profile:

```bash
hermes -p lead runway status
```

Look for workers with competing assignments, tasks without owners and queues about to run dry. `ready` means waiting for dispatch. `running` means claimed, not proof that the worker started.

**Existing installs:** The repository is now `runway`. The plugin ID and configuration directory remain `staff-runway`.

## v1.1.0-rc.9 · Managed Reviews

The new [managed reviews policy](OPERATIONS.md#managed-reviews-only-offline-candidate) accounts for read-only reservations across boards. It does not take control of outside schedulers. Known external work consumes capacity. Unknown occupancy or a writer blocks new managed reviews. A reservation on an observe-only board cannot promote a card.

This candidate has offline coverage only. Installing it does not enable parallel workers. Without a verified resource policy, the parallel preference still resolves to serial admission. Use `hermes runway mode` to check effective behavior.

## v1.1.0-rc.8 · Operations & Recovery

Runway Doctor checks the active profile by default. The staffing report now flags [missing corrections and provider failures](HANDOFF.md) even when the roster looks covered. A content refusal calls for reassessment, not an automatic retry. [Bounded recovery](OPERATIONS.md#bounded-provider-recovery) can check an explicitly approved primary account and admit a separately authorized follow-up once. Exhausted attempts go to the coordinator, not an automatic retry loop.

[Execution mode](OPERATIONS.md#execution-mode) controls whether independent approved work can overlap for one specialist. Only a verified, exclusively managed portfolio can admit work in parallel. Without a resource policy the effective mode is serial. Incomplete or expired managed evidence blocks admission. Hermes controls worker startup; a Ready card is not proof of overlap.

[Blocker recovery](HANDOFF.md) recommends alternatives, redesign or escalation for supplied unresolved outcomes. It does not lift holds or notify anyone. Try `hermes runway-continuity < continuity.example.json` from this checkout with the plugin enabled. The example reports one orphaned initiative even though there are no cards. This command checks supplied synthetic inventory, not live boards. Exit 0 means the snapshot was evaluated (including an explicitly verified empty inventory), not that there are no gaps; invalid or incomplete evidence exits 2. It never authorizes work.

**Desktop preview:** An optional [Desktop page and persistent idea intake](DESKTOP.md) show one project's snapshot and record ideas for the planner without approving work. [Upgrade Doctor and planner integration](UPGRADE_DOCTOR.md) check selected instructions and provide planning decisions without editing policy or creating tasks. The examples check synthetic input only.

[Handoff planning](HANDOFF.md) can preview parallel work with independent contexts and resource limits. It does **not** enable parallel dispatch. In Desktop, use **Open pinned workspace**. Project selection and alias lookup require a test provider; the full Projects & Decisions interface is not included.
