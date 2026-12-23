from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from baton import worktree_setup
from baton.errors import ProjectError

import test_project_manager as fixtures


class WorktreeSetupTest(unittest.TestCase):
    setUp = fixtures.ProjectManagerTest.setUp
    run_command = fixtures.ProjectManagerTest.run_command
    git = fixtures.ProjectManagerTest.git
    cli = fixtures.ProjectManagerTest.cli
    make_repo = fixtures.ProjectManagerTest.make_repo
    checkout = fixtures.ProjectManagerTest.checkout
    create = fixtures.ProjectManagerTest.create

    def configured_repo(self, name: str = "alpha") -> Path:
        root = self.make_repo(name)
        (root / "baton.toml").write_text('[worktree]\nsetup = "./prepare"\nverify = "./check"\n')
        self.env["TEST_LOG"] = str(self.root / "calls")
        for script in ("prepare", "check"):
            file = root / script
            file.write_text(f"""#!/bin/sh
set -eu
echo "{script} $BATON_REPO_ID $BATON_BRANCH" >> "$TEST_LOG"
test "$BATON_WORKTREE" = "$(pwd -P)"
test "$BATON_PROJECT_UUID" != ""
test "$BATON_SLOT" = p3
test -z "${{CODEX_THREAD_ID:-}}"
""")
            file.chmod(0o755)
        self.git(root, "add", ".")
        self.git(root, "commit", "-m", "Declare setup scripts")
        self.git(root, "push")
        return root

    def calls(self) -> list[str]:
        log = self.root / "calls"
        return log.read_text().splitlines() if log.exists() else []

    def test_automatic_setup_requires_explicit_trust(self) -> None:
        root = self.configured_repo()
        self.create("alpha")
        self.assertEqual(self.calls(), [])
        self.cli("setup", "run", "alpha", "--selector", "p3", ok=False)
        self.assertEqual(self.calls(), [])
        self.cli("setup", "trust", str(root))
        self.assertEqual(self.calls(), [])
        self.cli("setup", "run", "alpha", cwd=self.checkout("alpha"))
        branch = self.git(self.checkout("alpha"), "branch", "--show-current")
        self.assertEqual(self.calls(), [f"prepare alpha {branch}", f"check alpha {branch}"])
        self.cli("setup", "verify", "alpha", "--selector", "example")
        self.assertEqual(self.calls()[-1], f"check alpha {branch}")
        self.assertEqual(len(self.calls()), 3)
        self.cli("setup", "revoke", str(root))
        self.cli("setup", "verify", "alpha", "--selector", "p3", ok=False)
        self.assertEqual(len(self.calls()), 3)

    def test_create_add_and_independent_member_only_run_for_new_worktrees(self) -> None:
        for name in ("alpha", "beta"):
            self.cli("setup", "trust", str(self.configured_repo(name)))
        self.env["CODEX_THREAD_ID"] = "private"
        self.create("alpha")
        self.cli("add", "beta", "--selector", "p3")
        self.cli("branch", "add", "alpha", "second", "--selector", "p3")
        self.cli("status", "--selector", "p3", "--json")
        self.assertEqual([line.split()[:2] for line in self.calls()],
                         [[step, repo] for repo in ("alpha", "beta", "alpha") for step in ("prepare", "check")])
        self.assertTrue(self.calls()[-1].endswith("--second"))
        self.cli("setup", "run", "alpha", "--selector", "p3", "--member", "second")
        self.assertEqual(self.calls()[-2:], self.calls()[-4:-2])

    def test_failed_setup_preserves_active_project_and_can_retry(self) -> None:
        alpha = self.configured_repo()
        script = alpha / "prepare"
        script.write_text(script.read_text() + 'test ! -f "$TEST_LOG.fail" || exit 42\n')
        self.git(alpha, "commit", "-am", "Fail when requested")
        self.git(alpha, "push")
        for root in (alpha, self.configured_repo("beta")):
            self.cli("setup", "trust", str(root))
        flag = self.root / "calls.fail"
        flag.touch()
        failed = self.cli("create", "example", "--repos", "alpha", "beta", cwd=self.slots / "p3", ok=False)
        self.assertIn("baton setup run alpha", failed.stderr)
        self.assertIn("42", failed.stderr)
        self.assertEqual([line.split()[:2] for line in self.calls()],
                         [["prepare", "alpha"], ["prepare", "beta"], ["check", "beta"]])
        self.assertEqual(fixtures.read_state(self.projects)["projects"]["p3"]["state"], "active")
        before = fixtures.state_file(self.projects).read_bytes()
        flag.unlink()
        self.cli("setup", "run", "alpha", "--selector", "p3")
        self.assertEqual(self.calls()[-1].split()[:2], ["check", "alpha"])
        self.assertEqual(fixtures.state_file(self.projects).read_bytes(), before)

    def test_unsafe_files_do_not_get_approval(self) -> None:
        root = self.configured_repo()
        config = root / "baton.toml"
        bad = root / "link"
        bad.symlink_to("prepare")
        for path in ("../prepare", ".git/config", "/bin/sh", "./link", "prepare && exit 1"):
            with self.subTest(path=path):
                config.write_text(f'[worktree]\nsetup = "{path}"\n')
                error = self.cli("setup", "trust", str(root), ok=False)
                self.assertNotIn("Traceback", error.stderr)
        config.unlink()
        config.symlink_to("prepare")
        self.cli("setup", "trust", str(root), ok=False)
        self.assertFalse(self.calls())

    def test_only_matching_checkout_and_approved_contents_run(self) -> None:
        root = self.configured_repo()
        clone = self.root / "other" / "alpha"
        self.git(self.root, "clone", str(root), str(clone))
        self.cli("setup", "trust", str(clone))
        self.create("alpha")
        self.assertFalse(self.calls())
        self.cli("setup", "trust", str(root))
        checkout = self.checkout("alpha")
        self.cli("config", "set", "--repo-alias", "api=alpha")
        for name in ("baton.toml", "prepare", "check"):
            path = checkout / name
            original = path.read_bytes()
            path.write_bytes(original + b"\n")
            failed = self.cli("setup", "run", "api", cwd=checkout, ok=False)
            self.assertIn("setup changed", failed.stderr)
            path.write_bytes(original)
        self.git(checkout, "switch", "-c", "unregistered")
        self.assertIn("Unexpected branch", self.cli("setup", "run", "api", "--selector", "p3", ok=False).stderr)
        self.git(checkout, "switch", "-")
        self.assertFalse(self.calls())
        (checkout / "baton.toml").write_text('[worktree]\nsetup = "prepare"\n')
        self.cli("setup", "trust", ".", cwd=checkout)
        self.cli("setup", "run", "api", cwd=checkout)
        self.assertIn("No verify", self.cli("setup", "verify", "api", cwd=checkout, ok=False).stderr)
        self.assertEqual(len(self.calls()), 1)

    def test_stale_auto_approval_and_changes_between_steps(self) -> None:
        root = self.configured_repo()
        self.cli("setup", "trust", str(root))
        script = root / "prepare"
        script.write_text(script.read_text() + 'echo changed >> check\n')
        self.git(root, "commit", "-am", "Update setup")
        self.git(root, "push")
        failed = self.cli("create", "example", "--repos", "alpha", cwd=self.slots / "p3", ok=False)
        self.assertIn("setup changed", failed.stderr)
        self.assertFalse(self.calls())
        self.cli("setup", "trust", str(root))
        failed = self.cli("setup", "run", "alpha", "--selector", "p3", ok=False)
        self.assertIn("setup changed", failed.stderr)
        self.assertEqual(len(self.calls()), 1)

    def test_private_approval_and_revocation_without_declaration(self) -> None:
        root = self.configured_repo()
        self.create("alpha")
        self.cli("setup", "trust", str(root))
        directory = fixtures.registry_directory(self.projects / ".git") / "setup-trust"
        record, = directory.glob("*.json")
        self.assertEqual(directory.stat().st_mode & 0o077, 0)
        self.assertEqual(record.stat().st_mode & 0o077, 0)
        record.chmod(0o644)
        self.cli("setup", "run", "alpha", "--selector", "p3", ok=False)
        record.chmod(0o600)
        record.write_text("bad json")
        self.cli("setup", "run", "alpha", "--selector", "p3", ok=False)
        (root / "baton.toml").unlink()
        self.cli("setup", "revoke", str(root))
        self.assertFalse(record.exists())
        self.assertFalse(self.calls())

    def test_launch_uses_checked_bytes_and_kills_group_on_timeout(self) -> None:
        root = self.configured_repo()
        recipe = worktree_setup._recipe(root)
        (root / "prepare").write_text("#!/bin/sh\nexit 12\n")
        script, approved = recipe.scripts["setup"]
        env = dict(self.env, BATON_WORKTREE=str(root), BATON_PROJECT_UUID="test", BATON_REPO_ID="alpha",
                   BATON_SLOT="p3", BATON_BRANCH="example")
        worktree_setup._launch(script, approved, root, env, self.root)
        self.assertEqual(self.calls(), ["prepare alpha example"])
        waiting = b'#!/bin/sh\n(sleep 1; echo leak >> "$TEST_LOG") &\necho started >> "$TEST_LOG"\nwait\n'
        with patch.object(worktree_setup, "STEP_TIMEOUT", 0.4), self.assertRaisesRegex(ProjectError, "timed out"):
            worktree_setup._launch(script, waiting, root, env, self.root)
        time.sleep(1)
        self.assertEqual(self.calls(), ["prepare alpha example", "started"])

    def test_interrupt_leaves_registration_intact_and_other_slots_available(self) -> None:
        root = self.configured_repo()
        self.make_repo("beta")
        fixtures.ProjectManagerTest.ensure_slot(self, "p4")
        script = root / "prepare"
        script.write_text(script.read_text() + "sleep 60\n")
        self.git(root, "commit", "-am", "Block setup")
        self.git(root, "push")
        self.cli("setup", "trust", str(root))
        log = self.root / "calls"
        log.touch()
        with subprocess.Popen(["bash", str(fixtures.SCRIPT), "create", "example", "-r", "alpha"],
                              cwd=self.slots / "p3", env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as process:
            try:
                fixtures.ProjectManagerTest.wait_for(self, log, "prepare alpha")
                subprocess.run(["bash", str(fixtures.SCRIPT), "create", "other", "-r", "beta"],
                               cwd=self.slots / "p4", env=self.env, timeout=25, check=True, capture_output=True)
            finally:
                process.terminate()
                _, errors = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 143, errors)
            self.assertIn("baton setup run alpha --canonical", errors)
        self.assertEqual(len(self.calls()), 1)
        for slot in ("p3", "p4"):
            self.cli("status", "--selector", slot, "--json")

    def test_replacing_clone_at_same_path_drops_trust(self) -> None:
        root = self.configured_repo()
        self.cli("setup", "trust", str(root))
        root.rename(self.root / "old")
        self.git(self.root, "clone", str(self.root / "alpha.git"), str(root))
        marker = root / ".git" / worktree_setup.CLONE_ID
        marker.write_text('"' + "a" * 64 + '"')
        marker.chmod(0o600)
        self.create("alpha")
        self.assertFalse(self.calls())
        self.cli("setup", "trust", str(root))
        self.cli("setup", "run", "alpha", "--selector", "p3")
        self.assertEqual(len(self.calls()), 2)

    def test_revoke_works_even_if_an_unrelated_project_is_broken(self) -> None:
        root = self.configured_repo()
        self.cli("setup", "trust", str(root))
        registry = fixtures.registry_directory(self.projects / ".git")
        (registry / "v2" / "projects" / "p4.json").write_text("{")
        self.cli("setup", "revoke", str(root))
        self.assertEqual(list((registry / "setup-trust").glob("*.json")), [])

    def test_alias_precedence_and_canonical_retry(self) -> None:
        roots = [self.configured_repo(repo) for repo in ("alpha", "beta")]
        self.create("alpha", "beta")
        for root in roots:
            self.cli("setup", "trust", str(root))
        self.cli("config", "set", "--repo-alias", "alpha=beta")
        self.cli("setup", "run", "alpha", "--selector", "p3")
        self.assertEqual(self.calls()[0].split()[1], "beta")
        self.cli("setup", "run", "alpha", "--canonical", "--selector", "p3")
        self.assertEqual(self.calls()[-1].split()[1], "alpha")

    def test_git_overrides_are_not_inherited_by_scripts(self) -> None:
        self.configured_repo()
        self.create("alpha")
        checkout = self.checkout("alpha")
        prepare = checkout / "prepare"
        prepare.write_text(prepare.read_text() + 'test -z "${GIT_INDEX_FILE:-}"\n')
        self.cli("setup", "trust", str(checkout))
        self.env["GIT_INDEX_FILE"] = str(self.root / "external-index")
        self.cli("setup", "run", "alpha", "--selector", "p3")
        self.assertEqual(len(self.calls()), 2)

    def test_copied_checkout_cannot_impersonate_registered_worktree(self) -> None:
        root = self.configured_repo()
        self.create("alpha")
        self.cli("setup", "trust", str(root))
        checkout = self.checkout("alpha")
        moved = self.root / "moved"
        self.git(root, "worktree", "move", str(checkout), str(moved))
        shutil.copytree(moved, checkout)
        failed = self.cli("setup", "run", "alpha", "--selector", "p3", ok=False)
        self.assertIn("inventory", failed.stderr)
        self.assertFalse(self.calls())

    def test_refuse_staging_under_shared_registry(self) -> None:
        root = self.configured_repo()
        self.create("alpha")
        self.cli("setup", "trust", str(root))
        registry = fixtures.registry_directory(self.projects / ".git")
        registry.chmod(0o777)
        failed = self.cli("setup", "run", "alpha", "--selector", "p3", ok=False)
        self.assertIn("ancestor", failed.stderr)
        self.assertFalse(self.calls())

    def test_concurrent_first_approvals_share_a_complete_clone_id(self) -> None:
        with ThreadPoolExecutor(max_workers=4) as pool:
            identities = set(pool.map(worktree_setup._clone_id, [self.root] * 8))
        self.assertEqual(identities, {worktree_setup._clone_id(self.root)})

    def test_trust_refuses_a_copy_of_a_linked_worktree(self) -> None:
        root = self.configured_repo()
        self.create("alpha")
        copied = self.root / "copied"
        shutil.copytree(self.checkout("alpha"), copied)
        self.cli("setup", "trust", str(copied), ok=False)
        self.cli("setup", "trust", str(root))
        self.cli("setup", "revoke", str(copied), ok=False)
        self.cli("setup", "run", "alpha", "--selector", "p3")
        self.assertEqual(len(self.calls()), 2)

    def test_worktree_pointer_must_match_its_registered_metadata(self) -> None:
        root = self.configured_repo()
        self.create("alpha")
        self.cli("setup", "trust", str(root))
        checkout = self.checkout("alpha")
        other = self.root / "other"
        self.git(root, "worktree", "add", "--force", str(other), self.git(checkout, "branch", "--show-current"))
        shutil.copyfile(other / ".git", checkout / ".git")
        self.cli("setup", "run", "alpha", "--selector", "p3", ok=False)
        self.assertFalse(self.calls())

    def test_failed_trust_leaves_unapproved_creation_alone(self) -> None:
        root = self.configured_repo()
        registry = fixtures.registry_directory(self.projects / ".git")
        registry.chmod(0o775)
        self.cli("setup", "trust", str(root), ok=False)
        self.assertFalse((registry / "setup-trust").exists())
        self.create("alpha")
        self.assertFalse(self.calls())

    @unittest.skipUnless(sys.platform == "darwin", "macOS ACLs")
    def test_acl_can_grant_other_users_write_access_despite_private_modes(self) -> None:
        root = self.configured_repo()
        registry = fixtures.registry_directory(self.projects / ".git")
        registry.chmod(0o700)
        self.run_command(["/bin/chmod", "+a", "everyone allow delete_child", str(registry)], self.root)
        self.cli("setup", "trust", str(root), ok=False)
        self.assertFalse((registry / "setup-trust").exists())

    def test_missing_record_skips_even_when_existing_store_is_unsafe(self) -> None:
        self.configured_repo()
        directory = fixtures.registry_directory(self.projects / ".git") / "setup-trust"
        directory.mkdir(mode=0o700)
        directory.parent.chmod(0o775)
        self.create("alpha")
        self.assertFalse(self.calls())

    def test_other_worktree_names_need_not_match_locale(self) -> None:
        root = self.configured_repo()
        self.git(root, "worktree", "add", "--detach", str(self.root / "é"))
        self.env.update(LC_ALL="C", PYTHONCOERCECLOCALE="0")
        self.run_command([sys.executable, "-X", "utf8=0", "-c", "from baton.cli import main; raise SystemExit(main())",
                          "setup", "trust", str(root)],
                         fixtures.SCRIPT.parent.parent)

    def test_interrupt_during_validation_reports_retry(self) -> None:
        root = self.configured_repo()
        program = """
import os, signal, sys
from baton import worktree_setup
class Manager:
    @property
    def state_dir(self):
        os.kill(os.getpid(), signal.SIGTERM)
entry = dict(path=sys.argv[1], common_dir=sys.argv[1], id="alpha")
worktree_setup.after_creation(Manager(), dict(uuid="project"), [entry])
"""
        result = self.run_command([sys.executable, "-c", program, str(root)], fixtures.SCRIPT.parent.parent, ok=False)
        self.assertEqual(result.returncode, 143, result.stderr)
        self.assertIn("baton setup run alpha --canonical", result.stderr)
