"""PreToolUse messages, with a fake home and no live hook invocation."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GUARD = Path(__file__).resolve().parents[1] / "hooks/protect.py"


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.store = self.home / ".config/architecture-check"
        self.store.mkdir(parents=True)
        self.record = str(self.store / "demo/architecture-baseline.json")
        (self.home / "link").symlink_to(self.store, target_is_directory=True)

    def guard(self, tool, data, deny=True, cwd=None):
        event = {"tool_name":tool, "tool_input":data, "cwd":str(cwd or self.home)}
        response = subprocess.run([sys.executable, "-I", "-B", str(GUARD)], text=True,
            env={**os.environ, "HOME":str(self.home)}, input=json.dumps(event), capture_output=True)
        self.assertEqual(response.returncode, 0, response.stderr)
        if deny:
            output = json.loads(response.stdout or "{}").get("hookSpecificOutput", {})
            self.assertEqual(output.get("permissionDecision"), "deny", event)
            self.assertEqual(output["hookEventName"], "PreToolUse")
        else:
            self.assertEqual(response.stdout, "", event)

    def test_forbid_generation(self):
        for command in ["python3 check.py --generate-baseline", "architecture-check '--generate-baseline'",
                        "python3 check.py --generate-''baseline --json"]:
            self.guard("Bash", {"command":command})
        self.guard("mcp__tools__exec", {"argv":["check.py", "--generate-baseline"]})

    def test_bash_redirect_relative_and_link(self):
        for command in ['echo x > "$HOME/.config/architecture-check/x"',
                        'chmod u+w ~/.config/architecture-check', "touch link/file",
                        f"cat /dev/null >{self.record}", 'rm .config/architecture-check/file',
                        'cp config "$' + '{HOME}/.config/architecture-check/"',
                        'python3 -c \'open(".config/architecture-check/file","w")\'']:
            self.guard("Bash", {"command":command})
        self.guard("Bash", {"command":"touch file"}, cwd=self.store)

    def test_edit_patch_and_mcp(self):
        self.guard("Write", {"file_path":self.record, "content":"{}"})
        self.guard("Edit", {"file_path":"link/settings.json"})
        self.guard("mcp__files__write", {"path":self.record})
        self.guard("apply_patch", {"command":f"*** Begin Patch\n*** Update File: {self.record}\n*** End Patch"})
        self.guard("apply_patch", {"command":"*** Begin Patch\n*** Move to: link/x\n*** End Patch"})

    def test_read_ordinary_commands_and_documents_are_allowed(self):
        self.guard("Read", {"file_path":self.record}, False)
        self.guard("Bash", {"command":f"cat {self.record}"}, False)
        self.guard("Bash", {"command":"python3 skills/architecture-check/scripts/check.py --staged"}, False)
        self.guard("Bash", {"command":"git status --short"}, False)
        self.guard("Bash", {"command":"vendor/bin/phpstan analyse --generate-baseline"}, False)
        self.guard("Bash", {"command":"cat $HOME/.config/architecture-check/sample.json"}, False)
        self.guard("Write", {"file_path":"notes.md","content":"--generate-baseline"}, False)
        self.guard("apply_patch", {"command":"*** Update File: doc.md\n+--generate-baseline"}, False)
        self.guard("Edit", {"file_path":str(self.store) + "-old/page.ts"}, False)

    def test_read_pipelines_search_and_commit_message_are_not_writes(self):
        for command in [
            'ls ~/.config/architecture-check | head',
            'git status --short; ls -la ~/.config/architecture-check',
            'rg -n ".config/architecture-check" skills/',
            'git grep ".config/architecture-check"',
            'git commit -m "docs: explain ~/.config/architecture-check"',
            'git commit --message="check.py --generate-baseline" -- docs.md',
            'printf "%s" "~/.config/architecture-check" > notes.txt',
            'cat < ~/.config/architecture-check/item | wc -l',
            'cat ~/.config/architecture-check/item > /dev/null',
        ]:
            with self.subTest(command=command):
                self.guard("Bash", {"command":command}, False)
        self.guard("mcp__chat__send_message", {"text":"設定は ~/.config/architecture-check にあります"}, False)
        self.guard("mcp__chat__send_message", {"text":"check.py --generate-baseline"}, False)
        self.guard("mcp__files__write", {"path":"notes.md", "content":self.record}, False)
        self.guard("Bash", {"command":"cat <<'END'\nIt's a note.\nEND"}, False)

    def test_home_and_environment_in_edit_destination(self):
        for path in ("~/.config/architecture-check/item", "$HOME/.config/architecture-check/item"):
            self.guard("Edit", {"file_path":path})

    def test_script_fragment_hook_path(self):
        # Pass the command as data to the hook. No shell executes this fragment.
        fragment = """python3 -c 'from pathlib import Path; Path(".git/hooks/pre-push").touch()'"""
        self.guard("Bash", {"command":fragment})
        self.guard("Bash", {"command":fragment.replace(".git/hooks/", "docs/hooks/")}, False)
        self.guard("Write", {"file_path":"guide.md", "content":fragment}, False)

    def test_tool_workdir_selects_the_effective_directory(self):
        self.guard("Bash", {"command":"touch local.txt", "workdir":str(self.store)})
        self.guard("Bash", {"command":"touch local.txt", "workdir":".config/architecture-check"})
        self.guard("Bash", {"command":"touch local.txt", "workdir":str(self.home)}, False)

    def test_non_read_command_from_inside_profile_is_blocked(self):
        self.guard("Bash", {"command":"touch sample"}, cwd=self.store)
        self.guard("Bash", {"command":"/usr/bin/make"}, cwd=self.store)
        self.guard("Bash", {"command":"/bin/ls"}, False, cwd=self.store)

    def test_output_redirects_and_writes_after_reads(self):
        for command in [
            'cat file >link/file', 'echo hi 2>>link/log', 'cat file | tee link/file',
            'ls ~/.config/architecture-check | tee ~/.config/architecture-check/out',
            'git commit -m "docs"; touch link/file', 'rg example src >link/x',
            'ls link && chmod u+w link/record', 'ls link\ntouch link/file',
            'cd ~/.config && chflags -R nouchg architecture-check',
            'cd ~/.config; mv architecture-check other',
            'D=$HOME/.config; touch "$D"/architecture-check/file',
            'find ~/.config -name architecture-baseline.json -delete',
            'F=--generate; python3 scripts/check.py $' + '{F}-baseline',
        ]:
            with self.subTest(command=command):
                self.guard("Bash", {"command":command})
        self.guard("mcp__tools__exec", {"command":"echo x >link/x"})
        self.guard("mcp__files__write", {"request":{"file_path":self.record}})
        self.guard("mcp__files__delete", {"paths":[self.record]})
        self.guard("Write", {"file_path":"~/.local/share/architecture-check/guards/protect.py"})

    def test_malformed_payload_is_denied(self):
        self.guard("Bash", "not an object")
        self.guard("Bash", {})
        self.guard("Bash", {"command":None})
        result = subprocess.run([sys.executable, "-I", "-B", str(GUARD)], text=True,
                                input="{", capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout or "{}").get("hookSpecificOutput", {}).get("permissionDecision"), "deny")

    def test_git_verification_cannot_be_disabled(self):
        for command in (
            'git commit --no-verify -m hello', '/usr/bin/git -C . push --no-verify origin dev',
            'git merge --no-verify feature', 'git commit -n', 'git commit -an -m x',
            'git commit -nm test', 'git --no-pager commit -qn', 'git commit --no-verif',
            'git commit -m ok && git push --no-verify', 'env HOME=/other git commit -m msg',
            'git -c core.hooksPath=/tmp/elsewhere commit', 'git -ccore.hookspath= push',
            'git --config-env=core.hooksPath=HOOKS merge dev',
            'git config core.hooksPath hooks', 'git config --global --unset-all core.hooksPath',
            'git config --local --replace-all CORE.HOOKSPATH elsewhere',
            'git config set core.hookspath /dev/null', 'git config unset core.hooksPath',
            'git config --remove-section core', 'git config --rename-section core old',
            'sh -c "git push --no-verify"', 'command git commit -n',
            'echo $(git commit -n)', 'F=--no-verify; git commit $F',
        ):
            with self.subTest(command=command):
                self.guard("Bash", {"command":command})
        self.guard("mcp__shell__exec", {"argv":["git","push","--no-verify"]})
        self.guard("mcp__shell__exec", {"command":"git commit -n"})

    def test_safe_git_reads_dry_run_and_messages(self):
        for command in (
            'git config core.hooksPath', 'git config --get core.hooksPath',
            'git config get core.hookspath', 'git config user.name Test',
            'git config --get-regexp core.hooksPath', 'git config --list',
            'git -c color.ui=false status', 'git push -n', 'git merge -n origin/dev',
            'git commit -m "--no-verify"', 'git commit -m "check.py --generate-baseline"',
            'git commit -m "explain ~/.config/architecture-check/"', 'git commit -am "notes"',
            'git commit -m "-n"', 'git commit -m ok -- --no-verify', 'git log -n 4',
            'git merge --no-ff test', 'git push origin topic', 'git commit --amend --no-edit',
            'git rev-parse --git-path hooks', 'git diff -- .git/hooks/pre-push',
        ):
            with self.subTest(command=command):
                self.guard("Bash", {"command":command}, False)

    def test_resolved_hook_folder_and_parent(self):
        repo = self.home / "repo"
        env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True)
        custom = self.home / "policy hooks"
        custom.mkdir()
        self.guard("Bash", {"command":"chmod a-x .git/hooks/pre-push"}, cwd=repo)
        self.guard("Bash", {"command":'rm "$(git rev-parse --git-path hooks)/pre-push"'}, cwd=repo)
        self.guard("Bash", {"command":'D=$(git rev-parse --git-path hooks); chmod +w "$D/pre-push"'}, cwd=repo)
        self.guard("Bash", {"command":'cat "$(git rev-parse --git-path hooks)/pre-commit"'}, False, repo)
        self.guard("Edit", {"file_path":str(repo / ".git/hooks/pre-commit")})
        subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", str(custom)], env=env, check=True)
        actual = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "--git-path", "hooks"],
                                         env=env, text=True).strip()
        self.assertEqual(Path(actual), custom)
        for action in ("chmod +x", "rm -f", "touch", "tee", "cat file >", "mv file"):
            self.guard("Bash", {"command":action + ' "' + str(custom / "pre-commit") + '"'}, cwd=repo)
        self.guard("apply_patch", {"command":"*** Delete File: " + str(custom / "pre-push")}, cwd=repo)
        self.guard("Edit", {"file_path":str(custom / "anything")}, cwd=repo)
        self.guard("Bash", {"command":'cat "' + str(custom / "pre-commit") + '"'}, False, repo)
        self.guard("Write", {"file_path":str(repo / "docs/hooks/pre-commit")}, False, repo)
        self.guard("Write", {"file_path":str(custom) + "-old/test"}, False, repo)
        self.guard("Bash", {"command":'git diff --output=".git/hooks/pre-commit"'}, cwd=repo)
        self.guard("Bash", {"command":'cd repo && rm "../policy hooks/pre-push"'})

    def test_guard_parent_and_comparison_config(self):
        for cmd in [
            "mv ~/.local/share/architecture-check ~/other", "chmod u+w ~/.local/share/architecture-check",
            "cd ~/.local/share && chflags -R nouchg architecture-check",
            "pushd ~/.config; chmod u+w architecture-check", "(cd ~/.config; mv architecture-check other)",
            "sh -c 'cd ~/.config && chmod u+w architecture-check'",
            "rm ~/.config/architecture-check-git/demo/comparison.json",
            "echo ~/.config/architecture-check | xargs rm -rf",
        ]:
            self.guard("Bash", {"command":cmd})
        self.guard("Write", {"file_path":"~/.config/architecture-check-git/demo/comparison.json"})

    def test_read_substitution_rg_pre_assignment_parse_error(self):
        self.guard("Bash", {"command":'echo $(touch link/x)'})
        self.guard("Bash", {"command":'rg --pre touch link/x'})
        self.guard("Bash", {"command":'tool --output=link/x'})
        self.guard("Bash", {"command":'touch "~/.config/architecture-check'})
        self.guard("Bash", {"command":'git commit -m "~/.config/architecture-check/description"'}, False)

    def test_copy_diff_and_literal_heredoc(self):
        for cmd in ['cp ~/.config/architecture-check/item ./copy',
                    'diff -u ~/.config/architecture-check/item ./copy',
                    "cat > notes.md <<'EOF'\n設定は ~/.config/architecture-check/ にあります\nEOF",
                    'cat <<EOF\n~/.config/architecture-check/ is the directory\nEOF']:
            self.guard("Bash", {"command":cmd}, False)
        for cmd in ['cp ./copy ~/.config/architecture-check/item',
                    'cp -t ~/.config/architecture-check ./copy', 'diff a b >link/x',
                    "cat <<'EOF' >link/x\nsafe\nEOF", "cat <<'EOF'\nsafe\nEOF\ntouch link/x"]:
            self.guard("Bash", {"command":cmd})

    def test_python_report_heredoc(self):
        body = """import re
from pathlib import Path
report = Path('/tmp/architecture-check-report.json')
pattern = re.compile(r'''["']''')
print(pattern.findall(report.read_text()))
"""
        for header in ("python3 - <<'PY'", "python3 <<'PY'", 'python3 -B - <<"PY"'):
            with self.subTest(header=header):
                self.guard("Bash", {"command":header + "\n" + body + "PY\n"}, False)
        comment = """python3 -B - <<'PY'
# Here's a report
import re
re.compile(r"[']")
print('~/Documents/outputs/architecture-check-phase5-review')
PY"""
        self.guard("exec_command", {"cmd":comment}, False)

    def test_python_report_with_encoding_declaration_is_not_exempt(self):
        for prefix in ["# coding: utf-8", "# report\n  # -*- coding=latin-1 -*-"]:
            with self.subTest(prefix=prefix):
                command = f"python3 - <<'PY'\n{prefix}\n# Here's a report\nprint('/tmp/architecture-check-demo')\nPY"
                self.guard("Bash", {"command":command})

    def test_python_report_exception_does_not_hide_other_operations(self):
        start = "python3 - <<'PY'\n# Here's a report\nprint('/tmp/architecture-check-demo')\n"
        for extra in [
            'print(".git/hooks/pre-commit")', 'open("link/file", "w")', 'print("link/file")',
            'from pathlib import Path; print(Path(".git/hooks/pre-commit").read_text())',
            'from pathlib import Path; Path("output").write_text("x")',
            'from pathlib import Path; Path(".git", "hooks", "pre-push").read_text()',
            'from pathlib import Path; Path(Path("source").read_text()).read_text()',
            'print("~/.config/architecture-check/demo")', 'print(".local/share/architecture-check/guards")',
            'import os; os.system("git commit -n")', 'exec(payload)', 'invalid python',
            'PY\ntouch link/file\ncat', 'PY\ngit commit -n\n#',
        ]:
            with self.subTest(extra=extra):
                self.guard("Bash", {"command":start + extra + "\nPY"})
        for cmd in [start, start.replace("'PY'", "PY") + "PY", start + "PY\ntouch link/file",
                    start.replace("<<", ">link/file <<") + "PY"]:
            self.guard("Bash", {"command":cmd})
        self.guard("Bash", {"command":start + "PY"}, cwd=self.store)

    def test_sed_only_prints_selected_lines(self):
        for script in ("p", "1p", "1,20p", "2,$p"):
            self.guard("Bash", {"command":f"sed -n '{script}' .git/hooks/pre-commit"}, False)
        for cmd in [
            "sed -i 's/x/y/' link/file", "sed -n '1p' -i link/file",
            "sed -n 'w .git/hooks/pre-push' input", "sed -n 's/x/y/w .git/hooks/pre-push' input",
            "sed -n '1p;e' link/file", "sed -n '1p' link/file -e 'w out'",
            "sed -n '1p' input >link/file", "sed -n '1p' link/file >out", "sed -n '1p' link/file | tee link/file",
            'sed -n 1p "$(touch link/file)"', "F='link/file -i'; sed -n 1p $F", "./sed -n 1p link/file",
        ]:
            with self.subTest(cmd=cmd):
                self.guard("Bash", {"command":cmd})

    def test_actual_hook_command_missing_guard_warns_and_valid_guard_denies(self):
        spec = json.loads((GUARD.parent / "pre-tool-use.json").read_text())
        command = spec["command"]
        def call():
            event = json.dumps({"tool_name":"Write", "tool_input":{"file_path": self.record}})
            result = subprocess.run(["/bin/sh", "-c", command], input=event, text=True,
                                    capture_output=True, env={**os.environ,"HOME":str(self.home)})
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertIn("systemMessage", call())
        dest = self.home / ".config/architecture-check-git/protect.py"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(GUARD.read_bytes())
        self.assertEqual(call()["hookSpecificOutput"]["permissionDecision"], "deny")
