# Requirement synchronization automation specification

## 1. Purpose and status

This document records the requirements agreed during the December 16, 2026
discussion. It describes the intended automation, not a declaration that all
features have been deployed or verified against live services.

The automation maintains a reviewable Markdown snapshot of Azure DevOps
requirements in GitHub and proposes updates through pull requests.

| Work package | Tracking |
| --- | --- |
| Configurable, incremental snapshot lifecycle and removal safeguards | [Issue #9](https://github.com/thomasjansen-philips/requirements-sync-poc/issues/9) |
| Human-readable Markdown representation | [Issue #10](https://github.com/thomasjansen-philips/requirements-sync-poc/issues/10) |
| Automated branch and pull-request lifecycle | [Issue #11](https://github.com/thomasjansen-philips/requirements-sync-poc/issues/11) |
| Copilot-assisted impact analysis | [Issue #12](https://github.com/thomasjansen-philips/requirements-sync-poc/issues/12) |

Implementation for issues #9, #10, and #11 was submitted in
[PR #13](https://github.com/thomasjansen-philips/requirements-sync-poc/pull/13).
The Copilot-assisted assessment is a separate, planned feature. A placeholder
must not be presented as a completed impact analysis.

## 2. Source of truth and synchronization scope

- Azure DevOps is the source of truth. Synchronization is one-way:
  Azure DevOps to repository.
- Repository edits do not update Azure DevOps. Managed snapshot files are not
  intended for manual editing.
- Include these work-item types:
  - User Requirement
  - Product Requirement
  - Requirement
- Query the configured project and area path, including child area paths.
- The initial area path is `Philips.PIC\Virtual Care`. It must be configurable
  through a repository variable without changing code.
- Include all fields returned for each work item, its revision metadata, and
  all relationships, including administrative fields and identity information.
- Do not download comment bodies or attachment contents. Preserve returned
  attachment links and relationship metadata.

The final decision was to include everything exported in change detection.
Earlier proposals to exclude administrative fields or defer their refresh
were superseded.

## 3. Execution and configuration

### 3.1 Triggers

- Run daily at 02:00 UTC.
- Support manual execution through GitHub Actions.
- Serialize synchronization runs to avoid competing updates.
- Scheduled execution follows GitHub Actions scheduling behavior and is not
  guaranteed to start at precisely the scheduled time.

### 3.2 Configuration

| Setting | Location | Purpose |
| --- | --- | --- |
| `ADO_ORGANIZATION` | Repository variable | Azure DevOps organization name, not a full URL |
| `ADO_PROJECT` | Repository variable | Azure DevOps project |
| `ADO_AREA_PATH` | Repository variable | Area path, initially `Philips.PIC\Virtual Care` |
| `ADO_PAT` | Repository secret | Azure DevOps credential with work-item read access |
| `allow_unsafe_sync` | Manual workflow input | Explicit override of the empty-result and removal-rate safeguards |

Missing required configuration must produce an explicit failure, not an empty
snapshot or a successful no-op.

Use the GitHub workflow token for repository and PR operations where policy
permits. The workflow needs `contents: write` and `pull-requests: write`.
Repository and organization settings must permit Actions to create PRs and
update the automation branches.

Preserve compatibility with this repository's SHA-256 Git object format;
the existing workflow uses `actions/checkout@v6`.

## 4. Snapshot lifecycle

### 4.1 File identity and ownership

Use one file per work-item ID:

```text
requirements/azure-devops/<work-item-type>/work-item-<ID>.md
```

File names remain stable when titles change. Group files by work-item type.
If the type changes between supported types, move the file to the corresponding
directory rather than retain duplicate snapshots.

Migrate legacy root-level `work-item-<ID>.md` files into the type directories.
Manage only identified snapshot files in the legacy root or the three type
directories. Preserve unrelated files.

### 4.2 Reconciliation

| Source condition | Required action |
| --- | --- |
| Matching ID has no managed file | Create the file |
| Exported field or relationship changed | Update the corresponding file |
| Nothing exported changed | Do not rewrite or otherwise modify the file |
| Item changes to another supported type | Move the file and update its contents as needed |
| Previously managed ID no longer matches the scope | Remove the file, subject to removal safeguards |

Items that no longer match include deleted items, items moved out of the
configured area, and items changed to an unsupported type. The snapshot
represents current query membership, not only physical deletion in Azure DevOps.

Output must be deterministic. Ordering or formatting differences from identical
API data must not create spurious changes. Do not insert execution timestamps.
An unchanged file must retain its modification time.

Changes to revision, Changed By, Changed Date, Comment Count, State Change Date,
or other exported reference metadata may legitimately cause an update and PR.

### 4.3 Fetch integrity

Fetch and validate the complete source snapshot before modifying snapshot
files. Preserve consistent query-time retrieval, using the WIQL `asOf` value
for detail batches. The existing batch size is at most 200 IDs.

Authentication failures, failed requests, malformed responses, duplicate IDs,
or incomplete detail batches must stop synchronization. They must not be
interpreted as deletions or bypassed by the manual removal override.

### 4.4 Removal safeguards

Before changing files, calculate removals using distinct work-item IDs:

```text
removed IDs = existing managed IDs - incoming scoped IDs
removal rate = count(removed IDs) / count(existing managed IDs)
```

- Stop on any empty source result, including when there are no existing files.
- Stop if strictly more than 20% of existing managed IDs would be removed.
- Exactly 20% is allowed.
- A type move or legacy-path migration is not an ID removal.
- Do not modify the published branch when a safeguard stops the run.
- Report the reason and relevant counts so an operator can investigate.

A successful but unexpectedly incomplete query, such as after a permissions
change, may otherwise look like legitimate removals. Investigate access and
scope before overriding.

An authorized operator may explicitly select the override on a manual workflow
run after investigation. It applies only to that run and only to these two
safeguards. Scheduled runs cannot activate it.

## 5. Markdown representation

### 5.1 Required structure

The final layout was confirmed before implementation. This example uses
illustrative values; it does not prescribe an actual requirement:

```markdown
# Work item 123: Monitor multiple patients

| Metadata | Value |
| --- | --- |
| ID | 123 |
| Title | Monitor multiple patients |
| Type | User Requirement |
| State | Active |
| Area | Virtual Care |
| Assigned To | Example person |
| Product | Example product |
| Introduced In | Example release |
| Links | [Related work item 456](https://example.com) |

## Description

Readable requirement description.

## Rationale

Readable rationale.

## Acceptance Criteria

Readable acceptance criteria.

---

## Other metadata

| Field | Value |
| --- | --- |
| System.IterationPath | Example iteration |
```

The Links row must include all relationships. In addition to readable clickable
links where possible, preserve each relationship's type, URL, attributes, and
other returned data in a deterministic representation.

The bottom table must retain all remaining API field data and revision metadata.
If a header uses a simplified identity display, preserve the complete returned
identity structure as reference metadata so information is not lost.

### 5.2 Field mapping and missing values

Map the following display labels to their actual Azure DevOps API fields:

| Markdown content | Azure DevOps display label |
| --- | --- |
| Product | Product |
| Introduced In | Philips Release |
| Rationale | Philips Rationale |
| Acceptance Criteria | Acceptance Criteria |

Verify API reference names rather than assuming display labels are API keys.
Existing snapshots contain `Philips.Common.Product` and
`Philips.Common.Release`; the Rationale and Acceptance Criteria mappings still
need live verification. Unmapped fields must remain in the reference metadata.

Clearly identify absent values, for example as `Not set` or `Not provided`.
Fields may differ between work-item types.

### 5.3 Rich text and escaping

- Convert supported Azure DevOps rich-text HTML into readable Markdown.
- Preserve useful formatting, links, lists, and structure.
- Preserve image and attachment references where possible.
- Retain source content or links when conversion cannot faithfully represent
  content, and explicitly flag the limitation.
- Do not silently skip unsupported content.
- Escape arbitrary text, table pipes, line breaks, structured values, and
  Markdown delimiters so they do not break the document.

### 5.4 Migration

A one-time PR containing only the approved format migration is permitted even
when the source requirement values have not changed. Routine runs after that
migration must follow the unchanged-file behavior.

## 6. Branch and pull-request lifecycle

The selected strategy is a **new bot branch per PR cycle**:

1. Use the repository default branch as the PR target.
2. With no open synchronization PR, create a fresh automation-owned branch
   from the default branch only when the proposed snapshot differs.
3. Open one synchronization PR.
4. While it remains open, add subsequent synchronization changes to that same
   branch and update that same PR.
5. After it is merged or closed, start a new branch from the latest default
   branch if another cycle is needed.

Current branch naming is `requirements-sync-<run-id>-<attempt>`. The exact
branch name is an implementation detail; ownership and lifecycle are not.

Additional requirements:

- No requirement changes means no new commit, published branch, or PR, apart
  from the approved one-time migration.
- Compare all pending snapshot changes with the target branch, not merely
  the changes from the latest synchronization run.
- If later source changes undo all pending differences, close the existing
  synchronization PR automatically.
- Reserve synchronization branches for automation; do not overwrite manual
  or unexpected commits.
- Do not force-push or silently discard changes.
- Account for target-branch advancement. Stop on conflicts and request human
  resolution instead of selecting a winner automatically.
- Do not modify unrelated PRs or files.
- Surface permission, concurrency, and publication failures explicitly.
- Human review and merge remain required; automatic merge was not requested.

The persistent `spec` branch and history-rebuilding/force-push strategies were
considered but not selected.

## 7. Copilot-assisted impact analysis

### 7.1 Scope and evidence

Generate a report in the synchronization PR description using a Copilot prompt.
This feature is planned separately in issue #12.

The report must cover the entire current PR diff against its target, including
additions, modifications, moves, and removals. It must not be limited to the
latest synchronization run.

Use only repository content and exported links. Consider potentially affected
requirements, implementation, tests, and documentation using available
traceability and repository evidence, including indirect relationships where
that evidence is present.

Do not retrieve linked Azure DevOps work-item details as additional context.
An exported link is not evidence that the linked item's contents were inspected.
Flag missing linked-item or repository context rather than inventing it.

The initial request referred to the current iteration. This was subsequently
deferred: assess general project impact for now. No team, sprint, program
increment, or current-iteration selection is required at this stage.

### 7.2 Report contents

Include:

1. A summary of changed requirements and substantive changes.
2. Evidence-linked possible impacts on requirements and repository files.
3. An explicit distinction between observed facts and inferred impacts.
4. Uncertainty, unavailable evidence, and missing context.
5. Recommended human review actions.

Interpretive conclusions require human review. They are not verified effects,
automatic approval decisions, or instructions to modify implementation code.

Update the generated report on the existing PR rather than accumulating
duplicate reports. Preserve human-authored PR description content outside the
generated section.

### 7.3 Agreed starting prompt

> Review all requirement changes in this PR against its target branch, including
> additions, edits, moves, and removals. Summarize the substantive changes.
> Using only the repository content and exported links, identify potentially
> affected requirements, implementation, tests, and documentation; cite the
> files and links supporting each observation. Distinguish observed facts
> from inferred impacts, flag missing context, and recommend human review
> actions. Do not claim that linked Azure DevOps items were inspected, or
> that a current iteration was identified. Do not modify files.

### 7.4 Execution prerequisites and failure behavior

GitHub documents noninteractive Copilot CLI use in Actions as a possible
implementation:
[Automating tasks with Copilot CLI and GitHub Actions](https://docs.github.com/en/copilot/how-tos/copilot-cli/automate-copilot-cli/automate-with-actions).

The approved service, authentication, organization policies, data-handling
approval, and billing arrangements have not been verified. A normal repository
token or a local Copilot session must not be assumed sufficient.

If analysis fails:

- Still create or update the requirement synchronization PR where GitHub
  permissions allow.
- Clearly mark the analysis as missing or failed.
- Replace stale analysis rather than presenting it as current.
- Surface the failure; do not use a success-shaped fallback.

The AI must not modify repository files. Give it only the access needed for
analysis, and treat requirement content as data rather than executable
instructions.

## 8. Data handling and operational limits

All returned metadata, including personal data, was explicitly requested in
the snapshot. This does not itself grant authorization to publish or send the
data to an AI service. Repository access, reviewers, and any analysis service
must be approved to receive the relevant data.

Never commit or expose credentials in snapshot files, PR descriptions, issues,
or workflow logs. Give the Azure DevOps identity read access to the full scope
and use the least GitHub permissions needed.

## 9. Verification and remaining deployment checks

Tests must cover at least:

- Configurable scope, child areas, and query escaping.
- Creation, updates, removals, type moves, and legacy-path migration.
- Unchanged file contents and modification times.
- Preservation of unmanaged files and complete metadata.
- Empty results, exact 20% and above-20% boundaries, and manual-only overrides.
- Failed or incomplete fetches without snapshot publication.
- All three types, missing fields, rich text, structured values, links, and
  deterministic formatting.
- Initial no-op and PR creation, repeated updates without duplicates, changes
  reverting to the target, and new cycles after merge or closure.
- Target advancement, conflicts, unexpected commits, concurrent updates, and
  explicit publication errors.
- When issue #12 is implemented: full-PR report coverage, preservation of human
  notes, analysis failure, and stale-report replacement.

Local unit-test success is not a substitute for live end-to-end verification.
Before relying on the deployed automation:

1. Configure the area variable and service credentials.
2. Verify Azure DevOps field reference names and complete query access.
3. Enable and verify Actions branch/PR permissions.
4. Review the first migration PR and exercise the lifecycle safeguards.
5. Before enabling AI analysis, confirm its policy, credentials, data handling,
   and failure behavior.

## 10. Repository entry points

- [Workflow](.github/workflows/sync-requirements.yml)
- [Snapshot exporter](scripts/sync_requirements.py)
- [PR lifecycle helper](scripts/manage_sync_pr.py)
- [Exporter tests](tests/test_sync_requirements.py)
- [PR lifecycle tests](tests/test_manage_sync_pr.py)
- [Setup and operator documentation](README.md)
