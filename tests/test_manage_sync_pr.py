import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "manage_sync_pr.py"
SPEC = importlib.util.spec_from_file_location("manage_sync_pr", SCRIPT)
sync_pr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync_pr)


class ManageSyncPrTests(unittest.TestCase):
    def test_selects_only_sync_pr_for_this_base_and_repository(self):
        requests = [
            {
                "number": 1,
                "headRefName": "requirements-sync-1-1",
                "baseRefName": "main",
                "headRepositoryOwner": {"login": "Example"},
                "headRepository": {"nameWithOwner": "example/repo"},
            },
            {
                "number": 2,
                "headRefName": "requirements-sync-2-1",
                "baseRefName": "develop",
                "headRepositoryOwner": {"login": "example"},
                "headRepository": {"nameWithOwner": "example/repo"},
            },
            {
                "number": 3,
                "headRefName": "user-branch",
                "baseRefName": "main",
                "headRepositoryOwner": {"login": "example"},
                "headRepository": {"nameWithOwner": "example/repo"},
            },
            {
                "number": 4,
                "headRefName": "requirements-sync-fork",
                "baseRefName": "main",
                "headRepositoryOwner": {"login": "fork"},
                "headRepository": {"nameWithOwner": "fork/repo"},
            },
        ]
        self.assertEqual(
            sync_pr.select_open_sync_pr(requests, "main", "example", "example/repo")["number"], 1
        )

    def test_duplicate_sync_prs_fail_safely(self):
        duplicate = {
            "headRefName": "requirements-sync-one",
            "baseRefName": "main",
            "headRepositoryOwner": {"login": "example"},
            "headRepository": {"nameWithOwner": "example/repo"},
        }
        with self.assertRaisesRegex(sync_pr.WorkflowError, "More than one"):
            sync_pr.select_open_sync_pr(
                [duplicate, duplicate], "main", "example", "example/repo"
            )

    def test_rejects_unmanaged_paths_and_non_bot_commits(self):
        sync_pr.validate_managed_paths(
            ["requirements/azure-devops/User Requirement/work-item-1.md"]
        )
        with self.assertRaisesRegex(sync_pr.WorkflowError, "outside"):
            sync_pr.validate_managed_paths(["README.md"])
        sync_pr.validate_bot_authors([sync_pr.BOT_EMAIL])
        with self.assertRaisesRegex(sync_pr.WorkflowError, "non-automation"):
            sync_pr.validate_bot_authors(["human@example.test"])

    def test_merges_generated_body_without_losing_human_text(self):
        human = "Human-authored notes.\n"
        body = sync_pr.merge_generated_section(human)
        self.assertIn(human, body)
        self.assertIn(sync_pr.BODY_START, body)
        self.assertIn("Impact analysis", body)
        updated = sync_pr.merge_generated_section(body, "Updated report")
        self.assertEqual(updated.count(sync_pr.BODY_START), 1)
        self.assertIn("Human-authored notes.", updated)
        self.assertIn("Updated report", updated)

    def test_rejects_incomplete_generated_body_markers(self):
        with self.assertRaisesRegex(sync_pr.WorkflowError, "incomplete"):
            sync_pr.merge_generated_section(
                f"Human text\n{sync_pr.BODY_START}\npartial"
            )

    def test_prepare_creates_fresh_run_branch_when_no_sync_pr_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "outputs.txt"
            worktree = Path(directory) / "worktree"
            responses = iter(
                [
                    None,
                    type("Result", (), {"stdout": "[]", "returncode": 0})(),
                    None,
                ]
            )
            with patch.dict(
                sync_pr.os.environ,
                {
                    "GITHUB_REPOSITORY_OWNER": "example",
                    "GITHUB_REPOSITORY": "example/repo",
                    "GITHUB_RUN_ID": "123",
                    "GITHUB_RUN_ATTEMPT": "2",
                    "GITHUB_OUTPUT": str(output),
                },
            ), patch.object(sync_pr, "git", side_effect=lambda *a, **k: next(responses)) as git, patch.object(
                sync_pr, "gh", return_value=type("Result", (), {"stdout": "[]", "returncode": 0})()
            ), patch.object(sync_pr, "append_output") as append:
                sync_pr.prepare("main", worktree)
            self.assertEqual(git.call_count, 2)
            self.assertEqual(git.call_args_list[-1].args[:3], ("worktree", "add", "--detach"))
            values = append.call_args.args[0]
            self.assertEqual(values["branch"], "requirements-sync-123-2")
            self.assertEqual(values["pr_number"], "")
            self.assertEqual(values["base"], "main")

    def test_prepare_merges_latest_base_into_existing_pr(self):
        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory) / "worktree"
            pr = {
                "number": 14,
                "headRefName": "requirements-sync-123-1",
                "baseRefName": "main",
                "headRepositoryOwner": {"login": "example"},
                "headRepository": {"nameWithOwner": "example/repo"},
            }

            def git(*args, **kwargs):
                command = args
                if command[:2] == ("log", "--format=%ae"):
                    return type("Result", (), {"stdout": sync_pr.BOT_EMAIL + "\n"})()
                if command[:2] == ("diff", "--name-only"):
                    return type("Result", (), {"stdout": ""})()
                return type("Result", (), {"stdout": ""})()

            with patch.dict(
                sync_pr.os.environ,
                {
                    "GITHUB_REPOSITORY_OWNER": "example",
                    "GITHUB_REPOSITORY": "example/repo",
                    "GITHUB_RUN_ID": "123",
                },
            ), patch.object(sync_pr, "git", side_effect=git) as git_mock, patch.object(
                sync_pr,
                "gh",
                return_value=type(
                    "Result",
                    (),
                    {"stdout": json.dumps([pr]), "returncode": 0},
                )(),
            ), patch.object(sync_pr, "append_output") as append:
                sync_pr.prepare("main", worktree)
            self.assertTrue(
                any(call.args[:2] == ("merge", "--no-edit") for call in git_mock.call_args_list)
            )
            self.assertEqual(append.call_args.args[0]["pr_number"], "14")
            self.assertEqual(
                append.call_args.args[0]["branch"], "requirements-sync-123-1"
            )

    def test_prepare_stops_on_merge_conflict_before_outputs_or_push(self):
        pr = {
            "number": 14,
            "headRefName": "requirements-sync-123-1",
            "baseRefName": "main",
            "headRepositoryOwner": {"login": "example"},
            "headRepository": {"nameWithOwner": "example/repo"},
        }

        def git(*args, **kwargs):
            if args[:2] == ("merge", "--no-edit"):
                raise sync_pr.WorkflowError("merge conflict")
            if args[:2] == ("log", "--format=%ae"):
                return type("Result", (), {"stdout": sync_pr.BOT_EMAIL})()
            return type("Result", (), {"stdout": ""})()

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            sync_pr.os.environ,
            {
                "GITHUB_REPOSITORY_OWNER": "example",
                "GITHUB_REPOSITORY": "example/repo",
                "GITHUB_RUN_ID": "123",
            },
        ), patch.object(sync_pr, "git", side_effect=git), patch.object(
            sync_pr,
            "gh",
            return_value=type(
                "Result", (), {"stdout": json.dumps([pr]), "returncode": 0}
            )(),
        ), patch.object(sync_pr, "append_output") as append:
            with self.assertRaisesRegex(sync_pr.WorkflowError, "merge conflict"):
                sync_pr.prepare("main", Path(directory) / "worktree")
            append.assert_not_called()

    def test_publish_noop_does_not_push_or_create_pr(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            sync_pr, "git", return_value=type("Result", (), {"returncode": 0})()
        ) as git, patch.object(sync_pr, "gh") as gh:
            sync_pr.publish("main", "requirements-sync-1-1", "", Path(directory))
        self.assertFalse(any(call.args[0] == "push" for call in git.call_args_list))
        gh.assert_not_called()

    def test_publish_closes_existing_pr_when_diff_is_reverted(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            sync_pr,
            "git",
            return_value=type("Result", (), {"returncode": 0})(),
        ), patch.object(sync_pr, "gh") as gh:
            sync_pr.publish(
                "main", "requirements-sync-1-1", "25", Path(directory)
            )
        self.assertEqual(gh.call_args.args[:3], ("pr", "close", "25"))
        self.assertIn("--delete-branch", gh.call_args.args)

    def test_publish_creates_pr_with_generated_section(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args, **kwargs):
                if args[:2] == ("diff", "--quiet") and kwargs.get("check") is False:
                    return type("Result", (), {"returncode": 1})()
                if args[:2] == ("diff", "--cached") and kwargs.get("check") is False:
                    return type("Result", (), {"returncode": 1})()
                return type("Result", (), {"returncode": 0})()

            captured_body = []

            def gh(*args, **kwargs):
                if args[:2] == ("pr", "create"):
                    body_path = Path(args[args.index("--body-file") + 1])
                    captured_body.append(body_path.read_text(encoding="utf-8"))
                return type("Result", (), {"stdout": ""})()

            with patch.object(sync_pr, "git", side_effect=git), patch.object(
                sync_pr, "gh", side_effect=gh
            ) as gh_mock:
                sync_pr.publish(
                    "main", "requirements-sync-123-1", "", Path(directory)
                )
                body = captured_body[0]
                self.assertIn(sync_pr.BODY_START, body)
                self.assertIn("Impact analysis", body)

    def test_publish_updates_existing_pr_description_without_overwriting_other_text(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args, **kwargs):
                if args[:2] == ("diff", "--quiet") and kwargs.get("check") is False:
                    return type("Result", (), {"returncode": 1})()
                if args[:2] == ("diff", "--cached") and kwargs.get("check") is False:
                    return type("Result", (), {"returncode": 0})()
                return type("Result", (), {"returncode": 0})()

            body = {
                "body": "Keep these human notes.\n\n"
                + sync_pr.BODY_START
                + "\nold report\n"
                + sync_pr.BODY_END
            }
            captured_body = []

            def gh(*args, **kwargs):
                if args[:3] == ("pr", "view", "25"):
                    return type("Result", (), {"stdout": json.dumps(body)})()
                if args[:2] == ("pr", "edit"):
                    body_path = Path(args[args.index("--body-file") + 1])
                    captured_body.append(body_path.read_text(encoding="utf-8"))
                return type("Result", (), {"stdout": ""})()

            with patch.object(sync_pr, "git", side_effect=git), patch.object(
                sync_pr, "gh", side_effect=gh
            ):
                sync_pr.publish(
                    "main", "requirements-sync-123-1", "25", Path(directory)
                )
                updated = captured_body[0]
                self.assertIn("Keep these human notes.", updated)
                self.assertIn("Not generated by this synchronization workflow", updated)
                self.assertEqual(updated.count(sync_pr.BODY_START), 1)


if __name__ == "__main__":
    unittest.main()
