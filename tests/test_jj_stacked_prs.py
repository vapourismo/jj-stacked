import contextlib
import io
import unittest
from unittest.mock import call, patch

import jj_stacked_prs as stacked


def bookmarks(**items):
    return {
        name: stacked.Bookmark(commit_id, description)
        for name, (commit_id, description) in items.items()
    }


class DescriptionTests(unittest.TestCase):
    def test_get_bookmarks_parses_multiline_unicode_and_blank_descriptions(self):
        output = 'feature\tc1\t"Título ✨\\n\\nBody π\\n"\nblank\tc2\t""\n'
        with patch.object(stacked, "run_command", return_value=output) as run:
            result = stacked.get_bookmarks()

        self.assertEqual(
            result["feature"], stacked.Bookmark("c1", "Título ✨\n\nBody π\n")
        )
        self.assertEqual(result["blank"], stacked.Bookmark("c2", ""))
        self.assertIn("escape_json()", run.call_args.args[0][4])

    def test_description_uses_first_line_and_trims_only_surrounding_blank_lines(self):
        title, body = stacked.split_pr_description(
            "Unicode ✨\n\n  \nFirst\n\n  indented  \n\n"
        )
        self.assertEqual(title, "Unicode ✨")
        self.assertEqual(body, "First\n\n  indented  ")

    def test_blank_descriptions_have_no_title_or_body(self):
        self.assertEqual(stacked.split_pr_description(""), ("", ""))
        self.assertEqual(stacked.split_pr_description("\nbody"), ("", "body"))


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.bookmarks = bookmarks(
            main=("c0", "Main"),
            local=("c1", "Local"),
            open=("c2", "Open"),
            merged=("c3", "Merged"),
            closed=("c4", "Closed"),
            fresh=("c5", "Fresh"),
        )

    def test_candidates_intersect_local_and_github_and_exclude_default(self):
        github = {"main", "open", "merged", "closed", "fresh", "remote"}
        prs = [
            {"headRefName": "open", "state": "OPEN"},
            {"headRefName": "merged", "state": "MERGED"},
            {"headRefName": "closed", "state": "CLOSED"},
        ]
        self.assertEqual(
            stacked.find_pr_candidates(self.bookmarks, github, prs, "main"),
            {"closed", "fresh"},
        )

    def test_any_open_or_merged_pr_suppresses_branch_but_closed_only_does_not(self):
        github = {"closed-then-open", "closed-only"}
        bms = bookmarks(
            **{
                "closed-then-open": ("c1", "One"),
                "closed-only": ("c2", "Two"),
            }
        )
        prs = [
            {"headRefName": "closed-then-open", "state": "CLOSED"},
            {"headRefName": "closed-then-open", "state": "OPEN"},
            {"headRefName": "closed-only", "state": "CLOSED"},
        ]
        self.assertEqual(
            stacked.find_pr_candidates(bms, github, prs, "main"),
            {"closed-only"},
        )


class BehindDefaultTests(unittest.TestCase):
    def test_finds_only_strict_ancestors_across_all_merge_parents(self):
        commits = {
            "main": "merge",
            "behind": "left",
            "merge-parent": "right",
            "deep-behind": "root",
            "equal-tip": "merge",
            "ahead": "ahead",
            "diverged": "diverged",
        }
        parents = {
            "merge": ["left", "right"],
            "left": ["root"],
            "right": ["root"],
            "ahead": ["merge"],
            "diverged": ["root"],
            "root": [],
        }

        self.assertEqual(
            stacked.find_bookmarks_behind_default("main", commits, parents),
            {"behind", "merge-parent", "deep-behind"},
        )

    def test_returns_empty_when_default_bookmark_is_not_local(self):
        self.assertEqual(
            stacked.find_bookmarks_behind_default(
                "main",
                {"old": "c0", "feature": "c1"},
                {"c1": ["c0"], "c0": []},
            ),
            set(),
        )


class OrderingAndPromptTests(unittest.TestCase):
    def test_orders_ancestors_first_and_uses_alphabetical_ready_order(self):
        commits = {"z-parent": "c1", "a-child": "c2", "b-other": "d1"}
        reverse = {"c1": ["z-parent"], "c2": ["a-child"], "d1": ["b-other"]}
        parents = {"c1": ["root"], "c2": ["c1"], "d1": ["root"], "root": []}
        self.assertEqual(
            stacked.order_bookmarks_ancestor_first(
                set(commits), commits, reverse, parents
            ),
            ["b-other", "z-parent", "a-child"],
        )

    def test_prompt_accepts_short_and_long_choices_case_insensitively(self):
        cases = {
            "y": "regular",
            " YeS ": "regular",
            "d": "draft",
            " DrAfT ": "draft",
            "n": "skip",
            " No ": "skip",
        }
        for answer, expected in cases.items():
            with self.subTest(answer=answer):
                with contextlib.redirect_stdout(io.StringIO()):
                    result = stacked.prompt_for_pr(
                        "feature", "Title", "main", lambda _: answer
                    )
                self.assertEqual(result, expected)

    def test_prompt_retries_invalid_input_and_shows_three_choices(self):
        answers = iter(["maybe", " DRAFT "])
        prompts = []
        output = io.StringIO()

        def answer(prompt):
            prompts.append(prompt)
            return next(answers)

        with contextlib.redirect_stdout(output):
            result = stacked.prompt_for_pr("feature", "Title", "main", answer)
        self.assertEqual(result, "draft")
        self.assertEqual(prompts, ["Create PR? [y/d/n] "] * 2)
        self.assertIn("Please answer 'y', 'd', or 'n'.", output.getvalue())

    def test_prompt_returns_none_on_eof(self):
        def eof(_):
            raise EOFError

        self.assertIsNone(stacked.prompt_for_pr("feature", "Title", "main", eof))


class CreationTests(unittest.TestCase):
    def setUp(self):
        self.bookmarks = bookmarks(
            parent=("c1", "Parent title\n\nParent body"),
            child=("c2", "Child title\n\nChild body"),
        )
        self.commits = {name: bm.commit_id for name, bm in self.bookmarks.items()}
        self.reverse = {"c1": ["parent"], "c2": ["child"]}
        self.parents = {"c1": ["root"], "c2": ["c1"], "root": []}

    @patch("builtins.input", side_effect=["y", "draft"])
    @patch.object(stacked, "create_pr")
    def test_mixed_pr_types_use_dynamic_stacked_bases_and_exact_arguments(
        self, create, _input
    ):
        successful, count = stacked.create_missing_prs(
            {"child", "parent"},
            self.bookmarks,
            self.commits,
            self.reverse,
            self.parents,
            set(),
            "main",
            False,
        )
        self.assertEqual(successful, {"parent", "child"})
        self.assertEqual(count, 2)
        self.assertEqual(
            create.call_args_list,
            [
                call("parent", "main", "Parent title", "Parent body", False),
                call("child", "parent", "Child title", "Child body", True),
            ],
        )

    @patch("builtins.input", side_effect=["n", "y"])
    @patch.object(stacked, "create_pr")
    def test_declined_parent_is_not_a_descendant_base(self, create, _input):
        successful, count = stacked.create_missing_prs(
            {"parent", "child"},
            self.bookmarks,
            self.commits,
            self.reverse,
            self.parents,
            set(),
            "main",
            False,
        )
        self.assertEqual(successful, {"child"})
        self.assertEqual(count, 1)
        create.assert_called_once_with(
            "child", "main", "Child title", "Child body", False
        )

    @patch("builtins.input", side_effect=["d", "y"])
    @patch.object(
        stacked,
        "create_pr",
        side_effect=[RuntimeError("creation failed"), None],
    )
    def test_failed_creation_continues_and_does_not_become_base(self, create, _input):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            successful, count = stacked.create_missing_prs(
                {"parent", "child"},
                self.bookmarks,
                self.commits,
                self.reverse,
                self.parents,
                set(),
                "main",
                False,
            )
        self.assertEqual(successful, {"child"})
        self.assertEqual(count, 1)
        self.assertEqual(
            create.call_args_list,
            [
                call("parent", "main", "Parent title", "Parent body", True),
                call("child", "main", "Child title", "Child body", False),
            ],
        )
        self.assertIn("creation failed", stderr.getvalue())
        self.assertIn("Error creating PR for 'parent'", stderr.getvalue())

    @patch("builtins.input", side_effect=["yes", "DRAFT"])
    @patch.object(stacked, "create_pr")
    def test_dry_run_simulates_bases_without_mutating(self, create, _input):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            successful, count = stacked.create_missing_prs(
                {"parent", "child"},
                self.bookmarks,
                self.commits,
                self.reverse,
                self.parents,
                set(),
                "main",
                True,
            )
        self.assertEqual(successful, {"parent", "child"})
        self.assertEqual(count, 2)
        create.assert_not_called()
        self.assertIn("Would create PR: parent → main", output.getvalue())
        self.assertIn("Would create draft PR: child → parent", output.getvalue())

    @patch("builtins.input", side_effect=EOFError)
    @patch.object(stacked, "create_pr")
    def test_eof_stops_all_remaining_prompts(self, create, user_input):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            successful, count = stacked.create_missing_prs(
                {"parent", "child"},
                self.bookmarks,
                self.commits,
                self.reverse,
                self.parents,
                set(),
                "main",
                False,
            )
        self.assertEqual((successful, count), (set(), 0))
        self.assertEqual(user_input.call_count, 1)
        create.assert_not_called()
        self.assertIn("skipping further PR prompts (1 remaining)", output.getvalue())

    @patch("builtins.input")
    def test_blank_title_is_warned_and_not_prompted(self, user_input):
        bms = bookmarks(blank=("c1", "\nBody"))
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = stacked.create_missing_prs(
                {"blank"},
                bms,
                {"blank": "c1"},
                {"c1": ["blank"]},
                {"c1": []},
                set(),
                "main",
                False,
            )
        self.assertEqual(result, (set(), 0))
        user_input.assert_not_called()
        self.assertIn("blank title", stderr.getvalue())

    @patch.object(stacked, "run_command")
    def test_regular_create_command_omits_draft_and_is_noninteractive(self, run):
        stacked.create_pr("branch", "base", "Title", "Body\ntext", False)
        run.assert_called_once_with(
            [
                "gh",
                "pr",
                "create",
                "--head",
                "branch",
                "--base",
                "base",
                "--title",
                "Title",
                "--body",
                "Body\ntext",
            ]
        )

    @patch.object(stacked, "run_command")
    def test_draft_create_command_includes_draft_and_is_noninteractive(self, run):
        stacked.create_pr("branch", "base", "Title", "Body\ntext", True)
        run.assert_called_once_with(
            [
                "gh",
                "pr",
                "create",
                "--draft",
                "--head",
                "branch",
                "--base",
                "base",
                "--title",
                "Title",
                "--body",
                "Body\ntext",
            ]
        )


class WorkflowTests(unittest.TestCase):
    @staticmethod
    def command_fixture(
        prs,
        branches=("main", "parent", "child"),
        bookmark_output=None,
        log_output=None,
    ):
        calls = []

        if bookmark_output is None:
            bookmark_output = (
                'main\tc0\t"Main"\n'
                'parent\tc1\t"Parent title\\n\\nParent body\\n"\n'
                'child\tc2\t"Child title\\n"\n'
            )
        if log_output is None:
            log_output = "c2\tc1\nc1\tc0\nc0\t\n"

        def run(cmd):
            calls.append(cmd)
            if cmd in (["jj", "--version"], ["gh", "--version"]):
                return "version\n"
            if cmd[:3] == ["jj", "bookmark", "list"]:
                return bookmark_output
            if cmd[:2] == ["jj", "log"]:
                return log_output
            if cmd[:3] == ["gh", "api", "--paginate"]:
                return "\n".join(branches) + "\n"
            if cmd[:3] == ["gh", "pr", "list"]:
                return stacked.json.dumps(prs)
            if cmd[:3] == ["gh", "repo", "view"]:
                return '{"defaultBranchRef":{"name":"main"}}'
            if cmd[:3] in (["gh", "pr", "create"], ["gh", "pr", "edit"]):
                return ""
            raise AssertionError(f"Unexpected command: {cmd}")

        return calls, run

    @patch("builtins.input", return_value="y")
    def test_y_creates_regular_pr_when_no_open_prs_exist(self, _input):
        calls, run = self.command_fixture([], branches=("main", "parent"))
        output = io.StringIO()
        with patch.object(stacked, "run_command", side_effect=run):
            with contextlib.redirect_stdout(output):
                stacked.main(["--verbose"])
        creates = [cmd for cmd in calls if cmd[:3] == ["gh", "pr", "create"]]
        self.assertEqual(len(creates), 1)
        self.assertNotIn("--draft", creates[0])
        self.assertEqual(
            creates[0][3:],
            [
                "--head",
                "parent",
                "--base",
                "main",
                "--title",
                "Parent title",
                "--body",
                "Parent body",
            ],
        )
        self.assertIn("1 PR creation candidate(s)", output.getvalue())
        self.assertIn("Creating PR: parent → main", output.getvalue())
        self.assertIn("Done. Created 1 PR(s); updated 0 PR(s).", output.getvalue())

    @patch("builtins.input", return_value="draft")
    def test_parent_draft_is_created_before_existing_child_is_retargeted(self, _input):
        prs = [
            {
                "headRefName": "child",
                "baseRefName": "main",
                "number": 7,
                "state": "OPEN",
                "isDraft": False,
            }
        ]
        calls, run = self.command_fixture(prs)
        with patch.object(stacked, "run_command", side_effect=run):
            stacked.main([])
        create_index = next(
            i for i, cmd in enumerate(calls) if cmd[:3] == ["gh", "pr", "create"]
        )
        edit_index = next(
            i for i, cmd in enumerate(calls) if cmd[:3] == ["gh", "pr", "edit"]
        )
        self.assertLess(create_index, edit_index)
        self.assertIn("--draft", calls[create_index])
        self.assertEqual(
            calls[edit_index], ["gh", "pr", "edit", "7", "--base", "parent"]
        )

    @patch("builtins.input", return_value="y")
    def test_full_dry_run_invokes_no_create_or_edit_commands(self, _input):
        prs = [
            {
                "headRefName": "child",
                "baseRefName": "main",
                "number": 7,
                "state": "OPEN",
                "isDraft": False,
            }
        ]
        calls, run = self.command_fixture(prs)
        output = io.StringIO()
        with patch.object(stacked, "run_command", side_effect=run):
            with contextlib.redirect_stdout(output):
                stacked.main(["--dry-run"])
        self.assertFalse(any(cmd[:3] == ["gh", "pr", "create"] for cmd in calls))
        self.assertFalse(any(cmd[:3] == ["gh", "pr", "edit"] for cmd in calls))
        self.assertIn("1 PR(s) would be created", output.getvalue())
        self.assertIn("1 PR(s) would be updated", output.getvalue())

    @patch("builtins.input")
    def test_behind_bookmark_is_not_prompted_for_pr_creation(self, user_input):
        calls, run = self.command_fixture(
            [],
            branches=("main", "old"),
            bookmark_output='old\tc0\t"Old title"\nmain\tc1\t"Main"\n',
            log_output="c1\tc0\nc0\t\n",
        )
        output = io.StringIO()
        with patch.object(stacked, "run_command", side_effect=run):
            with contextlib.redirect_stdout(output):
                stacked.main(["--verbose", "--dry-run"])

        user_input.assert_not_called()
        self.assertFalse(any(cmd[:3] == ["gh", "pr", "create"] for cmd in calls))
        self.assertIn("Ignoring 1 bookmark(s) behind default branch", output.getvalue())
        self.assertIn("0 PR creation candidate(s)", output.getvalue())

    @patch("builtins.input")
    def test_behind_open_pr_is_untouched_and_not_used_as_base(self, user_input):
        prs = [
            {
                "headRefName": "old",
                "baseRefName": "main",
                "number": 1,
                "state": "OPEN",
                "isDraft": False,
            },
            {
                "headRefName": "child",
                "baseRefName": "old",
                "number": 2,
                "state": "OPEN",
                "isDraft": False,
            },
        ]
        calls, run = self.command_fixture(
            prs,
            branches=("main", "old", "child"),
            bookmark_output=(
                'old\tc0\t"Old"\n'
                'main\tc1\t"Main"\n'
                'child\tc2\t"Child"\n'
            ),
            log_output="c2\tc1\nc1\tc0\nc0\t\n",
        )
        with patch.object(stacked, "run_command", side_effect=run):
            stacked.main([])

        user_input.assert_not_called()
        edits = [cmd for cmd in calls if cmd[:3] == ["gh", "pr", "edit"]]
        self.assertEqual(edits, [["gh", "pr", "edit", "2", "--base", "main"]])

    @patch("builtins.input", return_value="y")
    def test_missing_local_default_disables_filtering(self, user_input):
        calls, run = self.command_fixture(
            [],
            branches=("main", "old"),
            bookmark_output='old\tc0\t"Old title"\n',
            log_output="c0\t\n",
        )
        output = io.StringIO()
        with patch.object(stacked, "run_command", side_effect=run):
            with contextlib.redirect_stdout(output):
                stacked.main(["--verbose", "--dry-run"])

        user_input.assert_called_once_with("Create PR? [y/d/n] ")
        self.assertFalse(any(cmd[:3] == ["gh", "pr", "create"] for cmd in calls))
        self.assertIn("Ignoring 0 bookmark(s) behind default branch", output.getvalue())
        self.assertIn("Would create PR: old → main", output.getvalue())


if __name__ == "__main__":
    unittest.main()
