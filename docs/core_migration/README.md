# ObsidianDroid Core migration

This directory contains the controlled transition from the current Erebus and
Permission Intel source schemas to a separate ObsidianDroid-owned evidence
database. It is not a migration runner and it does not authorize database
writes.

The phase sections retain design and incident checkpoints; they are not a live
Core migration-ledger report. Later native analysis persistence and its bounded
production smoke are documented in
[ANALYSIS_PERSISTENCE_V1.md](../ANALYSIS_PERSISTENCE_V1.md). Check the selected
Core database before claiming current schema or writer state.

## Phase 1: closed historical foundation

Phase 1 produced the design, validation, and evidence-preservation material
that was later reviewed before Phase 2B provisioning:

- `database/core_migrations/0001_core_evidence_foundation.sql` is the reviewed
  seven-table foundation; it was preserved as un-applied Phase 1 design and is
  now recorded as applied in the production Core migration ledger.
- `scripts/core_migration/dry_run_evidence_migration.py` can build a
  deterministic plan from approved read-only source evidence; it contains no
  DDL or DML.
- `scripts/core_migration/generate_phase1_inventory.py` writes local source and
  artifact inventories. Its reports live under `inventory/`, are ignored by
  Git, and must be reviewed locally rather than treated as versioned source.
  The exact report schema, evidence rules, and synthetic failure boundary are
  documented in [phase1_closeout_contract.md](phase1_closeout_contract.md).
- `make check-phase1-closeout` performs an offline-only historical-contract
  check. It confirms that Core persistence is disabled, the reviewed DDL has
  the expected evidence tables, report contracts and writer coverage are
  complete, report checksums exist, and the July 18 fixture preview remains a
  nonpublication dry run with its expected row plan. It does not open a
  database connection.

An `OK` result preserves the Phase 1 contract; it does **not** authorize a
fixture import, pipeline routing change, source-schema change, or benchmark.

## Phase 2B: schema, provisioning, and grant separation

Phase 2B added the reviewed additive `0002` contract migration, a fail-closed
Core-only migration executor, deterministic mapping planner, synthetic
disposable validation, production provisioning, and narrow local service
accounts. At the Phase 2B checkpoint, Core persistence remained disabled and
no pipeline routing or dual write had occurred. Phase 2C later imported its
controlled fixture; native analysis persistence has a separate later contract.
The durable Phase 2B design is in
[phase2b_core_contract.md](phase2b_core_contract.md), the mapping is in
[phase2b_source_mapping.md](phase2b_source_mapping.md), and the historical
Phase 2 plan is not an operational runbook.

## Phase 2A recovery status

Phase 2A source recovery is complete through the replacement recovery-validated
Erebus package (including the previously omitted stored procedures). Broader
workstation disaster-recovery rehearsal remains an operations concern, but the
Erebus recovery gap that blocked Phase 2A closeout is closed.

## Phase 2D results migrations and the partial-0004 incident

Migrations `0001`–`0005` under `database/core_migrations/` are immutable.
`0003`/`0004` create temporary `core_*` result names; `0005` renames them to the
final twelve concise result tables.

A production apply before commit `c42dd45` used a migration executor that reused
one ledger `receipt_id` across migrations in a single invocation. That collided
with `UNIQUE (receipt_id)` after `0003`, leaving `0004` physically applied but
unledgered. Current `main` contains the per-migration receipt-id fix
(`c42dd45`) and hardened remediation/upgrade/audit/grant tooling (`ca1c8df` and
later). Production was in the partial-`0004` state at this incident checkpoint.
The later native analysis persistence contract documents `0005`/`0007` and a
bounded production smoke; verify the live ledger and grants before describing
the present state. Do not enable a results writer while a selected deployment
still has an open partial-migration incident.

Operator tooling available at that incident checkpoint (any live apply still
requires an exact review):

- `scripts/core_migration/remediate_partial_0004_ledger.py`
- `scripts/core_migration/rehearse_partial_0004_incident.py`
- `scripts/core_migration/upgrade_core_schema.py`
- `scripts/core_migration/audit_provisioned_core.py --contract phase2d_partial_0004`
- `scripts/core_migration/apply_core_results_grants.py` (dry-run by default)

Phase 2C completed its separately authorized controlled fixture import. Its
[review gate](phase2c_controlled_import_review.md), retained as the historical
authorization record, bound the production write to one reviewed source-extract
package, deterministic plan, exact migration bytes, preflight audit, target
server, writer identity, and a
single-use authorization-consumption receipt. Phase 2D pipeline integration
was a separate authorization boundary from that fixture import.

The controlled fixture package was created through
`scripts/core_migration/create_phase2c_source_extract.py`. That extractor is
locked to `20260718T032717Z__a8cf01`, requires the dedicated
`app_catalog_reader` private `.env` credential file and an explicit
read-only acknowledgement, uses a single consistent read-only transaction,
writes outside the repository, and never opens Core. The older
`dry_run_evidence_migration.py` remains Phase 1 historical planning material;
it is not the Phase 2C extractor.

For that workflow, `scripts/core_migration/build_phase2c_import_plan.py` was
the offline-only planning step. It verifies every compressed extract and
canonical payload hash before mapping reviewed rows into a plan. It binds that
plan to the extract-manifest hash, the local repository commit, both exact
Core migration checksums, expected counts, and post-import row/key
reconciliation hashes. It has no database
connection code and cannot execute an import. Plan creation and production
execution both require a clean checkout at the reviewed commit; a Git commit
identifier alone does not authorize uncommitted code.

The production-only boundary used was
`scripts/core_migration/execute_phase2c_import.py`. It cannot build an extract
or plan and is not called by the normal pipeline. When separately authorized,
it accepts only private external reviewed files, the dedicated Core-writer
`.env` credential file, a new external execution-receipt path, and an exact confirmation
token. It consumes the single-use authorization before opening Core, then the
library importer verifies the reviewed preflights, clean commit, target-server
attestation, and writer identity before any transaction begins.

After the committed import, use
`scripts/core_migration/verify_phase2c_import.py` with the Core auditor
`.env` credential file and the same private plan. It can only read the six Core evidence
tables, requires the `app_results_auditor@localhost` identity, and
records a plan-bound count/key/row-hash reconciliation receipt outside Git.

Before a Phase 2C authorization is issued, run the read-only Core audit and
preserve its complete JSON result. The authorization binds the self-verifying
audit hash and the audit's MariaDB server attestation (hostname, port,
server-id, version, and version comment). The importer rechecks those values
immediately before writing. This is a deterministic MariaDB attestation, not a
claim that the server exposes MySQL's unsupported `@@server_uuid` variable.
The audit recognizes the separately approved normal
`app_source_reader` account as a runtime reader, while continuing
to require the four Phase 2B/Core identities and reject any unreviewed
`obsidiandroid_*` account. The normal reader is not a Core identity and must
never receive Core privileges.

Before the first real Core evidence import, create and rehearse a Core recovery
package with `scripts/core_migration/core_backup_rehearsal.py`. It requires a
private MariaDB option file, stores a checksum-bound dump package outside the
repository, and restores only to a new `od_core_restore_*` disposable schema
when `--apply` is explicitly supplied. A failed creation or rehearsal writes a
credential-free, non-overwriting failure receipt beside the attempted external
package; its exception type is preserved but its message is intentionally not
recorded. Do not treat a created dump as recovery evidence until its disposable
restore reports `PASS`.

Before moving to another workstation or database host, run
`make preflight-migration-host OPTION_FILE=<private.cnf> MODE=local|remote`.
It is read-only and records the supported Python range, required MariaDB
clients, MariaDB version/family, identifier behavior, scheduler state, and
transport policy. A remote deployment is blocked unless TLS is available and
required and `local_infile` is disabled; do not weaken that gate to accommodate
an unprepared remote server.

For Phase 2C, the passing host-preflight JSON hash is part of the one-time
authorization alongside the Core audit hash. The importer rejects a missing,
changed, or blocked host report before it consumes the authorization or opens
the Core writer connection.

The remaining Phase 2C closeout evidence is a disposable replay and rollback
rehearsal. `scripts/core_migration/rehearse_phase2c_disposable.py` accepts only
an empty, pre-migrated `od_core_phase2c_rehearsal_*` schema, a private plan,
and separate private writer and auditor credentials pinned to that exact
schema. The writer performs inserts; the auditor alone checks evidence counts.
It injects a
failure after the run insert and verifies that every Core evidence-table count
remains zero; it then imports the plan and verifies that a second application
is an idempotent no-op. It cannot create a schema, alter grants, use
production, or read source databases. Temporary exact-schema writer and
auditor grants and a credential-free external receipt are still required before
execution.

## Phase 2D: Core-owned generated results

Phase 2D moves generated application results—not source intelligence—into
Core. The governing ownership boundary and additive migration plan are in
[phase2d_core_results_contract.md](phase2d_core_results_contract.md). Until
that migration and Core-only writer are validated, normal pipeline persistence
remains `read_only`; it must not write generated results to Erebus.

The service-account provisioner is single-use: it refuses existing account or
receipt paths, creates accounts and grants before writing local credential
references, and emits a credential-free failure receipt if MariaDB leaves a
partial DDL effect. It never performs automatic cleanup of a partial account
operation; that requires review of the preserved receipt and a targeted
administrator action.

## Earlier Phase 2 planning material

[phase2_apply_plan.md](phase2_apply_plan.md) is retained only as historical
context. Use the current Phase 2B contract and provisioning runbook instead.

## Operational assessment extension

`0006_operational_assessment_v1.sql` is additive and independent of the experiment
label/rename migrations 0004–0005. Its dedicated entry point is
`python -m obsidiandroid.assessment.migration --help`; it requires verified
0001–0003 and applies only 0006 using the same executor and ledger. A ledger with
0001–0003 plus 0006 is valid; the general upgrader still checks the experiment
prefix and rejects unreviewed partial experiment DDL. No prior SQL file changed.
See [the operational contract](../OPERATIONAL_ASSESSMENT_V1.md#mariadb-persistence).

The provisioning and upgrade CLIs require an explicit private `--option-file`
with a named host or socket. Provisioning additionally requires `--confirm-target`
matching its production schema, and upgrading requires `--target-database`.
These safeguards do not authorize an operational database change.
