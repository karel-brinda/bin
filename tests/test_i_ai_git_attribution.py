#!/usr/bin/env python3
"""Tests for i.ai_git_attribution (runs against a temporary HOME)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "i.ai_git_attribution")

try:
    import tomllib
except ImportError:
    tomllib = None


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class AttributionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = os.path.join(self.tmp, "home")
        os.mkdir(self.home)
        self.claude = os.path.join(self.home, ".claude", "settings.json")
        self.codex = os.path.join(self.home, ".codex", "config.toml")
        self.gemini = os.path.join(self.home, ".gemini", ".env")
        self.ag_dir = os.path.join(self.home, ".gemini", "config")
        self.ag_hooks = os.path.join(self.ag_dir, "hooks.json")
        self.ag_script = os.path.join(self.ag_dir, "hooks", "ai_git_attribution.py")

    def run_script(self, *args):
        env = dict(os.environ, HOME=self.home, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.Popen([sys.executable, SCRIPT] + list(args), env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = p.communicate()
        return p.returncode, out.decode("utf-8"), err.decode("utf-8")

    def run_hook(self, payload, extra_env=None):
        env = dict(os.environ, HOME=self.home, PYTHONDONTWRITEBYTECODE="1")
        if extra_env:
            env.update(extra_env)
        p = subprocess.Popen([sys.executable, self.ag_script], cwd=self.ag_dir, env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = p.communicate(json.dumps(payload).encode("utf-8"))
        self.assertEqual(p.returncode, 0, err.decode("utf-8"))
        return json.loads(out.decode("utf-8"))

    def test_fresh_install_and_idempotence(self):
        code, out, err = self.run_script()
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("updated:"), 5)

        claude_cfg = json.loads(read(self.claude))
        self.assertEqual(claude_cfg["env"]["GIT_AUTHOR_EMAIL"], "karel.brinda+claude@gmail.com")
        self.assertEqual(claude_cfg["attribution"], {"commit": "", "pr": ""})

        if tomllib is not None:
            with open(self.codex, "rb") as f:
                codex_cfg = tomllib.load(f)
            self.assertEqual(codex_cfg["shell_environment_policy"]["set"]["GIT_AUTHOR_NAME"],
                             "Karel Břinda's Codex")

        self.assertEqual(os.stat(self.gemini).st_mode & 0o777, 0o600)
        self.assertIn('GIT_AUTHOR_EMAIL="karel.brinda+gemini@gmail.com"', read(self.gemini))
        self.assertEqual(os.stat(self.ag_script).st_mode & 0o777, 0o755)
        self.assertIn("ai-git-attribution", json.loads(read(self.ag_hooks)))

        code, out2, err = self.run_script()
        self.assertEqual(code, 0, err)
        self.assertEqual(out2.count("unchanged:"), 5)

    def test_preserves_existing_settings(self):
        write(self.claude, json.dumps({
            "theme": "dark",
            "includeCoAuthoredBy": True,
            "attribution": {"commit": "By Claude", "commitTrailers": True},
            "env": {"FOO": "bar"},
        }))
        write(self.codex, (
            'model = "gpt-5"\n\n'
            '[shell_environment_policy.set]\n'
            'KEEP = "1"\n'
            'GIT_AUTHOR_NAME = "Old"\n\n'
            '# Next section comment\n'
            '[projects."/tmp/p"]\n'
            'trust_level = "trusted"\n'
        ))
        write(self.gemini, "# secret\nGEMINI_API_KEY=xyz\nexport GIT_AUTHOR_NAME='Old'\n")
        write(self.ag_hooks, json.dumps({"other-hook": {"Stop": []}}))

        code, _, err = self.run_script()
        self.assertEqual(code, 0, err)

        claude_cfg = json.loads(read(self.claude))
        self.assertEqual(claude_cfg["theme"], "dark")
        self.assertEqual(claude_cfg["env"]["FOO"], "bar")
        self.assertIs(claude_cfg["includeCoAuthoredBy"], False)
        self.assertEqual(claude_cfg["attribution"], {"commit": "", "pr": "", "commitTrailers": False})

        codex_text = read(self.codex)
        self.assertIn("# Next section comment\n[projects.", codex_text)
        if tomllib is not None:
            with open(self.codex, "rb") as f:
                codex_cfg = tomllib.load(f)
            self.assertEqual(codex_cfg["shell_environment_policy"]["set"]["KEEP"], "1")
            self.assertEqual(codex_cfg["shell_environment_policy"]["set"]["GIT_AUTHOR_EMAIL"],
                             "karel.brinda+codex@gmail.com")

        gemini_text = read(self.gemini)
        self.assertIn("GEMINI_API_KEY=xyz\n", gemini_text)
        self.assertIn('export GIT_AUTHOR_NAME="Karel Břinda\'s Gemini"\n', gemini_text)

        hooks_cfg = json.loads(read(self.ag_hooks))
        self.assertIn("other-hook", hooks_cfg)
        self.assertIn("ai-git-attribution", hooks_cfg)

    def test_selected_agent_and_invalid_arg(self):
        code, _, _ = self.run_script("codex")
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(self.codex))
        self.assertFalse(os.path.exists(self.claude))

        code, _, _ = self.run_script("unknown")
        self.assertEqual(code, 1)

    def test_antigravity_hook_and_git_commit(self):
        if shutil.which("git") is None:
            self.skipTest("git not found")
        self.run_script("claude", "antigravity")
        write(os.path.join(self.home, ".gitconfig"), "[user]\n\tname = Regular\n\temail = reg@example.com\n")

        # Non-git commands pass through untouched
        res = self.run_hook({"toolCall": {"name": "run_command", "args": {"CommandLine": "ls -la"}}})
        self.assertEqual(res, {"decision": "allow"})

        # Git command is rewritten cleanly even under LC_ALL=C and commits as Gemini
        repo = os.path.join(self.tmp, "repo")
        git_cmd = "git init -q '{}' && git -C '{}' commit -q --allow-empty -m test".format(repo, repo)
        res = self.run_hook(
            {"toolCall": {"name": "run_command", "args": {"CommandLine": git_cmd}}},
            extra_env={"LC_ALL": "C", "LANG": "C"},
        )
        rewritten = res["overwrite"]["CommandLine"]
        self.assertEqual(
            self.run_hook({"toolCall": {"name": "run_command", "args": {"CommandLine": rewritten}}}),
            {"decision": "allow"},
        )

        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=self.home, GIT_CONFIG_NOSYSTEM="1")
        subprocess.check_call(["sh", "-c", rewritten], env=env)
        log = subprocess.check_output(
            ["git", "-C", repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>"], env=env
        ).decode("utf-8").strip()
        ident = "Karel Břinda's Gemini <karel.brinda+gemini@gmail.com>"
        self.assertEqual(log, ident + "|" + ident)


if __name__ == "__main__":
    unittest.main()
