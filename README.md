# requirements-sync-poc

This proof of concept copies matching Azure DevOps work items into this repository
as one Markdown file per item, organized into folders named for each item's work
item type. Azure DevOps remains the source of truth. A GitHub
Actions workflow runs daily at 02:00 UTC and can also be started manually. It
commits snapshot changes directly to a dedicated `spec` branch, creating the
branch from the default branch on its first run. Users can create a pull request
from `spec` to `main` when they are ready to merge the requirements. Scheduled
workflows can start late, and schedules run from the default branch.

The workflow uses `actions/checkout@v6` to support this repository's SHA-256
Git object format. Older checkout versions can fail with "couldn't find remote
ref" when fetching a 64-character commit ID.

## Scope and output

The configured project is queried for area path `Philips.PIC\Virtual Care`
and its child area paths, and work item types `User Requirement`,
`Product Requirement`, and `Requirement`.
Each file in `requirements/azure-devops/<WorkItemType>/` contains the ID,
revision, every field returned by Azure DevOps, and relation metadata. Field
values are formatted as JSON inside Markdown code blocks, preserving rich-text
HTML and structured values. Comments and attachment contents are not downloaded;
relation metadata may include links to attachments. Personal information may
appear in fields and relations, so ensure this repository and its reviewers are
authorized to receive the data.

Work items no longer matching the query are deleted from the snapshot; review
the deletions on the `spec` branch before creating a pull request. Files named
`work-item-<ID>.md` in the snapshot directory and its subdirectories are managed.
A failed query or incomplete batch prevents the branch update from running. A
successful but unexpectedly empty or incomplete query can still propose
removals, for example after a permissions change: check the service identity's
access and review removals carefully.
When Azure DevOps returns a structured error message, the workflow log includes
it with the HTTP status; the PAT is redacted.

## Setup

1. Make sure your Azure DevOps account can view all matching work items in the
   project and area. Create a personal access token (PAT) with **Work Items:
   Read** scope and access to the relevant organization. Use an expiration
   appropriate for the proof of concept.
2. In GitHub repository **Settings > Secrets and variables > Actions**, add:
   - Repository variable `ADO_ORGANIZATION`: organization name from
     `https://dev.azure.com/<organization>` (not the whole URL).
   - Repository variable `ADO_PROJECT`: project name.
   - Repository secret `ADO_PAT`: the PAT. Never commit or paste it into a pull
     request, issue, or chat.
3. Under **Settings > Actions > General > Workflow permissions**, allow GitHub
   Actions to write repository contents. The workflow uses `contents: write`;
   organization policies and branch protection must also permit the workflow
   to update the `spec` branch. No separate GitHub PAT is needed when the
   default `GITHUB_TOKEN` has the required access.
4. After the workflow is on the default branch, run **Actions > Sync Azure
   DevOps requirements > Run workflow** and review the updated `spec` branch.
   If there are no changes, no commit is created. When ready, create a pull
   request from `spec` to `main` to merge the synced requirements.

For a service account later, grant it the same work-item read access and replace
the `ADO_PAT` secret with a PAT belonging to that account. The exporter does not
depend on the account identity. If policy requires a non-PAT service identity,
authentication will need to be adapted; storing a Microsoft Entra token in the
PAT secret is not sufficient. Revoke the personal PAT when it is no longer needed.

## Local development

Python 3.10 or later is required; no third-party packages are needed. Set the
same three environment variables in your shell and run:

```powershell
python scripts\sync_requirements.py
python -m unittest discover -s tests
```

The exporter queries IDs first and requests details in batches of at most 200,
using the query's `asOf` time for a consistent snapshot. Azure DevOps query
limits apply; API, permission, and incomplete-response failures stop the sync.
The query deliberately does not use a result limit. Do not edit managed files
manually, since the next successful sync replaces them.
