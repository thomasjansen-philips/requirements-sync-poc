# requirements-sync-poc

This repository synchronizes selected Azure DevOps work items one way into
Markdown files. Azure DevOps is the source of truth. A GitHub Actions workflow
runs daily at 02:00 UTC and can also be started manually. When the snapshot
differs from the default branch, the workflow opens a pull request from a fresh,
automation-owned branch. Later runs update the same open PR; they do not
force-push. If a sync PR has no remaining changes, the workflow closes it.

See the [automation specification](REQUIREMENTS-SYNC-SPECIFICATION.md) for the
agreed behavior, output format, safeguards, and planned impact analysis.

The workflow uses `actions/checkout@v6` to support this repository's SHA-256
Git object format. Older checkout versions can fail with "couldn't find remote
ref" when fetching a 64-character commit ID.

## Scope and output

The configured project is queried for the configured area path and its child
areas, and work item types `User Requirement`, `Product Requirement`, and
`Requirement`. Each work item has a stable, ID-based Markdown file under
`requirements/azure-devops/<work-item-type>/`. Files contain a metadata header,
readable Description, Rationale and Acceptance Criteria sections, links and
relationship details, and a table with all other returned fields and revision
metadata. Supported Azure DevOps HTML is converted to Markdown. Unsupported
rich-text source is retained in the file with a conversion warning. Comments
and attachment contents are not downloaded.

Every returned field (including revision/administrative fields) and every
relationship is part of the snapshot. Deterministic output means unchanged
items are not rewritten. Items that move between the queried work-item types
are moved between directories. Files for items that no longer match the query
are removed. Only root-level legacy `work-item-<ID>.md` files and matching
files immediately inside the three managed type directories are managed;
unrelated files are preserved.

The workflow refuses an empty query result, and refuses a run that would remove
more than 20% of existing managed work-item IDs. An empty result is always
treated as suspicious, even when no snapshot files exist. A permission change
or incomplete-but-successful query can appear as removals, so investigate the
query, area scope, and service identity access before allowing one.

If investigation confirms that an empty result or more-than-20% removal is
expected, a repository maintainer can manually run the workflow and select
**Allow an empty result or removals above 20%**. The override applies only to
that manual run and bypasses only the removal guard; API, authentication,
malformed-response, and incomplete-batch errors still stop the run. Scheduled
runs cannot use the override.

## Setup

1. Make sure the Azure DevOps identity can view every matching work item in the
   project and area. Create a personal access token (PAT) with **Work Items:
   Read** scope and access to the relevant organization.
2. In GitHub repository **Settings > Secrets and variables > Actions**, add:
   - Repository variable `ADO_ORGANIZATION`: organization name from
     `https://dev.azure.com/<organization>` (not the whole URL).
   - Repository variable `ADO_PROJECT`: project name.
   - Repository variable `ADO_AREA_PATH`: initial value
     `Philips.PIC\Virtual Care`. Child areas are included.
   - Repository secret `ADO_PAT`: the PAT. Never commit or paste it into a
     pull request, issue, or chat.
3. Under **Settings > Actions > General > Workflow permissions**, allow GitHub
   Actions to write repository contents and create pull requests. The workflow
   needs `contents: write` and `pull-requests: write`; organization policy and
   branch protection must allow the workflow token to create branches and
   update pull requests. No separate GitHub PAT is needed when the default
   `GITHUB_TOKEN` has the required access.
4. Ensure the workflow is on the default branch, then run **Actions > Sync
   Azure DevOps requirements > Run workflow** or wait for the daily run.
   Review the generated PR, including additions, edits, moves, and removals,
   before merging it.

Pull request branches are named `requirements-sync-<run-id>-<attempt>` and are
reserved for the workflow. The workflow updates the one open sync PR targeting
the default branch. It stops rather than modifying a branch containing
non-automation commits, updating unrelated files, force-pushing, or resolving a
merge conflict automatically. Resolve conflicts or clean up duplicate sync
PRs/branches before rerunning.

The PR description currently says that impact analysis is not generated; the
Copilot-assisted report is tracked separately in issue #12. Reviewers must not
interpret that placeholder as an impact assessment.

For a service account later, grant it the same work-item read access and
replace the `ADO_PAT` secret with a PAT belonging to that account. The exporter
does not depend on the account identity. If policy requires a non-PAT service
identity, authentication will need to be adapted; storing a Microsoft Entra
token in the PAT secret is not sufficient. Revoke the PAT when it is no longer
needed.

## Markdown field mapping

The exporter maps built-in fields and known Philips fields into the header and
requirement sections. It prefers the current reference names
`Philips.Common.Product` and `Philips.Common.Release`, and resolves Rationale
and Acceptance Criteria by their API field-name suffix so custom prefixes can
vary. All returned fields remain visible in Other metadata if they are not
mapped to a dedicated section. Missing fields are shown as `Not set` or
`Not provided`; no work-item field is silently discarded.

Identity and relationship metadata can contain personal or sensitive
information. Ensure the repository and its reviewers are authorized to receive
the exported data.

## Local development

Python 3.10 or later is required; no third-party packages are needed. Set
`ADO_ORGANIZATION`, `ADO_PROJECT`, `ADO_AREA_PATH`, and `ADO_PAT` in the shell,
then run:

```powershell
python scripts\sync_requirements.py
python -m unittest discover -s tests
```

The exporter queries IDs first and requests details in batches of at most 200,
using the query's `asOf` time for a consistent snapshot. The query deliberately
does not use a result limit. API, permission, and incomplete-response failures
stop the sync before files are changed. Do not edit managed files manually;
the next successful sync replaces them.
