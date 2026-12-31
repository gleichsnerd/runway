# Runway Doctor

Run `hermes runway doctor` from the coordinator profile. No snapshot or separate live flag is needed. Terminal output is written for people. `--json` or redirected output produces structured findings. Diagnosis never dispatches workers or invokes a scheduler tick.

- `hermes runway doctor --fix --dry-run` previews repairs against the same active profile. It does not write files.
- `hermes runway doctor --fix` rechecks under the coordinator lock, backs up affected settings in the private Runway state directory, applies eligible changes, reads them back and reruns diagnostics. Keep the backup names returned in the report.
- Exit 0 means no outstanding findings within the checked scope. Exit 1 means review remaining notices, including intentional serial operation, unverified evidence or previewed changes. Exit 2 means invalid input or incomplete access. A successful repair can still return 1. No report authorizes a change in access or worker limits.

Doctor reads the loaded plugin manifest and active Runway settings. It checks registered boards for claims, actual matching worker binds, overlapping claims, interrupted attempts, and last returns without successors for idle specialists. These are current observations, not proof of isolated execution or unfinished initiatives. Queued cards are not workers. Missing or inconsistent inventory prevents repair. Doctor cannot infer initiatives never recorded on a board.

It compares registered workspace AGENTS.md and the active profile's planner and watch prompts. Discovery recognizes the standard parallel_capacity.py and portfolio_watch.py scripts or explicit `[runway:planner]` and `[runway:watch]` sections. Unrecognized or ambiguous jobs are reported instead of guessed. Policy checks are text heuristics, not proof that a worker loaded the instructions.

## Execution preference

`hermes runway doctor` shows the configured preference, effective admission mode and restrictions from the same gate as `hermes runway status`. The default preference is parallel. Missing resource authority means serial fallback; invalid inventory blocks managed admission. A parallel preference or a valid policy is not evidence of overlapping workers. `--fix` never selects a mode. Change the preference with `hermes runway mode serial` or `hermes runway mode parallel`.

## What changes

Safe configuration repairs materialize only the existing implicit escalation and planning cooldown defaults. A missing authorization, serial ceiling, failed claim, interrupted assignment or missing successor is a finding, never an instruction to override a hold. Job repairs require the Hermes scheduler to identify the job owner as `staff-runway`, a single recognized generated block and the compatible local scheduler lock and writer. Only that block is regenerated. Custom text, job IDs, cadence, delivery, AGENTS.md, admission and deployment settings are not edited. No other profiles are targeted.

Before applying, stop other editors. Configuration backups store original bytes; prompt backups contain only affected IDs and their original prompts. A verification failure restores unchanged replacements. These stores do not share an atomic transaction: after interruption or a conflicting edit, inspect current state before restoring from backups. Restore scheduler prompts through the host's job editor, never by replacing its whole store.

## Migrating legacy jobs after an upgrade

The first ordinary staffing report after upgrade and every subsequent report check for policy drift without writing scheduler state. `policy_drift` contains codes only. A conflict wakes the existing planner, not another scheduler. Run `hermes runway doctor` for the full live assessment. A scoped exception is not a blanket ban; separate conflicting clauses are still reported. The check recognizes known language, not arbitrary policy semantics.

For unowned shared jobs using the standard scripts and the recognized Staff Runway section, Doctor offers **one-time clause adoption**. It never claims ownership of the whole job. Examine the role, job ID, line numbers and exact before/after wording. Only the authorized operator should approve edits:

1. Run `hermes runway doctor --fix --dry-run` to list offers. Unmarked jobs are never adopted by plain `--fix`.
2. Preview just the selected changes with `hermes runway doctor --fix --dry-run --adopt TOKEN`. Repeat `--adopt TOKEN` for the second role if appropriate.
3. Rerun the same command without `--dry-run` to apply. An adoption call skips unrelated repairs. It rechecks the current prompt under the scheduler lock, saves a private backup and verifies the replacement. A changed prompt, changed identity, ambiguous match, paused or foreign job requires fresh inspection. Run Doctor again to see remaining findings.

The token identifies the exact migration; it does not confer authority. This is a narrow exception to the owned-block rule above. Nonmatching instructions require manual review. No job is created, enabled or rescheduled. Resource limits and live admission mode do not change.

## Optional offline troubleshooting

`hermes runway doctor --stdin` and `hermes runway doctor --file PATH` audit an explicit snapshot instead. `hermes runway-upgrade-doctor` preserves the old stdin behavior. To rehearse repairs, copy `upgrade.repair.example.json` to an owner-only (0600) file in a private directory. Pass `--file PATH --fix --dry-run` and then `--file PATH --fix`. Offline repair targets only the named file. Never use a live settings file or scheduler store as a snapshot.

## Upgrade preflight

Before adopting a build, run `python3 -B upgrade_doctor.py < upgrade.example.json` from its checkout, or `hermes -p lead runway doctor --stdin < upgrade.example.json` with the candidate enabled in an isolated profile. The example is synthetic, not evidence about your installation. Repeat with reviewed, minimized local inputs. Resolve findings before promotion, then rerun. This supplements, not replaces, Hermes Plugin Doctor.

Run `python3 -B upgrade_doctor.py` with one selected UTF-8 JSON object on stdin (256 KiB maximum; no duplicate keys). Provide `version` from the verified target, `contract` from a fresh planning brief, `decision` from plannerDecision on the synthetic example proposal, `agents`, `planner` and `watch` as authorized plain text, and `settled` as a list of verified closed item slugs. Use null for absent RC3 fields only after a successful probe. Missing evidence is not a successful probe. See `test_upgrade_doctor.py` for fixtures.

Exit 0: no matching warning; 1: review findings; 2: invalid input. Line 0 means a document-wide check. The report is private and never authorizes an upgrade. These are English pattern checks for RC3 through RC8, not a semantic proof. Verify findings against their sources. Never pipe an entire profile or jobs database into this command.

## Ask for planning advice

Adopt the contract paragraph in `coordinator.txt` once. Replace any frozen pre-RC4 script copy with the candidate brief after review, or retain a wrapper that already loads the installed copy. The script follows the trusted profile plugin on each fresh pass. Keep the installation and scripts writable only by the coordinator. A compatible update needs no new prompt. Incompatible contracts require review. A missing contract disables this integration, not ordinary capacity checks.

**Release gate:** In a disposable home only, install and enable the exact candidate as in [the operator guide](OPERATIONS.md#install), with the scripts directory and an empty state directory. Set `HERMES_HOME` to that disposable root, unset `HERMES_PROFILE`, mark the root with an empty `.disposable-planner-test` file and run `python3 -B check_planner.py` from the checkout using the host Hermes CLI on PATH. Require all five outcomes, the full suite and Plugin Doctor. This checks the installed decision path, not a model's compliance; separately verify a scheduled disposition before declaring live adoption.

Run `hermes -p "$PROFILE" runway-advise < advice.example.json` with plugin CLI support, or use the standalone command above. The example returns `propose` with reason `blocked-proposal-only`. [Input and recovery rules](ADVICE.md) explain how to use the result. Keep snapshots local. A successful exit means the input was processed, not that any work was approved.

## Parallel admission preflight

Run `python3 -B upgrade_doctor.py < upgrade.parallel.example.json` in the source checkout. This deliberately inconsistent RC7 example should return 1, identifying the serial policies by source and line. A healthy plugin registration does not imply parallel pickup. Older snapshots without a parallel target still support the original checks. RC8 snapshots and recognized parallel targets without an activation block report `activation-unknown` instead of silently passing. Text matching recognizes common English clauses; it cannot resolve arbitrary instructions or tell whether they are loaded.

Supply only reviewed local excerpts. In `activation`, set `target` to `serial` or `parallel`, `installed` to the observed release string or null, and `scope` and `revision` to opaque identifiers for one portfolio and one exact build plus policy revision. Use true, false or null for `configured` (Managed Ready policy present), `enabled` (actually effective, not plugin registration), `exclusive` (all competing promotions controlled), `isolated` (separate sessions, scratch and immutable inputs proven), and `current` (verified fresh for this scope). Do not copy intended settings into observed fields. Check freshness and authenticity before supplying data.

`runs` is an array of up to 128 independently checked native attempt records, or [] without proof. Each row needs matching `scope` and `revision`, unique positive integer `run`, opaque `owner`, `card`, `session`, `scratch` and `status`, and nonnegative UTC seconds `bound` and `ended` or null if missing. Use the real worker bind, not enqueue or claim time. Opaque identifiers use 1–64 lowercase ASCII letters, digits, underscores or hyphens. Only completed (`done`) same-owner runs on distinct cards, sessions and scratch with strictly overlapping intervals can demonstrate parallel execution. Use distinct pseudonyms, not private paths or raw logs.

The returned `activation` separates installed-version match, configured and enabled observations (null means unknown), and `operationally_verified` for parallel overlap supported by this snapshot. The latter remains false for serial targets, missing proof, mismatches or any finding. It is not an independent runtime attestation, authorization or evidence of every workload type. No settings are read or changed by this command. Supply a new snapshot after remediation.
