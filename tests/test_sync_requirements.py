import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sync_requirements.py"
SPEC = importlib.util.spec_from_file_location("sync_requirements", SCRIPT)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)


def item(
    item_id,
    title="Example",
    work_item_type="User Requirement",
    description="<p>Example</p>",
):
    return {
        "id": item_id,
        "rev": 2,
        "fields": {
            "System.Id": item_id,
            "System.Title": title,
            "System.WorkItemType": work_item_type,
            "System.State": "Active",
            "System.AreaPath": r"Philips.PIC\Virtual Care",
            "System.AssignedTo": {
                "displayName": "Example Person",
                "uniqueName": "person@example.test",
            },
            "System.Description": description,
            "Philips.Common.Product": "Virtual Care App",
            "Philips.Common.Release": "Virtual Care App 1.0",
            "Philips.Common.Rationale": "<p>Reduce workload</p>",
            "Microsoft.VSTS.Common.AcceptanceCriteria": "<ul><li>Works</li></ul>",
            "Custom.Structured": {"b": 2, "a": 1},
        },
        "relations": [
            {
                "attributes": {"isLocked": False, "name": "Related"},
                "rel": "System.LinkTypes.Related",
                "url": "https://example.test/workItems/123",
            }
        ],
    }


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.client = sync.AzureDevOps("organization", "project", "token")

    def test_query_includes_configured_area_subpaths_and_escaping(self):
        query = sync.query_for("O'Brien", r"Area\Child's")
        self.assertIn("[System.TeamProject] = 'O''Brien'", query)
        self.assertIn(r"[System.AreaPath] UNDER 'Area\Child''s'", query)
        for work_item_type in sync.WORK_ITEM_TYPES:
            self.assertIn(f"'{work_item_type}'", query)

    def test_batching_as_of_and_complete_results(self):
        references = [{"id": number} for number in range(1, 202)]
        responses = [
            {"asOf": "2026-01-01T00:00:00Z", "workItems": references},
            {"value": [item(number) for number in range(1, 201)]},
            {"value": [item(201)]},
        ]
        with patch.dict(sync.os.environ, {"ADO_AREA_PATH": "Configured Area"}), patch.object(
            self.client, "post", side_effect=responses
        ) as post:
            result = self.client.fetch_snapshot()
        self.assertEqual(len(result), 201)
        self.assertEqual(
            [len(call.args[1]["ids"]) for call in post.call_args_list[1:]], [200, 1]
        )
        self.assertIn(
            "[System.AreaPath] UNDER 'Configured Area'",
            post.call_args_list[0].args[1]["query"],
        )
        for call in post.call_args_list[1:]:
            self.assertEqual(call.args[1]["asOf"], "2026-01-01T00:00:00Z")
            self.assertEqual(call.args[1]["$expand"], "relations")
            self.assertEqual(call.args[1]["errorPolicy"], "fail")

    def test_empty_query_is_valid_fetch_but_rejected_before_snapshot_write(self):
        with patch.dict(sync.os.environ, {"ADO_AREA_PATH": "Area"}), patch.object(
            self.client, "post", return_value={"asOf": "now", "workItems": []}
        ) as post:
            self.assertEqual(self.client.fetch_snapshot(), [])
        self.assertEqual(post.call_count, 1)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(sync.SyncError, "empty work-item result"):
                sync.write_snapshot([], Path(directory))
            sync.write_snapshot([], Path(directory), allow_unsafe=True)

    def test_post_uses_pat_authentication_and_encoded_paths(self):
        client = sync.AzureDevOps("my organization", "my project", "token")
        response = io.BytesIO(b'{"workItems": [], "asOf": "now"}')
        with patch.object(sync, "urlopen", return_value=response) as urlopen:
            self.assertEqual(client.post("wiql", {"query": "example"})["asOf"], "now")
        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://dev.azure.com/my%20organization/my%20project/_apis/wit/wiql?api-version=7.1",
        )
        self.assertEqual(request.get_header("Authorization"), "Basic OnRva2Vu")
        self.assertEqual(json.loads(request.data), {"query": "example"})

    def test_http_failure_does_not_expose_pat(self):
        body = io.BytesIO(b'{"message":"Access denied for token"}')
        error = HTTPError("https://example.test", 403, "Forbidden", {}, body)
        with patch.object(sync, "urlopen", side_effect=error):
            with self.assertRaises(sync.SyncError) as raised:
                self.client.post("wiql", {})
        self.assertIn("HTTP 403", str(raised.exception))
        self.assertIn("Access denied for [REDACTED]", str(raised.exception))
        self.assertNotIn("token", str(raised.exception))

    def test_invalid_queries_fail(self):
        responses = [
            {},
            {"asOf": "", "workItems": []},
            {"asOf": "now", "workItems": [{"id": 1}, {"id": 1}]},
            {"asOf": "now", "workItems": [{"id": True}]},
        ]
        for response in responses:
            with self.subTest(response=response), patch.dict(
                sync.os.environ, {"ADO_AREA_PATH": "Area"}
            ), patch.object(self.client, "post", return_value=response):
                with self.assertRaises(sync.SyncError):
                    self.client.fetch_snapshot()

    def test_missing_duplicate_or_malformed_batch_items_fail(self):
        wiql = {"asOf": "now", "workItems": [{"id": 1}, {"id": 2}]}
        responses = [
            {},
            {"value": [item(1)]},
            {"value": [item(1), item(1)]},
            {"value": [item(1), {"id": 2, "fields": None}]},
            {"value": [item(1), {"id": 2, "fields": {}, "relations": None}]},
        ]
        for response in responses:
            with self.subTest(response=response), patch.object(
                self.client, "post", side_effect=[wiql, response]
            ), patch.dict(sync.os.environ, {"ADO_AREA_PATH": "Area"}):
                with self.assertRaises(sync.SyncError):
                    self.client.fetch_snapshot()

    def test_render_has_readable_header_sections_and_complete_metadata(self):
        work_item = item(42, "A <requirement>")
        work_item["fields"]["Custom.Text"] = "contains | and <markup>"
        result = sync.render_item(work_item)
        self.assertIn("# Work item 42: A &lt;requirement&gt;", result)
        self.assertIn("| Introduced In | Virtual Care App 1.0 |", result)
        self.assertIn("| Assigned To | Example Person (person@example.test) |", result)
        self.assertIn(
            "[Work item 123](<https://example.test/workItems/123>)", result
        )
        self.assertIn('"attributes":{"isLocked":false,"name":"Related"}', result)
        self.assertIn("## Description\n\nExample", result)
        self.assertIn("## Rationale\n\nReduce workload", result)
        self.assertIn("## Acceptance Criteria\n\n- Works", result)
        self.assertIn("---\n\n## Other metadata", result)
        self.assertIn('| Custom.Structured | {"a":1,"b":2} |', result)
        self.assertIn(r"contains \| and &lt;markup&gt;", result)
        self.assertIn("| System.Rev | 2 |", result)
        self.assertIn("| System.AssignedTo |", result)
        self.assertIn('"uniqueName":"person@example.test"', result)

    def test_rich_text_handles_links_lists_and_unsupported_source(self):
        rendered = sync.rich_text(
            '<p>See <a href="https://example.test/a">the page</a>.</p>'
            "<ol><li>First</li><li>Second</li></ol>"
        )
        self.assertIn("[the page](<https://example.test/a>)", rendered)
        self.assertIn("1. First", rendered)
        self.assertIn("2. Second", rendered)
        self.assertIn("``contains `tick``", sync.rich_text("<code>contains `tick</code>"))
        unsupported = sync.rich_text('<table><tr><td>Keep me</td></tr></table>')
        self.assertIn("Unsupported rich-text content", unsupported)
        self.assertIn("```html", unsupported)
        self.assertIn("<table>", unsupported)

    def test_rich_text_uses_safe_image_links_and_dynamic_fences(self):
        rendered = sync.rich_text('<img src="https://example.test/image.png" alt="diagram">')
        self.assertIn("![diagram](<https://example.test/image.png>)", rendered)
        preformatted = sync.rich_text("<pre>contains ``` a fence</pre>")
        self.assertIn("````\ncontains ``` a fence", preformatted)
        unsafe_link = sync.rich_text('<a href="javascript:alert(1)">unsafe</a>')
        self.assertIn("unsupported URL scheme", unsafe_link)
        self.assertIn("```html", unsafe_link)
        self.assertIn("````html", sync.rich_text("<unknown>```</unknown>"))

    def test_field_mapping_accepts_api_reference_names_by_suffix(self):
        fields = {
            "Custom.PhilipsRationale": "Reason",
            "Custom.AcceptanceCriteria": "Criteria",
            "Custom.PhilipsRelease": "1.2",
        }
        self.assertEqual(sync.field_value(fields, "Rationale"), "Reason")
        self.assertEqual(sync.field_value(fields, "AcceptanceCriteria"), "Criteria")
        self.assertEqual(sync.field_value(fields, "Release"), "1.2")

    def test_render_rejects_unknown_type_and_escapes_all_relationships(self):
        work_item = item(42)
        work_item["fields"]["System.WorkItemType"] = "Unexpected"
        with self.assertRaisesRegex(sync.SyncError, "unsupported work item type"):
            sync.render_item(work_item)
        work_item = item(42)
        work_item["relations"].append(
            {"rel": "Custom.Link", "url": "javascript:alert(1)", "attributes": {"name": "<unsafe>"}}
        )
        result = sync.render_item(work_item)
        self.assertNotIn("](<javascript:", result)
        self.assertIn("&lt;unsafe&gt;", result)

    def test_relationship_order_does_not_change_rendered_snapshot(self):
        first = item(42)
        first["relations"].append(
            {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": "https://example.test/workItems/99"}
        )
        second = item(42)
        second["relations"] = list(reversed(first["relations"]))
        self.assertEqual(sync.render_item(first), sync.render_item(second))

    def test_snapshot_adds_updates_moves_and_preserves_unchanged_files(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            sync.write_snapshot([item(1)], output)
            first = output / "User Requirement" / "work-item-1.md"
            original = first.read_bytes()
            original_mtime = first.stat().st_mtime_ns
            sync.write_snapshot([item(1)], output)
            self.assertEqual(first.read_bytes(), original)
            self.assertEqual(first.stat().st_mtime_ns, original_mtime)

            sync.write_snapshot(
                [item(1, title="Updated"), item(2)], output
            )
            self.assertIn("Updated", first.read_text(encoding="utf-8"))
            self.assertTrue((output / "User Requirement" / "work-item-2.md").exists())

            sync.write_snapshot(
                [item(1, work_item_type="Product Requirement"), item(2)], output
            )
            self.assertFalse(first.exists())
            self.assertTrue((output / "Product Requirement" / "work-item-1.md").exists())

    def test_root_level_files_migrate_and_unmanaged_files_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "work-item-42.md").write_text("legacy", encoding="utf-8")
            (output / "work-item-0.md").write_text("unmanaged", encoding="utf-8")
            (output / "notes.md").write_text("keep", encoding="utf-8")
            sync.write_snapshot([item(42)], output)
            self.assertFalse((output / "work-item-42.md").exists())
            self.assertTrue((output / "User Requirement" / "work-item-42.md").exists())
            self.assertEqual((output / "work-item-0.md").read_text(encoding="utf-8"), "unmanaged")
            self.assertEqual((output / "notes.md").read_text(encoding="utf-8"), "keep")

    def test_removal_guard_allows_exactly_twenty_percent_and_rejects_more(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            original_items = [item(number) for number in range(1, 6)]
            sync.write_snapshot(original_items, output)
            sync.write_snapshot(original_items[:4], output)
            before = {
                path: path.read_bytes()
                for path in sync.managed_files(output)
            }
            with self.assertRaisesRegex(sync.SyncError, "more than 20%"):
                sync.write_snapshot(original_items[:2], output)
            self.assertEqual(
                before,
                {path: path.read_bytes() for path in sync.managed_files(output)},
            )

    def test_empty_and_over_threshold_removal_need_override(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            sync.write_snapshot([item(1), item(2)], output)
            with self.assertRaisesRegex(sync.SyncError, "empty work-item result"):
                sync.write_snapshot([], output)
            with self.assertRaisesRegex(sync.SyncError, "more than 20%"):
                sync.write_snapshot([item(1)], output)
            sync.write_snapshot([], output, allow_unsafe=True)
            self.assertEqual(sync.managed_files(output), [])

    def test_override_is_manual_only(self):
        with patch.dict(
            sync.os.environ,
            {"SYNC_ALLOW_UNSAFE_SYNC": "true", "GITHUB_EVENT_NAME": "workflow_dispatch"},
        ):
            self.assertTrue(sync.manual_override_requested())
        with patch.dict(
            sync.os.environ,
            {"SYNC_ALLOW_UNSAFE_SYNC": "true", "GITHUB_EVENT_NAME": "schedule"},
        ), self.assertRaisesRegex(sync.SyncError, "only for manual runs"):
            sync.manual_override_requested()

    def test_fetch_failure_never_writes_snapshot(self):
        with patch.dict(
            sync.os.environ,
            {
                "ADO_ORGANIZATION": "org",
                "ADO_PROJECT": "project",
                "ADO_PAT": "token",
                "ADO_AREA_PATH": "Area",
            },
        ), patch.object(
            sync.AzureDevOps, "fetch_snapshot", side_effect=sync.SyncError("failed")
        ), patch.object(sync, "write_snapshot") as write:
            self.assertEqual(sync.main(["--output-dir", "unused"]), 1)
            write.assert_not_called()

    def test_missing_configuration_fails(self):
        with patch.dict(sync.os.environ, {}, clear=True), patch.object(
            sync, "write_snapshot"
        ) as write:
            self.assertEqual(sync.main([]), 1)
            write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
