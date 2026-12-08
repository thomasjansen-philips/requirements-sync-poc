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


def item(item_id, title="Example", item_type="User Requirement"):
    return {
        "id": item_id,
        "rev": 2,
        "fields": {
            "System.Id": item_id,
            "System.Title": title,
            "System.WorkItemType": item_type,
            "System.Description": "<p>Example</p>",
            "Custom.Structured": {"b": 2, "a": 1},
        },
        "relations": [{"rel": "System.LinkTypes.Hierarchy-Reverse", "url": "https://example.test/1"}],
    }


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.client = sync.AzureDevOps("organization", "project", "token")

    def test_query_includes_area_subpaths_and_escaping(self):
        query = sync.query_for("O'Brien")
        self.assertIn("[System.TeamProject] = 'O''Brien'", query)
        self.assertIn(r"[System.AreaPath] UNDER 'Philips.PIC\Virtual Care'", query)
        for work_item_type in sync.WORK_ITEM_TYPES:
            self.assertIn(f"'{work_item_type}'", query)

    def test_batching_as_of_and_complete_results(self):
        references = [{"id": number} for number in range(1, 202)]
        responses = [
            {"asOf": "2026-01-01T00:00:00Z", "workItems": references},
            {"value": [item(number) for number in range(1, 201)]},
            {"value": [item(201)]},
        ]
        with patch.object(self.client, "post", side_effect=responses) as post:
            result = self.client.fetch_snapshot()
        self.assertEqual(len(result), 201)
        self.assertEqual([len(call.args[1]["ids"]) for call in post.call_args_list[1:]], [200, 1])
        for call in post.call_args_list[1:]:
            self.assertEqual(call.args[1]["asOf"], "2026-01-01T00:00:00Z")
            self.assertEqual(call.args[1]["$expand"], "relations")
            self.assertEqual(call.args[1]["errorPolicy"], "fail")

    def test_empty_query_is_valid(self):
        with patch.object(self.client, "post", return_value={"asOf": "now", "workItems": []}) as post:
            self.assertEqual(self.client.fetch_snapshot(), [])
        self.assertEqual(post.call_count, 1)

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
            with self.subTest(response=response), patch.object(self.client, "post", return_value=response):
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
            ):
                with self.assertRaises(sync.SyncError):
                    self.client.fetch_snapshot()

    def test_render_preserves_fields_relations_and_fences(self):
        work_item = item(42, "A <requirement>")
        work_item["fields"]["Custom.Text"] = "contains ``` fence"
        result = sync.render_item(work_item)
        self.assertIn("# Work item 42: A &lt;requirement&gt;", result)
        self.assertIn("## System.Description\n\n```json\n\"<p>Example</p>\"", result)
        self.assertIn("````json\n\"contains ``` fence\"\n````", result)
        self.assertIn(json.dumps(work_item["relations"], indent=2, sort_keys=True), result)
        self.assertIn('"rev": 2', result)

    def test_snapshot_organizes_by_type_and_removes_only_managed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            work_item_dir = output / "User Requirement"
            work_item_dir.mkdir()
            (output / "work-item-2.md").write_text("old", encoding="utf-8")
            (work_item_dir / "work-item-2.md").write_text("old", encoding="utf-8")
            (output / "notes.md").write_text("keep", encoding="utf-8")
            (work_item_dir / "work-item-0.md").write_text("keep", encoding="utf-8")
            sync.write_snapshot([item(1)], output)
            content = (work_item_dir / "work-item-1.md").read_bytes()
            sync.write_snapshot([item(1)], output)
            self.assertEqual((work_item_dir / "work-item-1.md").read_bytes(), content)
            self.assertFalse((output / "work-item-2.md").exists())
            self.assertFalse((work_item_dir / "work-item-2.md").exists())
            self.assertTrue((output / "notes.md").exists())
            self.assertTrue((work_item_dir / "work-item-0.md").exists())
            sync.write_snapshot([], output)
            self.assertFalse((work_item_dir / "work-item-1.md").exists())

    def test_snapshot_rejects_unknown_work_item_type(self):
        work_item = item(1)
        work_item["fields"]["System.WorkItemType"] = "../outside"
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(sync.SyncError):
                sync.write_snapshot([work_item], Path(directory))

    def test_snapshot_routes_items_to_their_work_item_type_folders(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            sync.write_snapshot(
                [item(1, item_type="User Requirement"), item(2, item_type="Product Requirement")],
                output,
            )
            self.assertTrue((output / "User Requirement" / "work-item-1.md").exists())
            self.assertTrue((output / "Product Requirement" / "work-item-2.md").exists())

    def test_fetch_failure_never_writes_snapshot(self):
        with patch.dict(
            sync.os.environ,
            {"ADO_ORGANIZATION": "org", "ADO_PROJECT": "project", "ADO_PAT": "token"},
        ), patch.object(sync.AzureDevOps, "fetch_snapshot", side_effect=sync.SyncError("failed")), patch.object(
            sync, "write_snapshot"
        ) as write:
            self.assertEqual(sync.main(), 1)
            write.assert_not_called()

    def test_missing_configuration_fails(self):
        with patch.dict(sync.os.environ, {}, clear=True), patch.object(sync, "write_snapshot") as write:
            self.assertEqual(sync.main(), 1)
            write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
