#!/usr/bin/env python3
"""Export an Azure DevOps work-item snapshot as readable Markdown files."""

import argparse
import base64
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT / "requirements" / "azure-devops"
AREA_PATH = r"Philips.PIC\Virtual Care"
WORK_ITEM_TYPES = ("User Requirement", "Product Requirement", "Requirement")
MANAGED_FILE = re.compile(r"work-item-([1-9][0-9]*)\.md\Z")
BATCH_SIZE = 200
REMOVAL_THRESHOLD_NUMERATOR = 1
REMOVAL_THRESHOLD_DENOMINATOR = 5


class SyncError(Exception):
    pass


def required_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SyncError(f"Missing required environment variable: {name}")
    return value


def wiql_string(value):
    return "'" + value.replace("'", "''") + "'"


def query_for(project, area_path=AREA_PATH):
    types = ", ".join(wiql_string(item) for item in WORK_ITEM_TYPES)
    return (
        "SELECT [System.Id] FROM WorkItems "
        f"WHERE [System.TeamProject] = {wiql_string(project)} "
        f"AND [System.AreaPath] UNDER {wiql_string(area_path)} "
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
        result = self.post(
            "wiql", {"query": query_for(self.project, required_env("ADO_AREA_PATH"))}
        )
        if not isinstance(result, dict):
            raise SyncError("WIQL returned an invalid response")
        references = result.get("workItems")
        as_of = result.get("asOf")
        if not isinstance(references, list) or not isinstance(as_of, str) or not as_of:
            raise SyncError("WIQL response is missing workItems or asOf")
        ids = []
        for reference in references:
            if (
                not isinstance(reference, dict)
                or type(reference.get("id")) is not int
                or reference["id"] <= 0
            ):
                raise SyncError("WIQL returned an invalid work item ID")
            ids.append(reference["id"])
        if len(set(ids)) != len(ids):
            raise SyncError("WIQL returned duplicate work item IDs")

        items = []
        for offset in range(0, len(ids), BATCH_SIZE):
            batch = ids[offset : offset + BATCH_SIZE]
            response = self.post(
                "workitemsbatch",
                {
                    "ids": batch,
                    "asOf": as_of,
                    "$expand": "relations",
                    "errorPolicy": "fail",
                },
            )
            if not isinstance(response, dict) or not isinstance(
                response.get("value"), list
            ):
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


def safe_url(value):
    if not isinstance(value, str) or not value.strip():
        return None
    parts = urlsplit(value.strip())
    if parts.scheme.lower() not in ("http", "https", "mailto") and not (
        not parts.scheme and value.startswith(("/", "#"))
    ):
        return None
    return quote(value.strip(), safe=":/?#[]@!$&'*+,;=%")


def markdown_text(value):
    value = str(value).replace("\r\n", "\n").replace("\r", "\n")
    value = escape(value, quote=False)
    return re.sub(r"([\\`*_{}\[\]#+.!|])", r"\\\1", value)


class RichTextConverter(HTMLParser):
    BLOCK_TAGS = {
        "address",
        "article",
        "aside",
        "div",
        "footer",
        "header",
        "main",
        "nav",
        "p",
        "section",
    }
    KNOWN_TAGS = BLOCK_TAGS | {
        "a",
        "b",
        "blockquote",
        "br",
        "caption",
        "code",
        "dd",
        "del",
        "dl",
        "dt",
        "em",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "i",
        "img",
        "li",
        "ol",
        "pre",
        "s",
        "small",
        "span",
        "strike",
        "strong",
        "sub",
        "sup",
        "u",
        "ul",
    }

    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.source = source
        self.output = []
        self.unsupported = set()
        self.links = []
        self.lists = []
        self.pre_depth = 0
        self.pre_markers = []
        self.pre_blocks = []
        self.pre_stack = []
        self.code_markers = []
        self.code_blocks = []
        self.code_stack = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag not in self.KNOWN_TAGS:
            self.unsupported.add(tag)
            return
        if self.pre_depth and tag != "pre":
            return
        if tag == "span" and attributes.get("style"):
            self.unsupported.add("span style")
        if tag in self.BLOCK_TAGS:
            self.output.append("\n\n")
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.output.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in ("strong", "b"):
            self.output.append("**")
        elif tag in ("em", "i"):
            self.output.append("*")
        elif tag in ("del", "s", "strike"):
            self.output.append("~~")
        elif tag == "code":
            marker = f"\x00CODE{len(self.code_markers)}\x00"
            self.code_markers.append(marker)
            self.code_blocks.append([])
            self.code_stack.append(self.code_blocks[-1])
            self.output.append(marker)
        elif tag == "pre":
            self.pre_depth += 1
            marker = f"\x00PRE{len(self.pre_markers)}\x00"
            self.pre_markers.append(marker)
            self.pre_blocks.append([])
            self.pre_stack.append(self.pre_blocks[-1])
            self.output.extend(["\n\n", marker, "\n\n"])
        elif tag == "br":
            self.output.append("  \n")
        elif tag == "hr":
            self.output.append("\n\n---\n\n")
        elif tag == "blockquote":
            self.output.append("\n\n> ")
        elif tag in ("ul", "ol"):
            self.lists.append({"tag": tag, "index": 0})
            self.output.append("\n")
        elif tag == "li":
            self.output.append("\n" + "  " * max(0, len(self.lists) - 1))
            if self.lists and self.lists[-1]["tag"] == "ol":
                self.lists[-1]["index"] += 1
                self.output.append(f"{self.lists[-1]['index']}. ")
            else:
                self.output.append("- ")
        elif tag == "a":
            href = safe_url(attributes.get("href"))
            self.links.append(href)
            if href:
                self.output.append("[")
            elif attributes.get("href"):
                self.unsupported.add("link with unsupported URL scheme")
        elif tag == "img":
            source = safe_url(attributes.get("src"))
            if source:
                self.output.append(
                    f"![{markdown_text(attributes.get('alt', ''))}](<{source}>)"
                )
            else:
                self.unsupported.add("image without a safe source URL")

    def handle_endtag(self, tag):
        if tag not in self.KNOWN_TAGS:
            return
        if self.pre_depth and tag != "pre":
            return
        if tag in self.BLOCK_TAGS or tag.startswith("h"):
            self.output.append("\n\n")
        elif tag in ("strong", "b"):
            self.output.append("**")
        elif tag in ("em", "i"):
            self.output.append("*")
        elif tag in ("del", "s", "strike"):
            self.output.append("~~")
        elif tag == "code":
            if self.code_stack:
                self.code_stack.pop()
        elif tag == "pre":
            self.pre_depth = max(0, self.pre_depth - 1)
            if self.pre_stack:
                self.pre_stack.pop()
        elif tag == "blockquote":
            self.output.append("\n\n")
        elif tag == "a":
            href = self.links.pop() if self.links else None
            if href:
                self.output.append(f"](<{href}>)")
        elif tag in ("ul", "ol") and self.lists:
            self.lists.pop()
            self.output.append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if self.pre_depth:
            self.pre_stack[-1].append(data)
        elif self.code_stack:
            self.code_stack[-1].append(data)
        else:
            self.output.append(markdown_text(data))


def literal_fence(value, language=""):
    longest = max(
        (len(match.group()) for match in re.finditer(r"`+", value)), default=0
    )
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{value}\n{fence}"


def inline_code(value):
    if "\n" in value or "\r" in value:
        return literal_fence(value)
    longest = max(
        (len(match.group()) for match in re.finditer(r"`+", value)), default=0
    )
    fence = "`" * (longest + 1)
    padding = " " if value.startswith("`") or value.endswith("`") else ""
    return f"{fence}{padding}{value}{padding}{fence}"


def rich_text(value):
    if value is None or value == "":
        return "Not provided"
    if not isinstance(value, str):
        return literal_fence(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True), "json")
    converter = RichTextConverter(value)
    converter.feed(value)
    converter.close()
    rendered = "".join(converter.output)
    for marker, content in zip(converter.pre_markers, converter.pre_blocks):
        rendered = rendered.replace(marker, literal_fence("".join(content)))
    for marker, content in zip(converter.code_markers, converter.code_blocks):
        rendered = rendered.replace(marker, inline_code("".join(content)))
    rendered = re.sub(r"[ \t]+\n", "\n", rendered)
    rendered = re.sub(r"\n{3,}", "\n\n", rendered).strip()
    if converter.unsupported:
        warning = (
            "> **Conversion note:** Unsupported rich-text content "
            f"({', '.join(sorted(converter.unsupported))}) is retained below as source HTML."
        )
        return (
            f"{rendered}\n\n{warning}\n\n"
            f"{literal_fence(value, 'html')}"
            if rendered
            else f"{warning}\n\n{literal_fence(value, 'html')}"
        )
    return rendered or "Not provided"


def field_for_suffix(fields, suffix, preferred=()):
    for candidate in preferred:
        if candidate in fields:
            return candidate
    normalized_suffix = re.sub(r"[^a-z0-9]", "", suffix.casefold())
    matches = [
        key
        for key in fields
        if re.sub(r"[^a-z0-9]", "", key.rsplit(".", 1)[-1].casefold()).endswith(
            normalized_suffix
        )
    ]
    return sorted(matches)[0] if matches else None


def field_value(fields, suffix, preferred=()):
    key = field_for_suffix(fields, suffix, preferred)
    return fields.get(key) if key else None


def display_value(value, identity=False):
    if value is None or value == "":
        return "Not set"
    if identity and isinstance(value, dict):
        name = value.get("displayName")
        unique_name = value.get("uniqueName")
        if name and unique_name and name != unique_name:
            return f"{name} ({unique_name})"
        if name:
            return str(name)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def table_cell(value):
    value = escape(str(value), quote=False).replace("|", r"\|")
    value = value.replace("`", r"\`")
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def safe_markdown_link(label, url):
    safe = safe_url(url)
    if not safe:
        return markdown_text(label)
    return f"[{markdown_text(label)}](<{safe}>)"


def relation_summary(relation):
    if not isinstance(relation, dict):
        return table_cell(json.dumps(relation, ensure_ascii=False, sort_keys=True))
    attributes = relation.get("attributes")
    attributes = attributes if isinstance(attributes, dict) else {}
    url = relation.get("url")
    target_match = re.search(r"/workitems/([1-9][0-9]*)/?$", url or "", re.I)
    target = target_match.group(1) if target_match else None
    label = str(attributes.get("name") or relation.get("rel") or "Related item")
    display = safe_markdown_link(
        f"Work item {target}" if target else label,
        url,
    ) if url else markdown_text(label)
    details = json.dumps(relation, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    details = table_cell(details)
    longest = max(
        (len(match.group()) for match in re.finditer(r"`+", details)), default=0
    )
    fence = "`" * (longest + 1)
    return f"{display} — {fence}{details}{fence}"


def render_item(item):
    if type(item.get("id")) is not int or item["id"] <= 0:
        raise SyncError("Cannot render a work item with an invalid ID")
    fields = item.get("fields")
    if not isinstance(fields, dict):
        raise SyncError(f"Work item {item['id']} has invalid fields")
    work_item_type = fields.get("System.WorkItemType")
    if work_item_type not in WORK_ITEM_TYPES:
        raise SyncError(f"Work item {item['id']} has an unsupported work item type")

    title = str(fields.get("System.Title") or "")
    title = markdown_text(title.replace("\r", " ").replace("\n", " "))
    area_key = field_for_suffix(fields, "AreaPath", ("System.AreaPath",))
    state_key = field_for_suffix(fields, "State", ("System.State",))
    assigned_key = field_for_suffix(fields, "AssignedTo", ("System.AssignedTo",))
    product_key = field_for_suffix(fields, "Product", ("Philips.Common.Product",))
    release_key = field_for_suffix(fields, "Release", ("Philips.Common.Release",))
    description_key = field_for_suffix(fields, "Description", ("System.Description",))
    rationale_key = field_for_suffix(
        fields, "Rationale", ("Philips.Common.Rationale", "Philips.Rationale")
    )
    acceptance_key = field_for_suffix(
        fields,
        "AcceptanceCriteria",
        (
            "Microsoft.VSTS.Common.AcceptanceCriteria",
            "Philips.Common.AcceptanceCriteria",
        ),
    )

    header_rows = [
        ("ID", str(item["id"])),
        ("Title", str(fields.get("System.Title") or "Not set")),
        ("Type", str(work_item_type)),
        ("State", display_value(fields.get(state_key) if state_key else None)),
        ("Area", display_value(fields.get(area_key) if area_key else None)),
        (
            "Assigned To",
            display_value(fields.get(assigned_key) if assigned_key else None, identity=True),
        ),
        (
            "Product",
            display_value(fields.get(product_key) if product_key else None),
        ),
        (
            "Introduced In",
            display_value(fields.get(release_key) if release_key else None),
        ),
    ]
    relations = item.get("relations") or []
    if not isinstance(relations, list):
        raise SyncError(f"Work item {item['id']} has invalid relations")
    relations = sorted(
        relations,
        key=lambda relation: json.dumps(
            relation, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ),
    )
    links = "<br>".join(relation_summary(relation) for relation in relations) or "None"

    lines = [
        f"# Work item {item['id']}: {title}",
        "",
        "| Metadata | Value |",
        "| --- | --- |",
    ]
    lines.extend(f"| {table_cell(name)} | {table_cell(value)} |" for name, value in header_rows)
    lines.append(f"| Links | {links} |")

    sections = (
        ("Description", description_key),
        ("Rationale", rationale_key),
        ("Acceptance Criteria", acceptance_key),
    )
    for heading, key in sections:
        lines.extend(
            [
                "",
                f"## {heading}",
                "",
                rich_text(fields.get(key) if key else None),
            ]
        )

    header_keys = {
        "System.Id",
        "System.Title",
        "System.WorkItemType",
        state_key,
        area_key,
        product_key,
        release_key,
        description_key,
        rationale_key,
        acceptance_key,
    }
    if not isinstance(fields.get(assigned_key) if assigned_key else None, dict):
        header_keys.add(assigned_key)
    header_keys.discard(None)
    other_fields = {
        key: value for key, value in fields.items() if key not in header_keys
    }
    other_fields["System.Rev"] = item.get("rev")
    lines.extend(["", "---", "", "## Other metadata", "", "| Field | Value |", "| --- | --- |"])
    for name, value in sorted(other_fields.items()):
        lines.append(
            f"| {table_cell(name)} | {table_cell(display_value(value))} |"
        )
    return "\n".join(lines) + "\n"


def managed_files(output_dir):
    paths = []
    if not output_dir.exists():
        return paths
    for path in output_dir.iterdir():
        if path.is_file() and MANAGED_FILE.fullmatch(path.name):
            paths.append(path)
        elif path.is_dir() and path.name in WORK_ITEM_TYPES:
            paths.extend(
                child
                for child in path.iterdir()
                if child.is_file() and MANAGED_FILE.fullmatch(child.name)
            )
    return sorted(paths)


def validate_removals(existing_ids, incoming_ids, allow_unsafe=False):
    if not incoming_ids and not allow_unsafe:
        raise SyncError(
            "Azure DevOps returned an empty work-item result; refusing to remove "
            "snapshot files. Investigate access and scope, then use the manual "
            "workflow override only if the empty result is expected."
        )
    removed = existing_ids - incoming_ids
    if (
        existing_ids
        and len(removed) * REMOVAL_THRESHOLD_DENOMINATOR
        > len(existing_ids) * REMOVAL_THRESHOLD_NUMERATOR
        and not allow_unsafe
    ):
        raise SyncError(
            f"Refusing to remove {len(removed)} of {len(existing_ids)} existing "
            "work items (more than 20%). Investigate access and scope, then use "
            "the manual workflow override only if the removals are expected."
        )
    return removed


def write_snapshot(items, output_dir=OUTPUT_DIR, allow_unsafe=False):
    rendered = {}
    ids = set()
    for item in items:
        item_id = item.get("id")
        if type(item_id) is not int or item_id <= 0 or item_id in ids:
            raise SyncError("Snapshot contains an invalid or duplicate work item ID")
        ids.add(item_id)
        fields = item.get("fields")
        work_item_type = fields.get("System.WorkItemType") if isinstance(fields, dict) else None
        if work_item_type not in WORK_ITEM_TYPES:
            raise SyncError(f"Work item {item_id} has an unsupported work item type")
        rendered[Path(work_item_type) / f"work-item-{item_id}.md"] = render_item(item)

    current_files = managed_files(output_dir)
    existing_ids = {
        int(match.group(1))
        for path in current_files
        if (match := MANAGED_FILE.fullmatch(path.name))
    }
    validate_removals(existing_ids, ids, allow_unsafe=allow_unsafe)

    output_dir.mkdir(parents=True, exist_ok=True)
    expected_paths = {output_dir / relative for relative in rendered}
    for path, content in sorted(
        ((output_dir / relative, content) for relative, content in rendered.items())
    ):
        if path.exists() and path.read_text(encoding="utf-8") == content:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    for path in current_files:
        if path not in expected_paths:
            path.unlink()


def manual_override_requested():
    requested = os.environ.get("SYNC_ALLOW_UNSAFE_SYNC", "").strip().lower() == "true"
    if requested and os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
        raise SyncError("The unsafe-sync override is available only for manual runs")
    return requested


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args(argv)
    try:
        allow_unsafe = manual_override_requested()
        client = AzureDevOps(
            required_env("ADO_ORGANIZATION"),
            required_env("ADO_PROJECT"),
            required_env("ADO_PAT"),
        )
        items = client.fetch_snapshot()
        write_snapshot(items, args.output_dir, allow_unsafe=allow_unsafe)
    except (SyncError, OSError) as exc:
        print(f"Requirements sync failed: {exc}", file=sys.stderr)
        return 1
    print(f"Exported {len(items)} work items to {args.output_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
