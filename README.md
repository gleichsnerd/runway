# Runway

[Runway Doctor](UPGRADE_DOCTOR.md) · `hermes runway doctor` checks the current installation and boards. Preview safe profile repairs with `hermes runway doctor --fix --dry-run`, then apply with `hermes runway doctor --fix`. The staffing report checks for scheduler policy drift after upgrades. [Review legacy jobs](UPGRADE_DOCTOR.md#migrating-legacy-jobs-after-an-upgrade) before adopting any changes.

**One team, multiple Kanban boards.** Runway helps [Hermes Agent](https://hermes-agent.nousresearch.com/docs) coordinate shared workers across projects.

When two projects need the same reviewer, Runway normally keeps the second review on hold while the first is in progress. Once the reviewer is free, Runway can release the preapproved task, unless another assignment is already waiting. Hermes handles dispatch.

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

## v1.1.0-rc.8 · Operations & Recovery

Runway Doctor checks the active profile by default. The staffing report now flags [missing corrections and provider failures](HANDOFF.md) even when the roster looks covered. A content refusal calls for reassessment, not an automatic retry. Provider diagnostics depend on recorded evidence. They do not control host fallback or change credentials.

**Serial admission remains the default.** [Managed Ready](OPERATIONS.md#managed-ready-admission-candidate-disabled-by-default) is an opt-in mode for an exclusively controlled portfolio. It admits independent reserves against shared resource limits, with no fixed assignment count per specialist. Runway uses the existing coordinator lock and standard unblock command. It cannot police competing manual promotions, create isolated sessions or override host capacity. Leave it off when these prerequisites are unproven. Live worker overlap is a separate post-install check.

[Blocker recovery](HANDOFF.md) recommends alternatives, redesign or escalation for supplied unresolved outcomes. It does not lift holds or notify anyone. Try `hermes runway-continuity < continuity.example.json` from this checkout with the plugin enabled. The example reports one orphaned initiative even though there are no cards. This command checks supplied synthetic inventory, not live boards. Exit 0 means the snapshot was evaluated (including an explicitly verified empty inventory), not that there are no gaps; invalid or incomplete evidence exits 2. It never authorizes work.

**Desktop preview:** An optional [Desktop page and persistent idea intake](DESKTOP.md) show one project's snapshot and record ideas for the planner without approving work. [Upgrade Doctor and planner integration](UPGRADE_DOCTOR.md) check selected instructions and provide planning decisions without editing policy or creating tasks. The examples check synthetic input only.

[Handoff planning](HANDOFF.md) can preview parallel work with independent contexts and resource limits. It does **not** enable parallel dispatch. In Desktop, use **Open pinned workspace**. Project selection and alias lookup require a test provider; the full Projects & Decisions interface is not included.
