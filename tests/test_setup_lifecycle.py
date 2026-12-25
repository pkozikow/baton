import json
from pathlib import Path
import sys
import unittest

import test_project_abandon_follow_up as follow_up
import test_project_manager as fixtures
import test_project_stacks as stacks


class SetupLifecycleTest(unittest.TestCase):
    setUp = fixtures.ProjectManagerTest.setUp
    run_command = fixtures.ProjectManagerTest.run_command
    git = fixtures.ProjectManagerTest.git
    cli = fixtures.ProjectManagerTest.cli
    make_repo = fixtures.ProjectManagerTest.make_repo
    checkout = fixtures.ProjectManagerTest.checkout
    create = fixtures.ProjectManagerTest.create
    coordinator = fixtures.ProjectManagerTest.coordinator
    manager_dir = fixtures.ProjectManagerTest.manager_dir
    git_failure = follow_up.AbandonFollowUpTest.git_failure
    commit_file = stacks.ProjectStacksTest.commit_file

    def trusted_repo(self, name: str, checks: str = "") -> Path:
        repo = self.make_repo(name)
        (repo / "baton.toml").write_text('[worktree]\nsetup = "./prepare"\n')
        script = repo / "prepare"
        script.write_text(f'''#!{sys.executable}
import os
{checks}
with open({str(self.root / "setup-calls")!r}, "a") as log:
    print(os.environ["BATON_REPO_ID"], os.environ["BATON_BRANCH"], file=log)
''')
        script.chmod(0o755)
        self.git(repo, "add", "baton.toml", "prepare")
        self.git(repo, "commit", "-m", "Declare setup")
        self.git(repo, "push")
        self.cli("setup", "trust", str(repo))
        return repo

    def calls(self) -> list[str]:
        log = self.root / "setup-calls"
        return log.read_text().splitlines() if log.exists() else []

    def test_create_recovers_before_activation_and_follow_up_runs_in_its_checkout(self) -> None:
        self.trusted_repo("alpha")
        failure = self.git_failure("'commit' in args and 'project.json' in args")
        create = ("create", "example", "--selector", "p3", "--repos", "alpha")
        failed = self.cli(*create, ok=False)
        self.assertIn("injected Git failure", failed.stderr)
        self.assertTrue(self.checkout("alpha").is_dir())
        self.assertEqual(self.calls(), [])

        failure.unlink()
        self.cli(*create)
        self.cli(*create, ok=False)
        self.assertEqual(self.calls(), ["alpha baton/example"])
        predecessor = json.loads(fixtures.state_file(self.projects).read_text())["uuid"]
        self.cli("cleanup", "p3")
        self.cli("create", "follow-up", "--from", predecessor, "--selector", "p3")
        self.assertEqual(self.calls(), ["alpha baton/example", "alpha baton/example-followup"])

    def test_add_recovers_only_the_pending_repositories_in_order(self) -> None:
        self.trusted_repo("alpha")
        beta = self.trusted_repo("beta")
        self.trusted_repo("gamma")
        self.create("alpha")
        failure = self.git_failure("'commit' in args and 'project.json' in args")
        add = ("add", str(beta), "gamma", "--selector", "p3")
        failed = self.cli(*add, ok=False)
        self.assertIn("injected Git failure", failed.stderr)
        self.assertTrue(self.checkout("beta").is_dir())
        self.assertTrue(self.checkout("gamma").is_dir())
        self.assertEqual(self.calls(), ["alpha baton/example"])

        failure.unlink()
        self.cli(*add)
        self.cli(*add, ok=False)
        self.assertEqual(self.calls(), ["alpha baton/example", "beta baton/example", "gamma baton/example"])

    def test_native_child_recovers_and_runs_outside_repository_and_stack_locks(self) -> None:
        source = self.trusted_repo("alpha", '''
if os.environ["BATON_BRANCH"] == "baton/example--child":
    import fcntl
    import json
    from pathlib import Path
    import subprocess

    for path in json.loads(os.environ["TEST_RELEASED_LOCKS"]):
        with open(path, "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with open(os.environ["TEST_SLOT_LOCK"], "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise AssertionError("Setup released the slot lock")

    state = json.loads(Path(os.environ["TEST_PROJECT_RECORD"]).read_text())
    assert state["state"] == "active" and "pending_member" not in state
    manifest = json.loads(subprocess.check_output(
        ["git", "show", "HEAD:project.json"], cwd=os.environ["TEST_COORDINATOR"]
    ))
    assert manifest["repos"][0]["members"][0]["branch"] == os.environ["BATON_BRANCH"]
''')
        self.create("alpha")
        self.cli("branch", "init", "alpha", "root", "--selector", "p3")
        self.commit_file(self.checkout("alpha", "example--root"), "root.txt", "Native parent work\n")
        registry = self.manager_dir()
        repo_lock, = (registry / "locks").glob("repo-*.lock")
        self.env.update(
            TEST_RELEASED_LOCKS=json.dumps([str(p) for p in (
                registry / "lock", repo_lock, source / ".git" / "gh-stack-operation.lock",
            )]),
            TEST_SLOT_LOCK=str(registry / "locks" / "p3.lock"),
            TEST_PROJECT_RECORD=str(fixtures.state_file(self.projects)),
            TEST_COORDINATOR=str(self.coordinator()),
        )
        failure = self.git_failure("'commit' in args and 'project.json' in args")
        add = ("branch", "add", "alpha", "child", "--after", "root", "--selector", "p3")
        failed = self.cli(*add, ok=False)
        self.assertIn("injected Git failure", failed.stderr)
        self.assertTrue(self.checkout("alpha", "example--child").is_dir())
        self.assertEqual(self.calls(), ["alpha baton/example"])

        failure.unlink()
        self.cli(*add)
        self.cli(*add, ok=False)
        self.assertEqual(self.calls(), ["alpha baton/example", "alpha baton/example--child"])

    def test_registration_and_other_manifest_updates_do_not_trigger_setup(self) -> None:
        source = self.trusted_repo("alpha")
        self.create("alpha")
        self.cli("branch", "init", "alpha", "root", "--selector", "p3")
        self.git(source, "branch", "baton/example--existing", "main")
        self.cli("branch", "register", "alpha", "existing", "--selector", "p3")
        self.assertTrue(self.checkout("alpha", "example--existing").is_dir())
        self.cli("blackboard", "init", "--selector", "p3")
        self.cli("status", "--selector", "p3", "--json")
        self.assertEqual(self.calls(), ["alpha baton/example"])
