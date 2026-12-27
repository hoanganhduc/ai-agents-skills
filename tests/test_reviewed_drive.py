"""Offline integration of the managed launcher, real containment and synthetic CLIs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.test_autonomous_research_loop import _primary_containment_available

RUNTIME = Path(__file__).resolve().parents[1] / "canonical/runtime"
SKILL = Path("skills/autonomous-research-loop-runtime")
sys.dont_write_bytecode = True
sys.path.insert(0, str(RUNTIME / SKILL))
import reviewed_drive as workflow
import reviewed_git as policy

DRAFT = """#!/usr/bin/python3
import os,sys,re
from pathlib import Path
base = Path(__file__).parent
assert 'AAS_RUNTIME_PYTHON' not in os.environ
assert 'AUTOLOOP_PROMPT' not in os.environ and 'OPENAI_API_KEY' not in os.environ
if sys.argv[1:] == ['login','status']:
    sys.exit(0)
assert sys.argv[1]=='exec' and 'read-only' in sys.argv and sys.argv[-1]=='-'
prompt=sys.stdin.read()
n=re.search(r'END_ARGUMENT_([0-9]+)',prompt)[1]
with (base/'drafts').open('a', encoding="utf-8") as f: f.write(n+'\\n')
print(f'# Argument {n}\\n\\nOne observation.')
for sha in re.findall(r'": "([a-f0-9]{40})"',prompt):
    print('- '+sha[:12]+' | note.md | This requires a separate hypothesis.')
print('END_ARGUMENT_'+n)
"""
REVIEW = """#!/usr/bin/python3
import os,sys,re,json
from pathlib import Path
base = Path(__file__).parent
assert os.environ.get('SSH_CONNECTION') == 'headless'
if sys.argv[1:] == ['usage','--json']:
    sys.exit(int((base/'signed-out').exists()))
assert sys.argv[1]=='-p' and '--sandbox' in sys.argv and 'plan' in sys.argv
assert 'One observation' in Path('argument.md').read_text(encoding="utf-8")
if (base/'reject-once').exists():
    (base/'reject-once').unlink()
    sys.exit(1)
marker=re.search('exactly ([a-f0-9]{32})',sys.argv[2])[1]
report=dict(verdict='partial',proof_check='First claim only',remaining='A gap',next_action='Check assumptions',marker=marker)
print(json.dumps(dict(status='SUCCESS',response=json.dumps(report))))
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux host workflow")
class ReviewedDriveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "test project"
        self.repo.mkdir()
        self.loop = self.base / "loop"
        self.home = self.base / "home"
        self.home.mkdir(mode=0o700)
        self.env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                    "GIT_CONFIG_NOSYSTEM": "1"}
        self.runtime = self.home / "runtime"
        dest = self.runtime / "workspace" / SKILL
        shutil.copytree(RUNTIME / SKILL, dest, ignore=shutil.ignore_patterns("__pycache__"))
        self.runtime.chmod(0o700)
        for name in ("run_skill.sh", "load_secret_env.py", "arl_credential_broker.py"):
            shutil.copyfile(RUNTIME / "runners" / name, self.runtime / name)
        for file in self.runtime.rglob("*"):
            file.chmod(0o700 if file.is_dir() or file.suffix == ".sh" else 0o600)
        self.launch = [str(self.runtime / "run_skill.sh"), str(SKILL / "run_autonomous_research_loop.sh")]
        self.pair = ["--reviewed", "--agy-headless"]
        for provider, script in [("codex", DRAFT), ("agy", REVIEW)]:
            p = self.base / provider
            p.write_text(script, encoding="utf-8")
            p.chmod(0o700)
            self.pair.extend([f"--{provider}-bin", str(p)])

    def cli(self, *args, success=True):
        result = subprocess.run([*self.launch, *args], cwd=self.repo, env=self.env,
                                encoding="utf-8", errors="replace", capture_output=True, timeout=40)
        if success:
            logs = [p.read_text(encoding="utf-8")[-400:] for p in (self.loop / 'driver_logs').glob('*.log')]
            self.assertEqual(result.returncode, 0, (result.stderr[-600:], result.stdout[-450:], logs))
        return result

    def init(self, n=1, mode="off"):
        self.cli("init", "--dir", self.loop, "--goal-focus-mode", mode, "--goal", "Test goal",
                 "--success-criteria", "Independent check", "--max-iterations", str(n))

    def drive(self, *args, success=True):
        return self.cli("drive", "--root", self.repo, "--dir", self.loop, "--poll", "0",
                        "--notify", "off", "--panel", "off", "--formal-policy", "off",
                        *args, success=success)

    def rows(self):
        return [json.loads(s) for s in (self.loop / "iterations.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_auth_preflight(self):
        self.cli("auth-check", "--provider", "codex", "--binary", self.base / "codex")
        args = ["auth-check", "--provider", "antigravity", "--binary", self.base / "agy"]
        self.assertNotEqual(self.cli(*args, success=False).returncode, 0)
        self.cli(*args, "--agy-headless")
        (self.base / "signed-out").touch()
        self.assertNotEqual(self.cli(*args, "--agy-headless", success=False).returncode, 0)
        self.assertFalse((self.base / "drafts").exists())

    @unittest.skipUnless(_primary_containment_available(), "needs functional Bubblewrap")
    def test_host_records_worker_result_through_installed_launcher(self):
        self.init()
        program = """import json,os
assert not any(k in os.environ for k in ('AAS_RUNTIME_PYTHON','AAS_PROVIDER_SECRETS_FILE','OPENAI_API_KEY'))
with open(os.environ['AUTOLOOP_RESULT_FILE'],'x', encoding="utf-8") as out:
    json.dump(dict(iteration=int(os.environ['AUTOLOOP_ITERATION']), objective='Research',
                   decision='revise', output='Progress', remaining_gap='Unknown',next_action='Review'),out)
"""
        cmd = shlex.join(['/usr/bin/python3', '-I', '-c', program])
        self.drive("--host-append", "--cmd", cmd)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]['output'], 'Progress')
        self.assertEqual(self.rows()[0]['decision'], 'blocked')
        self.cli("validate", "--dir", self.loop)

    def test_enforced_loop_rejects_custom_lane(self):
        self.init(mode="enforce")
        result = self.drive("--cmd", "false", "--host-append", success=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.rows(), [])

    @unittest.skipUnless(_primary_containment_available(), "needs functional Bubblewrap")
    def test_review_retry_then_restart(self):
        self.init(2)
        (self.base / 'reject-once').touch()
        self.drive(*self.pair)
        self.assertEqual((self.base / "drafts").read_text(encoding="utf-8").splitlines(), ["1", "2"])
        rows = self.rows()
        self.assertEqual([x['decision'] for x in rows], ["revise", "blocked"])
        self.assertIn("partial", rows[0]['completed_summary'])
        self.assertEqual(rows[0]['proposed_next_action'], 'Check assumptions')
        self.assertEqual(rows[1]['objective'].split()[0], 'Consolidate')
        events = [json.loads(line) for line in
                  (self.loop / 'driver_logs/progress.jsonl').read_text(encoding="utf-8").splitlines()]
        completed = [e for e in events if e['event'] == 'iteration_ok']
        self.assertEqual([e['review_status'] for e in completed], ['pending', 'pending'])
        self.assertIn('partial', completed[0]['notification']['sections']['completed'])
        self.drive(*self.pair)
        self.assertEqual(self.rows(), rows)

    @unittest.skipUnless(_primary_containment_available(), "needs functional Bubblewrap")
    def test_failed_login_spends_no_generation(self):
        self.init()
        (self.base / "signed-out").touch()
        result = self.drive(*self.pair, "--max-failures", "1", success=False)
        self.assertEqual(result.returncode, 7, result.stdout)
        self.assertFalse((self.base / 'drafts').exists())
        self.assertEqual(self.rows(), [])

    def test_write_only_unit(self):
        self.init()
        target = self.base / 'research.service'
        self.drive(*self.pair, "--write-user-unit", target)
        text = target.read_text(encoding="utf-8")
        self.assertIn('Restart=on-abnormal', text)
        self.assertIn('"--iteration-timeout" "7200"', text)
        self.assertIn('WantedBy=default.target', text)
        self.assertFalse((self.base / "drafts").exists())
        result = self.drive(*self.pair, "--write-user-unit", target, success=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_text(encoding="utf-8"), text)


    def test_submission_is_data_only(self):
        self.init()
        path = self.base / "answer.json"
        row = dict(iteration=1, objective="Check", output="No proof", next_action="Review",
                   remaining_gap="Open", decision="revise")
        def submit():
            return workflow.submission(self.loop, self.repo, path, 1, reviewed=False, refs="", url=None)
        for override in (dict(iteration=2), dict(iteration=True), dict(decision="stop"),
                         dict(next_action=""), dict(dir="other"), dict(stop_reason="success")):
            path.write_text(json.dumps({**row, **override}), encoding="utf-8")
            with self.assertRaises(ValueError):
                submit()
        path.unlink()
        path.symlink_to(self.loop / "loop_state.json")
        with self.assertRaises(RuntimeError):
            submit()
        self.assertEqual(self.rows(), [])

    def test_receipt_must_match_reviewed_draft_and_context(self):
        self.init(2)
        folder = self.loop / "reviewed/iter0001"
        folder.mkdir(parents=True)
        _, context = workflow._context(self.loop, 1, "")
        (folder / "context.sha256").write_text(workflow._digest(context.encode()), encoding="utf-8")
        argument = b"First draft\n"
        (folder / "argument.md").write_bytes(argument)
        digest = workflow._digest(argument)
        review = dict(verdict="candidate", proof_check="Check independently", remaining="Audit",
                      next_action="Review the statement", argument_sha256=digest)
        data = json.dumps(review).encode()
        (folder / "review.json").write_bytes(data)
        request = self.base / "submitted"
        receipt = dict(iteration=1, argument_sha256=digest, review_sha256=workflow._digest(data))
        request.write_text(json.dumps(receipt), encoding="utf-8")

        def read():
            return workflow.submission(self.loop, self.repo, request, 1, reviewed=True, refs="", url=None)

        flags, _ = read()
        self.assertIn("--decision=revise", flags)
        self.assertTrue(any(x.startswith("--next-action=Independently audit") for x in flags))
        (folder / "argument.md").write_bytes(b"Unreviewed replacement\n")
        with self.assertRaisesRegex(ValueError, "receipt"):
            read()
        receipt["argument_sha256"] = workflow._digest((folder / "argument.md").read_bytes())
        request.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "different argument"):
            read()
        (folder / "context.sha256").write_text("wrong", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "context"):
            read()

    def test_changed_publication_bytes_and_destination_are_refused(self):
        self.init()
        url = "https://example.invalid/research.git"
        files = {"argument.md": b"Reviewed\n", "review.json": b"{}\n"}
        folder = self.loop / "reviewed/iter0001"
        folder.mkdir(parents=True)
        for name, data in files.items():
            (folder / name).write_bytes(data)
        tag = policy.binding(url, "main", 1, files)
        (self.loop / "iterations.jsonl").write_text(json.dumps(
            {"iteration": 1, "evidence_checked": {"source_ids": [tag]}}) + "\n", encoding="utf-8")
        with mock.patch.object(policy, "publish") as publish:
            with self.assertRaises(ValueError):
                policy.pending(self.loop, self.repo, url, "other")
            (folder / "argument.md").write_text("Changed", encoding="utf-8")
            with self.assertRaises(ValueError):
                policy.pending(self.loop, self.repo, url, "main")
            publish.assert_not_called()

    def test_ledger_shard_and_last_action(self):
        self.init(3)
        self.cli("append-iteration", "--dir", self.loop, "--mode", "bounded-research",
                 "--objective", "Test", "--decision", "continue", "--next-action", "Inspect failure")
        live = self.loop / "iterations.jsonl"
        live.rename(self.loop / "iterations.1.jsonl")
        live.touch()
        self.assertEqual(workflow._context(self.loop, 2, "")[0], "Inspect failure")

    def test_switch_is_private_and_never_reroutes(self):
        switch = self.base / "switch"
        self.assertFalse(workflow.notification_enabled(str(switch)))
        switch.write_text("on\n", encoding="utf-8")
        switch.chmod(0o600)
        self.assertTrue(workflow.notification_enabled(str(switch)))
        switch.write_text("off", encoding="utf-8")
        self.assertFalse(workflow.notification_enabled(str(switch)))
        switch.write_text("telegram", encoding="utf-8")
        self.assertFalse(workflow.notification_enabled(str(switch)))
        switch.write_text("on", encoding="utf-8")
        switch.chmod(0o644)
        self.assertFalse(workflow.notification_enabled(str(switch)))
        switch.chmod(0o600)
        link = self.base / "alias"
        link.symlink_to(switch)
        self.assertFalse(workflow.notification_enabled(str(link)))
        self.init()
        refused = self.drive(*self.pair, "--notify-switch", str(switch), success=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertFalse((self.base / "drafts").exists())

    @unittest.skipUnless(_primary_containment_available(), "needs functional Bubblewrap")
    def test_live_switch_between_events_without_restart(self):
        self.init()
        switch = self.base / "switch"
        switch.write_text("off", encoding="utf-8")
        switch.chmod(0o600)
        bridge = self.runtime / "workspace/skills/remote-bridge/run_remote_bridge.sh"
        bridge.parent.mkdir()
        # This is an offline capture stub. It does not import a transport or read credentials.
        bridge.write_text("""#!/usr/bin/python3
import sys,os,json
event=json.load(sys.stdin)
assert os.environ['AAS_REMOTE_STRICT_NOTIFY_CHANNEL']=='zulip'
with open(os.environ['HOME']+'/captured','a', encoding="utf-8") as out:out.write(event['event']+'\\n')
print(json.dumps(dict(ok=True,delivery=dict(delivered=True))))
""", encoding="utf-8")
        bridge.chmod(0o700)
        program = """import json,os,sys
from pathlib import Path
Path(sys.argv[1]).write_text('on', encoding="utf-8")
Path(os.environ['AUTOLOOP_RESULT_FILE']).write_text(json.dumps(dict(iteration=1,objective='Check',
    output='Partial',remaining_gap='Unknown',next_action='review',decision='revise')), encoding="utf-8")
"""
        self.drive("--host-append", "--cmd", shlex.join(['/usr/bin/python3', '-I', '-c', program, str(switch)]),
                   "--notify", "zulip", "--notify-switch", switch)
        events = (self.home / "captured").read_text(encoding="utf-8").splitlines()
        self.assertNotIn("drive_start", events)
        self.assertEqual(events.count("iteration_ok"), 1)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env,
                                       encoding="utf-8", errors="strict", stderr=subprocess.PIPE).strip()

    def git_fixture(self):
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Offline Test")
        self.git("config", "user.email", "offline@localhost")
        (self.repo / "note.md").write_text("a local proof\n", encoding="utf-8")
        self.git("add", "note.md")
        self.git("commit", "-m", "fixture")
        bare = self.base / "origin.git"
        self.git("clone", "--bare", ".", str(bare))
        url = bare.as_uri()
        self.git("remote", "add", "origin", url)
        self.git("push", "origin", "HEAD:refs/heads/evidence")
        return url

    @unittest.skipUnless(_primary_containment_available(), "needs functional Bubblewrap")
    def test_reviewed_publication_and_branch_reading(self):
        self.init(2)
        url = self.git_fixture()
        parent = self.git("rev-parse", "HEAD")
        (self.repo / "note.md").write_text("unrelated edits", encoding="utf-8")
        (self.repo / "private.txt").write_text("untracked draft", encoding="utf-8")
        self.drive(*self.pair, "--review-branches", "--git-url", url, "--publish-branch", "main")
        self.assertEqual(self.rows()[0]["proposed_next_action"], "Check assumptions")
        self.assertEqual(self.git("rev-list", "--count", parent + "..HEAD"), "2")
        files = set(self.git("diff", "--name-only", parent, "HEAD").splitlines())
        self.assertEqual(files, {f"research-loop/iterations/iter{n:04d}/{name}" for n in (1,2)
                                 for name in ("argument.md", "review.json", "branches.json")})
        self.assertEqual((self.repo / "note.md").read_text(encoding="utf-8"), "unrelated edits")
        heads = self.git("ls-remote", "--heads", "origin")
        self.assertIn(self.git("rev-parse", "HEAD") + "\trefs/heads/main", heads)
        self.assertIn(parent + "\trefs/heads/evidence", heads)
        self.assertEqual(len(heads.splitlines()), 2)
        self.assertTrue((self.loop / 'reviewed/iter0002/published').is_file())

    def test_stale_and_missing_branch_sources(self):
        url = self.git_fixture()
        with mock.patch.dict(os.environ, self.env, clear=True):
            heads = policy.snapshot(self.repo, url)
            self.assertEqual(set(heads), {"evidence"})
            reference = f"- {heads['evidence'][:12]} | note.md | Relevant for special cases"
            self.assertTrue(policy.covered(self.repo, url, heads, reference))
            self.assertFalse(policy.covered(self.repo, url, heads, reference.replace("note.md","missing")))
            self.assertFalse(policy.covered(self.repo, url, heads, "incomplete analysis\n" + reference))
            self.assertFalse(policy.covered(self.repo, url, {}, reference))
            self.assertFalse(policy.covered(self.repo, url, heads, ""))
            self.assertFalse(policy.covered(self.repo, url, {}, "incomplete analysis"))

    def test_refuse_new_branches_and_unrelated_commits(self):
        url = self.git_fixture()
        files = {"argument.md": b"Note\n", "review.json": b"{}\n"}
        old = self.git("ls-remote", "--heads", "origin")
        with mock.patch.dict(os.environ, self.env, clear=True):
            for branch, remote in (("elsewhere", url), ("main", url + "extra")):
                with self.assertRaises(ValueError):
                    policy.publish(self.repo, remote, branch, 1, files)
            with self.assertRaises(ValueError):
                policy.publish(self.repo, url, "main", 1, dict(files, unrelated=b"private"))
            (self.repo / "other").write_text("other", encoding="utf-8")
            self.git("add", "other")
            with self.assertRaises(ValueError):
                policy.publish(self.repo, url, "main", 1, files)
            self.git("commit", "-m", "do not push")
            with self.assertRaises(ValueError):
                policy.publish(self.repo, url, "main", 1, files)
        self.assertEqual(old, self.git("ls-remote", "--heads", "origin"))

    def test_network_failure_reuses_same_commit(self):
        url = self.git_fixture()
        files = {"argument.md": b"Note\n", "review.json": b"{}\n"}
        original = policy._git

        def offline(root, *args, **kw):
            if "push" in args:
                raise RuntimeError("offline")
            return original(root, *args, **kw)
        with mock.patch.dict(os.environ, self.env, clear=True):
            with mock.patch.object(policy, "_git", side_effect=offline), self.assertRaises(RuntimeError):
                policy.publish(self.repo, url, "main", 1, files)
            tip = self.git("rev-parse", "HEAD")
            self.assertEqual(policy.publish(self.repo, url, "main", 1, files), tip)
            self.assertEqual(policy.publish(self.repo, url, "main", 1, files), tip)
            self.assertEqual(self.git("rev-parse", "HEAD"), tip)
