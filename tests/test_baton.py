import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from baton.configuration import config_path, effective_paths, read_config, save_config
from baton.gitutil import write_json


class BatonConfigurationTest(unittest.TestCase):
    def test_defaults_and_saved_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            environment = {"HOME": str(home)}
            canonical = home / ".config/baton/config.json"
            self.assertEqual(config_path(environment), canonical)
            paths = effective_paths({}, environment)
            for key, directory in (("projects_repo", "baton-projects"),
                                   ("slots_root", "baton-wt"), ("worktrees_root", "baton-worktrees")):
                self.assertEqual(paths[key], home / "dev" / directory)
            saved = {"paths": {"slots_root": str(home / "custom-slots")}, "repo_aliases": {"alias": "real"}}
            with patch.dict(os.environ, environment, clear=True):
                save_config(saved)
                self.assertEqual(read_config(), saved)
                self.assertEqual(effective_paths(read_config())["slots_root"], home / "custom-slots")
            self.assertEqual(json.loads(canonical.read_text()), saved)
            custom = home / "custom-config.json"
            self.assertEqual(config_path(environment | {"BATON_CONFIG_FILE": str(custom)}), custom)

    def test_baton_environment_overrides_saved_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            variables = {"projects_repo": "BATON_REPO", "slots_root": "BATON_SLOTS_ROOT",
                         "worktrees_root": "BATON_WORKTREES_ROOT", "repos_root": "BATON_REPOS_ROOT",
                         "artifacts_root": "BATON_ARTIFACTS_ROOT"}
            saved = {key: str(root / "saved" / key) for key in variables}
            overrides = {name: str(root / "overrides" / key) for key, name in variables.items()}
            environment = {"HOME": str(root), **overrides}
            self.assertEqual(effective_paths({"paths": saved}, environment),
                             {key: root / "overrides" / key for key in variables})
            self.assertEqual(effective_paths({"paths": saved}, {"HOME": str(root)}),
                             {key: Path(value) for key, value in saved.items()})

    def test_runtime_uses_only_the_standard_library(self) -> None:
        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
        self.assertEqual(project["dependencies"], [], "Keep build and test tools out of runtime dependencies")
        allowed = sys.stdlib_module_names | {"baton", "blackboard"}
        for path in [root / "blackboard.py", *(root / "baton").rglob("*.py")]:
            for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                    modules = [node.module]
                else:
                    continue
                for module in modules:
                    if module.partition(".")[0] not in allowed:
                        self.fail(f"{path.relative_to(root)}:{node.lineno}: replace {module} "
                                  "with a standard library import")

    def test_console_entrypoints_and_source_command(self) -> None:
        root = Path(__file__).resolve().parents[1]
        package = tomllib.loads((root / "pyproject.toml").read_text())["project"]
        self.assertEqual(package["name"], "baton")
        self.assertEqual(package["scripts"], {"baton": "baton.cli:main", "baton-retro-cron": "baton.retro_cron:main"})
        result = subprocess.run([str(root / "bin/baton"), "--help"], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: baton", result.stdout)

    def test_source_command_ignores_cwd_and_pythonpath_shadowing(self) -> None:
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            poison = Path(temporary)
            (poison / "argparse.py").write_text("raise RuntimeError('shadowed stdlib argparse')\n")
            env = dict(os.environ, PYTHONPATH=str(poison))
            result = subprocess.run([str(root / "bin/baton"), "--help"], cwd=poison, env=env,
                                    text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: baton", result.stdout)

    def test_write_json_is_private_and_ignores_predictable_temp_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "record.json"
            decoy = root / "decoy.txt"
            decoy.write_text("untouched")
            # A pre-existing symlink at the old predictable PID-based temp path must never be followed.
            (root / f".{target.name}.{os.getpid()}.tmp").symlink_to(decoy)
            write_json(target, {"ok": True})
            self.assertEqual(json.loads(target.read_text()), {"ok": True})
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(decoy.read_text(), "untouched")
