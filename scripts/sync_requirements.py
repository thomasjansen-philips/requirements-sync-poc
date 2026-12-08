#!/usr/bin/env python3
"""Export an Azure DevOps work-item snapshot as Markdown files."""

import base64
import html
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT / "requirements" / "azure-devops"
AREA_PATH = r"Philips.PIC\Virtual Care"
WORK_ITEM_TYPES = ("User Requirement", "Product Requirement", "Requirement")
MANAGED_FILE = re.compile(r"work-item-([1-9][0-9]*)\.md\Z")
BATCH_SIZE = 200


class SyncError(Exception):
    pass


def required_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SyncError(f"Missing required environment variable: {name}")
    return value


def wiql_string(value):
    return "'" + value.replace("'", "''") + "'"


def query_for(project):
    types = ", ".join(wiql_string(item) for item in WORK_ITEM_TYPES)
    return (
        "SELECT [System.Id] FROM WorkItems "
        f"WHERE [System.TeamProject] = {wiql_string(project)} "
        f"AND [System.AreaPath] UNDER {wiql_string(AREA_PATH)} "
        f"AND [System.WorkItemType] IN ({types}) "
        "ORDER BY [System.Id]"
    )


class AzureDevOps:
    def __init__(self, organization, project, pat):
        self.base_url = (
            f"https://dev.azure.com/{quote(organization, safe='')}"
            f"/{quote(project, safe='')}/_apis/wit"
        )
        self.authorization = "Basic " + base64.b64encode(
            (":" + pat).encode("utf-8")
        ).decode("ascii")
        self.pat = pat
        self.project = project

    def post(self, endpoint, payload):
        request = Request(
            f"{self.base_url}/{endpoint}?api-version=7.1",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": self.authorization,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                return json.load(response)
        except HTTPError as exc:
            try:
                error = json.loads(exc.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                error = {}
            message = error.get("message") if isinstance(error, dict) else None
            detail = ""
            if isinstance(message, str) and message.strip():
                message = " ".join(message.split()).replace(self.pat, "[REDACTED]")
                detail = f": {message[:500]}"
            raise SyncError(
                f"Azure DevOps {endpoint} request failed: HTTP {exc.code}{detail}"
            ) from exc
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise SyncError(f"Azure DevOps {endpoint} request failed: {exc}") from exc

    def fetch_snapshot(self):
        result = self.post("wiql", {"query": query_for(self.project)})
        if not isinstance(result, dict):
            raise SyncError("WIQL returned an invalid response")
        references = result.get("workItems")
        as_of = result.get("asOf")
        if not isinstance(references, list) or not isinstance(as_of, str) or not as_of:
            raise SyncError("WIQL response is missing workItems or asOf")
        ids = []
        for reference in references:
            if not isinstance(reference, dict) or type(reference.get("id")) is not int or reference["id"] <= 0:
                raise SyncError("WIQL returned an invalid work item ID")
            ids.append(reference["id"])
        if len(set(ids)) != len(ids):
            raise SyncError("WIQL returned duplicate work item IDs")

        items = []
        for offset in range(0, len(ids), BATCH_SIZE):
            batch = ids[offset : offset + BATCH_SIZE]
            response = self.post(
                "workitemsbatch",
                {"ids": batch, "asOf": as_of, "$expand": "relations", "errorPolicy": "fail"},
            )
            if not isinstance(response, dict) or not isinstance(response.get("value"), list):
                raise SyncError("Work item batch returned an invalid response")
            returned = response["value"]
            if any(
                not isinstance(item, dict)
                or type(item.get("id")) is not int
                or not isinstance(item.get("fields"), dict)
                or ("relations" in item and not isinstance(item["relations"], list))
                for item in returned
            ):
                raise SyncError("Work item batch contained an invalid work item")
            returned_ids = [item["id"] for item in returned]
            if len(returned_ids) != len(batch) or set(returned_ids) != set(batch):
                raise SyncError("Work item batch did not return every requested ID")
            items.extend(returned)
        return items


def json_section(value):
    content = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
    longest = max((len(match.group()) for match in re.finditer(r"`+", content)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}json\n{content}\n{fence}\n"


def render_item(item):
    title = item["fields"].get("System.Title", "")
    title = html.escape(str(title).replace("\r", " ").replace("\n", " "))
    lines = [f"# Work item {item['id']}: {title}\n", "\n"]
    lines.append("## Metadata\n\n")
    lines.append(json_section({"id": item["id"], "rev": item.get("rev")}))
    for name, value in sorted(item["fields"].items()):
        lines.append(f"\n## {html.escape(name)}\n\n")
        lines.append(json_section(value))
    lines.append("\n## Relations\n\n")
    lines.append(json_section(item.get("relations", [])))
    return "".join(lines)


def work_item_type(item):
    fields = item.get("fields")
    item_type = fields.get("System.WorkItemType") if isinstance(fields, dict) else None
    if not isinstance(item_type, str) or item_type not in WORK_ITEM_TYPES:
        raise SyncError(f"Work item {item.get('id')} has an invalid System.WorkItemType")
    return item_type


def write_snapshot(items, output_dir=OUTPUT_DIR):
    rendered = {
        Path(work_item_type(item)) / f"work-item-{item['id']}.md": render_item(item)
        for item in items
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    for relative_path, content in sorted(rendered.items()):
        path = output_dir / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    for path in output_dir.rglob("*"):
        if path.is_file() and MANAGED_FILE.fullmatch(path.name):
            relative_path = path.relative_to(output_dir)
            if relative_path in rendered:
                continue
            path.unlink()


def main():
    try:
        client = AzureDevOps(
            required_env("ADO_ORGANIZATION"),
            required_env("ADO_PROJECT"),
            required_env("ADO_PAT"),
        )
        items = client.fetch_snapshot()
        write_snapshot(items)
    except (SyncError, OSError) as exc:
        print(f"Requirements sync failed: {exc}", file=sys.stderr)
        return 1
    print(f"Exported {len(items)} work items to {OUTPUT_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
