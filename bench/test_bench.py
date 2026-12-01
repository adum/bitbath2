"""Tests for the parts of the benchmark tools that need no Docker.

    python -m unittest bench.test_bench
"""

import contextlib
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import argparse
import types

from bench import arena, bwrap, cli, gpu, kit, sandbox, signin, tracks
from bench.arena import chosen_names, clear_seasons, other_seasons, reference_files, sealed_entries
from bench.harnesses import (AGY_ACCOUNT_HOSTS, GOOGLE_TOKENS, Harness, activity, error_message, failure_kind,
                             load_keys, usage_records)
from bench.process import run_process, scrub
from bench.run import (FIRST, FIX, STANDING, bot_name, check_command, contents_hash, credentials_for, duration,
                       history, idle, practice_command, rebuild_command, sitting_note, sitting_seconds, status,
                       summary, task)
from bench.sandbox import BenchmarkError, Docker, archive_of, check_archive, extract_archive

# Each track's practice bots, which are in its kit, and the reference bots it holds back.
TRACKS = {
    "micro": (["greedy", "raider", "random", "rush", "turtle", "volley"], ["bastion", "smart", "solid", "vanguard"]),
    "islets": (["forager", "naval", "supply"], ["armada", "breakwater", "brigantine", "trident"]),
}


def tar_with(member, content=b""):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    return stream.getvalue()


class Kit(unittest.TestCase):
    def test_allowlist(self):
        include, copies = kit.read_allowlist("# note\nengine\nkits/python  # the kit\n\nsub/b.py = kits/python/b.py\n")
        self.assertEqual(include, ["engine", "kits/python"])
        self.assertEqual(copies, {"sub/b.py": "kits/python/b.py"})
        with self.assertRaises(SystemExit):
            kit.read_allowlist("engine\nsub/b.py = bots/strong_bot.py\n")

    def test_a_kit_holds_its_practice_bots_and_no_held_back_bot(self):
        self.assertEqual(tracks.names(), sorted(TRACKS))
        for name, (practice, held_back) in TRACKS.items():
            with self.subTest(track=name):
                track = tracks.load(name)
                include, copies = kit.read_allowlist((kit.ROOT / track["allowlist"]).read_text())
                in_kit = {path for path in include if path.startswith("bots/")}
                files = {bot: tracks.reference(spec)[0] for bot, spec in track["references"].items()}
                self.assertEqual(sorted(track["practice"]["bots"]), practice)
                # The kit's bots are the practice bots, with the files they import.
                self.assertEqual(in_kit, {path for bot in practice for path in files[bot]})
                # Every other reference bot is a tournament opponent whose own file stays out.
                self.assertEqual(sorted(set(files) - set(practice)), held_back)
                for bot in held_back:
                    self.assertNotIn(files[bot][0], in_kit, bot)
                # The bots that set the ratings' scale play.
                self.assertIn(track["anchor"].split("=")[0], track["references"])
                self.assertIn(track["practice"]["anchor"].split("=")[0], track["practice"]["bots"])
                # Every game is played with a preset the kit has.
                for config in {track["check_config"], track["practice"]["config"]} | {m["config"] for m in track["maps"]}:
                    self.assertIn(config, include)
                self.assertTrue((kit.ROOT / track["overlay"] / "README.md").is_file())
                self.assertTrue((kit.ROOT / track["overlay"] / "submission" / "bot.toml").is_file())
                self.assertEqual(copies, {"submission/bitbath.py": track["python_kit"]})

    def test_reference_bots_are_packed_with_what_they_import(self):
        read = lambda path: path.encode()
        islets = tracks.load("islets")["references"]
        naval = reference_files(islets["naval"], read, "kits/python/bitbath.py")
        self.assertEqual(sorted(naval), ["bitbath.py", "bot.toml", "naval_bot.py", "supply_bot.py", "vanguard_bot.py"])
        self.assertEqual(naval["bot.toml"], b'run = "python naval_bot.py"\n')
        self.assertEqual(naval["supply_bot.py"], b"bots/supply_bot.py")
        # A bot in another language is built in its directory, and gets no Python kit.
        forager = reference_files(islets["forager"], read, "kits/python/bitbath.py")
        self.assertEqual(sorted(forager), ["bot.toml", "forager_bot.rs"])
        self.assertEqual(forager["bot.toml"],
                         b'run = "forager_bot"\nbuild = "rustc -O forager_bot.rs -o forager_bot"\n')
        # A Python bot in one file is named by its path alone.
        self.assertEqual(reference_files("bots/greedy_bot.py", read, "kits/python/bitbath.py"),
                         {"greedy_bot.py": b"bots/greedy_bot.py", "bitbath.py": b"kits/python/bitbath.py",
                          "bot.toml": b'run = "python greedy_bot.py"\n'})
        with self.assertRaises(BenchmarkError):
            reference_files({"files": ["bots/a.py", "old/a.py"], "run": "python a.py"}, read, "kit.py")


class Archives(unittest.TestCase):
    def test_round_trip(self):
        data = archive_of({"bot.toml": b'run = "python bot.py"\n', "src/bot.py": b"pass\n"})
        check_archive(data)
        with tempfile.TemporaryDirectory() as directory:
            extract_archive(data, directory)
            self.assertEqual((Path(directory) / "src" / "bot.py").read_bytes(), b"pass\n")

    def test_unsafe_archives_are_refused(self):
        link = tarfile.TarInfo("notes")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        for member in (tarfile.TarInfo("../outside"), tarfile.TarInfo("/absolute"), link):
            with self.assertRaises(BenchmarkError, msg=member.name):
                check_archive(tar_with(member))
        with self.assertRaises(BenchmarkError):
            check_archive(tar_with(tarfile.TarInfo("big"), b"x" * 2000), limit=1000)


class Arena(unittest.TestCase):
    def test_two_entries_of_one_name_play_under_two(self):
        image = {"track": "islets", "kit_sha256": "k"}
        season = {"bots": {"naval": {"kind": "reference", "source": "bots/naval_bot.py"}}}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(arena, "ENTRIES", Path(directory)):
            for entry in ("e1", "e2"):
                archive = archive_of({"bot.toml": f'run = "{entry}"\n'.encode()})
                record = {"id": entry, "name": "model", "track": "islets", "sealed": True, "image": image,
                          "submission_sha256": hashlib.sha256(archive).hexdigest()}
                (Path(directory) / entry).mkdir()
                (Path(directory) / entry / "submission.tar").write_bytes(archive)
                (Path(directory) / entry / "entry.json").write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaisesRegex(BenchmarkError, "--name ID=NAME"):
                sealed_entries([], image, False)
            bots = sealed_entries([], image, False, chosen_names(["e2=model-2"], season))
            self.assertEqual({name: bot["source"] for name, bot in bots.items()}, {"model": "e1", "model-2": "e2"})
            # The season knows its entries by their ids, so a name is given once.
            season["bots"].update({name: {"kind": "entry", "source": bot["source"]} for name, bot in bots.items()})
            self.assertEqual(chosen_names([], season), {"e1": "model", "e2": "model-2"})
            self.assertEqual(sorted(sealed_entries([], image, False, chosen_names([], season))), ["model", "model-2"])
        # A name can't change once a season has games under it, and it has to be one the runner takes.
        self.assertEqual(chosen_names(["e2=model-2"], season)["e2"], "model-2")
        with self.assertRaisesRegex(BenchmarkError, "as 'model-2'"):
            chosen_names(["e2=other"], season)
        for option in ("e3", "e3=", "=x", "e3=a b", "e3=" + "x" * 33):
            with self.assertRaises(BenchmarkError, msg=option):
                chosen_names([option], season)

    def test_an_arena_keeps_only_its_own_season(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as elsewhere, \
                mock.patch.object(arena, "SEASONS", Path(directory)):
            home, outside = Path(directory), Path(elsewhere)
            for season in (home / "islets-1", home / "micro-5", home / "trial", outside):
                (season / "games" / "seed1").mkdir(parents=True)
                (season / "games" / "seed1" / "replay.bbr").write_bytes(b"replay")
                (season / "arena.json").write_text("{}", encoding="utf-8")
            # What isn't a season stays: a directory with no arena.json, a
            # file, and a link to a season that is kept somewhere else.
            (home / "notes").mkdir()
            (home / "notes" / "kept.txt").write_text("kept", encoding="utf-8")
            (home / "kept.txt").write_text("kept", encoding="utf-8")
            try:
                os.symlink(outside, home / "linked", target_is_directory=True)
            except OSError:
                # Windows makes a junction for anyone, and a symlink only for some.
                import _winapi
                _winapi.CreateJunction(str(outside), str(home / "linked"))
            try:
                keep = home / "islets-1"
                self.assertEqual([season.name for season in other_seasons(keep)], ["micro-5", "trial"])
                # A season that is new, with nothing on disk yet, has all of them as the others.
                self.assertEqual(len(other_seasons(home / "islets-2")), 3)
                # One that can't be deleted whole keeps its arena.json, so the next arena deletes it.
                said = io.StringIO()
                with mock.patch.object(arena.shutil, "rmtree", side_effect=PermissionError("in use")), \
                        contextlib.redirect_stdout(said):
                    self.assertEqual(clear_seasons(keep), [])
                self.assertIn("Couldn't delete the season micro-5", said.getvalue())
                self.assertTrue((home / "micro-5" / "arena.json").is_file())
                self.assertEqual(clear_seasons(keep), ["micro-5", "trial"])
                self.assertEqual(sorted(path.name for path in home.iterdir()),
                                 ["islets-1", "kept.txt", "linked", "notes"])
                for kept in (keep, outside):
                    self.assertTrue((kept / "arena.json").is_file())
                    self.assertTrue((kept / "games" / "seed1" / "replay.bbr").is_file())
                self.assertTrue((home / "notes" / "kept.txt").is_file())
                self.assertEqual(clear_seasons(keep), [])
                # A season is itself under any spelling the file system takes for it.
                if (home / "ISLETS-1").exists():
                    self.assertEqual(other_seasons(home / "ISLETS-1"), [])
            finally:
                link = home / "linked"
                os.unlink(link) if os.path.islink(link) else os.rmdir(link)


class Harnesses(unittest.TestCase):
    def test_providers(self):
        self.assertEqual(Harness("claude", "m").hosts, ["api.anthropic.com"])
        self.assertEqual(Harness("opencode", "xai/grok").provider, "xai")
        for model in ("grok", "nobody/model"):
            with self.assertRaises(BenchmarkError):
                Harness("opencode", model).provider

    def test_web_tools_are_off(self):
        claude, _ = Harness("claude", "m").command("p")
        self.assertIn("WebFetch,WebSearch,mcp__*", claude)
        codex, stdin = Harness("codex", "m", "high").command("p")
        self.assertIn('web_search="disabled"', codex)
        self.assertEqual(stdin, "p")
        opencode, stdin = Harness("opencode", "xai/grok").command("p")
        self.assertEqual((opencode[-1], stdin), ("p", None))

    def test_a_refused_account_is_a_configuration_error(self):
        inner = json.dumps({"type": "error", "status": 400, "error": {
            "message": "This organization cannot be used for Codex usage.", "code": "codex_byok_restricted_by_x"}})
        events = "".join(json.dumps(event) + "\n" for event in (
            {"type": "error", "message": inner}, {"type": "turn.failed", "error": {"message": inner}}))
        self.assertEqual(failure_kind(events, "", 0), "configuration")
        self.assertEqual(error_message(events), "This organization cannot be used for Codex usage.")
        self.assertEqual(error_message('{"type":"error","message":"plain"}\nnot json\n'), "plain")
        self.assertEqual(error_message('{"type":"result"}\n'), "")

    def test_activity_is_read_from_both_harnesses(self):
        claude = [{"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Trying  a\nnew build order."},
            {"type": "tool_use", "name": "Bash", "input": {"command": "bitbath play"}},
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "bot.py"}}]}}]
        codex = [{"type": "item.started", "item": {"type": "command_execution", "command": "ls"}},
                 {"type": "item.completed", "item": {"type": "command_execution", "command": "ls"}},
                 {"type": "item.completed", "item": {"type": "file_change"}},
                 {"type": "item.completed", "item": {"type": "agent_message", "text": "Done."}}]
        lines = lambda events: "".join(json.dumps(event) + chr(10) for event in events) + "not json" + chr(10)
        self.assertEqual(activity(lines(claude)), {"commands": 1, "edits": 1, "command": "bitbath play",
                                                   "said": "Trying a new build order."})
        self.assertEqual(activity(lines(codex)), {"commands": 1, "edits": 1, "command": "ls", "said": "Done."})
        self.assertEqual(activity(""), {"commands": 0, "edits": 0, "command": "", "said": ""})

    def test_antigravity(self):
        harness = Harness("agy", "gemini-4-carbon-high", "high")
        self.assertEqual((harness.provider, harness.credential_names()), ("google", ["GEMINI_API_KEY"]))
        command, stdin = harness.command("build a bot")
        self.assertEqual(json.loads(stdin), {"event": "user", "message": {"content": "build a bot"}})
        settings = json.loads(command[command.index("--settings") + 1])
        self.assertEqual(settings["modelProvider"], "gemini")
        self.assertEqual(command[-2:], ["--effort", "high"])
        step = lambda **fields: {"event": "step_update", "step_update": fields}
        events = [
            step(step_index=1, state="ACTIVE", step_type="agent_response", text_delta="Reading "),
            step(step_index=1, state="DONE", step_type="agent_response", text_delta="the kit."),
            step(step_index=2, state="ACTIVE", step_type="tool", tool_name="run_command",
                 tool_info={"parameters": {"CommandLine": "ls bots"}}),
            step(step_index=2, state="DONE", step_type="tool", tool_name="run_command",
                 tool_info={"parameters": {"CommandLine": "ls bots"}}),
            step(step_index=3, state="DONE", step_type="tool", tool_name="write_to_file"),
            {"event": "result", "result": {"status": "SUCCESS", "usage": {"total_tokens": 7}}},
        ]
        text = "".join(json.dumps(event) + chr(10) for event in events)
        self.assertEqual(activity(text), {"commands": 1, "edits": 1, "command": "ls bots", "said": "Reading the kit."})
        self.assertIsNone(failure_kind(text, "", 0))
        self.assertEqual(usage_records(text), [{"total_tokens": 7}])
        failed = json.dumps({"event": "result", "result": {"status": "ERROR", "error": "API key not valid."}})
        self.assertEqual(failure_kind(failed, "", 0), "configuration")
        self.assertEqual(error_message(failed), "API key not valid.")

    def test_opencode(self):
        harness = Harness("opencode", "openrouter/deepseek/deepseek-v4-pro", "high")
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}):
            env = harness.environment()
        config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(env["OPENROUTER_API_KEY"], "k")
        self.assertEqual((config["permission"]["*"], config["permission"]["bash"]), ("deny", "allow"))
        self.assertNotIn("webfetch", config["permission"])
        # The model is named, which adds it where OpenCode's own list is older than it.
        self.assertEqual(config["provider"], {"openrouter": {"models": {"deepseek/deepseek-v4-pro": {}}}})
        # Its side jobs go to the model under test too, and a session is given its title, so none is asked for.
        self.assertEqual(config["small_model"], "openrouter/deepseek/deepseek-v4-pro")
        new, old = harness.command("p", version="1.19.6")[0], harness.command("p", version="1.15.10")[0]
        self.assertEqual(new[-6:], ["--title", "bitbath", "--auto", "--variant", "high", "p"])
        self.assertEqual(old[-4:], ["--dangerously-skip-permissions", "--variant", "high", "p"])
        part = lambda kind, **fields: {"type": kind, "part": fields}
        events = [
            part("step_start", id="p1"),
            part("tool_use", id="p2", tool="bash", state={"status": "completed", "input": {"command": "ls  bots"}}),
            part("tool_use", id="p3", tool="read", state={"status": "completed", "input": {"filePath": "a"}}),
            part("tool_use", id="p4", tool="edit", state={"status": "completed", "input": {"filePath": "a"}}),
            part("tool_use", id="p4", tool="edit", state={"status": "completed", "input": {"filePath": "a"}}),
            part("text", id="p5", text="Reading\nthe kit."),
            part("step_finish", id="p6", reason="stop", cost=0.5,
                 tokens={"total": 9, "input": 5, "output": 4, "reasoning": 0, "cache": {"write": 0, "read": 2}}),
        ]
        text = "".join(json.dumps(event) + chr(10) for event in events)
        self.assertEqual(activity(text), {"commands": 1, "edits": 1, "command": "ls bots", "said": "Reading the kit."})
        self.assertEqual(usage_records(text), [{"total": 9, "input": 5, "output": 4, "reasoning": 0,
                                                "cache": {"write": 0, "read": 2}, "cost": 0.5}])
        self.assertIsNone(failure_kind(text, "", 0))
        error = lambda **data: json.dumps({"type": "error", "error": {"name": "APIError", "data": data}})
        refused = error(message="Missing Authentication header", statusCode=401, isRetryable=False)
        self.assertEqual((failure_kind(refused, "", 1), error_message(refused)),
                         ("configuration", "Missing Authentication header"))
        self.assertEqual(failure_kind(error(message="Provider is busy", statusCode=529, isRetryable=True), "", 1),
                         "transient")
        # A step that began and never finished is a failure, though OpenCode itself reports success.
        silent = json.dumps(events[0]) + chr(10)
        self.assertEqual((failure_kind(silent, "", 0), error_message(silent)),
                         ("harness", "OpenCode ended without an answer from the model, and without an error"))

    def test_keys_come_from_the_keys_file_where_the_environment_has_none(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ):
            path = Path(directory) / "keys.env"
            path.write_text("# mine\nOPENROUTER_API_KEY = 'or-key'\nexport XAI_API_KEY=x-key\nPATH=/elsewhere\n"
                            "OPENAI_API_KEY=file\n# DEEPSEEK_API_KEY=off\nnot a line\n", encoding="utf-8")
            os.environ["OPENAI_API_KEY"] = "env"
            for name in ("OPENROUTER_API_KEY", "XAI_API_KEY", "DEEPSEEK_API_KEY"):
                os.environ.pop(name, None)
            before = os.environ.get("PATH")
            self.assertEqual(load_keys(path), (["OPENROUTER_API_KEY", "XAI_API_KEY"], ["PATH"]))
            self.assertEqual([os.environ.get(name) for name in ("OPENROUTER_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY",
                                                                "DEEPSEEK_API_KEY", "PATH")],
                             ["or-key", "x-key", "env", None, before])
            self.assertEqual(load_keys(Path(directory) / "none"), ([], []))

    def test_antigravity_on_an_account(self):
        harness = Harness("agy", "gemini-4-carbon-high", account=True)
        self.assertEqual(harness.hosts, AGY_ACCOUNT_HOSTS)
        self.assertEqual(harness.secret_patterns(), GOOGLE_TOKENS)
        self.assertEqual(Harness("agy", "m").secret_patterns(), ())
        # It runs on the sign-in in its files, and is given no key even where one is set.
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "k"}):
            self.assertEqual(harness.credentials(), {})
            self.assertEqual(harness.environment(), {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
            self.assertEqual(Harness("agy", "m").environment()["GEMINI_API_KEY"], "k")
        command, _ = harness.command("build a bot")
        settings = json.loads(command[command.index("--settings") + 1])
        self.assertNotIn("modelProvider", settings)
        self.assertIn("mcp(*)", settings["permissions"]["deny"])
        self.assertEqual(command[command.index("--model") + 1], "gemini-4-carbon-high")
        # The sign-in's check may leave the model to the account.
        self.assertNotIn("--model", Harness("agy", None, account=True).command("p")[0])
        # It reads the hosts that the proxy refused from Antigravity's log.
        log = ('E1128 client.go:97] Post "https://people.googleapis.com/v1/me": Destination unavailable or denied\n'
               'E1128 g3syslog.go:23] [Post "https://play.googleapis.com/log": Destination unavailable or denied]\n')
        self.assertEqual(signin.HOST.findall(log), ["people.googleapis.com", "play.googleapis.com"])

    def test_antigravity_tool_policy(self):
        from bench.agy_policy import decision
        for tool in ("run_command", "read_file", "write_file", "edit_file"):
            self.assertEqual(decision({"toolCall": {"name": tool, "args": {}}})["decision"], "allow", tool)
        for tool in ("search_web", "read_url_content", "browser_subagent", "invoke_subagent", "call_mcp_tool", None):
            self.assertEqual(decision({"toolCall": {"name": tool, "args": {}}})["decision"], "deny", tool)
        self.assertEqual(decision({})["decision"], "deny")

    def test_failures(self):
        self.assertIsNone(failure_kind('{"type":"result","subtype":"success"}\n', "", 0))
        self.assertEqual(failure_kind("", "Error: 503 overloaded", 1), "transient")
        self.assertEqual(failure_kind('{"type":"error","message":"model not found"}\n', "", 0), "configuration")
        self.assertEqual(failure_kind("", "segfault", 1), "harness")
        self.assertIsNone(failure_kind('{"type":"result","subtype":"error_max_turns"}\n', "", 1))
        events = json.dumps({"usage": {"a": 1}}) + "\nnot json\n" + json.dumps({"message": {"usage": {"b": 2}}})
        self.assertEqual(usage_records(events), [{"a": 1}, {"b": 2}])


class Secrets(unittest.TestCase):
    def test_secrets_are_taken_out_of_output_as_it_arrives(self):
        self.assertEqual(scrub(b"a KEY b", [b"KEY"], (), True), (b"a [REDACTED] b", b""))
        # The start of a secret waits for the rest of it.
        ready, waiting = scrub(b"a KE", [b"KEY"], (), False)
        self.assertEqual((ready, waiting), (b"a ", b"KE"))
        self.assertEqual(scrub(waiting + b"Y b", [b"KEY"], (), True), (b"[REDACTED] b", b""))
        # So does a token whose text isn't known, wherever a read cuts it.
        whole = b"p" * 200 + b" ya29." + b"a" * 100 + b" then 1//0" + b"b" * 40 + b" end"
        for cut in range(0, len(whole), 7):
            ready, waiting = scrub(whole[:cut], [], GOOGLE_TOKENS, False)
            more, rest = scrub(waiting + whole[cut:], [], GOOGLE_TOKENS, True)
            self.assertNotIn(b"ya29", ready, cut)
            self.assertEqual((ready + more, rest), (b"p" * 200 + b" [REDACTED] then [REDACTED] end", b""), cut)
        # What isn't a token goes through, and at once where nothing could be starting.
        self.assertEqual(scrub(b"http://example.com/1//x and ya29.short", [], GOOGLE_TOKENS, True)[0],
                         b"http://example.com/1//x and ya29.short")
        self.assertEqual(scrub(b"plain", [], (), False), (b"plain", b""))

    def test_a_command_s_output_is_scrubbed(self):
        code = "import sys; sys.stdout.write('key K3Y and token ya29.' + 'a' * 40 + ' done')"
        with tempfile.TemporaryDirectory() as directory:
            out, err = Path(directory) / "out", Path(directory) / "err"
            done = run_process([sys.executable, "-c", code], stdout=out, stderr=err, secrets=("K3Y",),
                               patterns=GOOGLE_TOKENS)
            self.assertEqual((done.returncode, out.read_bytes()), (0, b"key [REDACTED] and token [REDACTED] done"))


class Run(unittest.TestCase):
    def test_antigravity_signs_in_with_a_key_or_a_saved_sign_in(self):
        agy = Harness("agy", "m")
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ):
            saved = Path(directory) / "signin.tar"
            os.environ["GEMINI_API_KEY"] = "k"
            harness, (credentials, _, secrets) = credentials_for(agy, saved)
            self.assertEqual((harness.account, credentials, secrets), (False, {"GEMINI_API_KEY": "k"}, ("k",)))
            with self.assertRaisesRegex(BenchmarkError, "benchmark.py login"):
                credentials_for(agy, saved, account=True)
            del os.environ["GEMINI_API_KEY"]
            with self.assertRaisesRegex(BenchmarkError, "GEMINI_API_KEY, or an account's sign-in"):
                credentials_for(agy, saved)
            for other in (b"not an archive", archive_of({".gemini/antigravity-cli/installation_id": b"i"})):
                saved.write_bytes(other)
                with self.assertRaisesRegex(BenchmarkError, "isn't a sign-in"):
                    credentials_for(agy, saved)
            saved.write_bytes(archive_of({signin.AGY_TOKEN: b"x", ".gemini/antigravity-cli/installation_id": b"i"}))
            harness, access = credentials_for(agy, saved)
            self.assertEqual((harness.account, harness.model, access), (True, "m", ({}, saved, ())))
            # --account takes the sign-in over a key that is set.
            os.environ["GEMINI_API_KEY"] = "k"
            harness, (credentials, _, secrets) = credentials_for(agy, saved, account=True)
            self.assertEqual((harness.account, credentials, secrets), (True, {}, ()))
            with self.assertRaisesRegex(BenchmarkError, "agy harness"):
                credentials_for(Harness("claude", "m"), None, account=True)
            # The others sign in as before.
            os.environ["ANTHROPIC_API_KEY"] = "a"
            harness, (credentials, _, secrets) = credentials_for(Harness("claude", "m"))
            self.assertEqual((harness.account, sorted(credentials), "a" in secrets), (False, ["ANTHROPIC_API_KEY"], True))

    def test_names_and_times(self):
        self.assertEqual(bot_name("anthropic/claude-opus-5.5"), "claude-opus-5-5")
        self.assertEqual(len(bot_name("x" * 80)), 32)
        self.assertEqual(duration(4 * 3600), "4 hours")
        self.assertEqual(duration(3660), "1 hour 1 minute")
        self.assertEqual(duration(20), "0 minutes")

    def test_prompts_fill_in(self):
        fields = dict(hours="4 hours", remaining="1 hour", deadline="12:00", session=2, cpus=16, history=FIRST,
                      gpu="")
        for name in TRACKS:
            with self.subTest(track=name):
                track = tracks.load(name)
                prompt = task(track, sitting="", **fields)
                fix = FIX.format(deadline="12:00", check=" ".join(check_command(track)), output="error: x",
                                 without="")
                # A run without a GPU hears nothing of one.
                self.assertNotIn("GPU", prompt + fix)
                self.assertIn("it reports the host's.\n- Every tournament game", prompt)
                self.assertIn("submission/ directory added. Its output:", fix)
                table = STANDING.format(table="  #  bot", practice=track["prompt"]["practice"],
                                        caveat=track["prompt"]["caveat"])
                self.assertNotIn("{", prompt + fix + table)
                self.assertNotIn("sitting", prompt)
                # The opposition is one list with the line before it, and the check is the track's.
                self.assertIn("only result of this work.\n- The kit's bots/ directory holds", prompt)
                self.assertIn(f"`target/release/bitbath check submission --config {track['check_config']}`", prompt)
                self.assertIn(f"on a map like those of {track['check_config']}, on a seed", prompt)
        micro, islets = (task(tracks.load(name), sitting="", **fields) for name in ("micro", "islets"))
        self.assertIn("greedy is the best of them", micro)
        self.assertIn("Each of them won at least 38 of its 40 games against naval", islets)
        for word in ("greedy", "micro"):
            self.assertNotIn(word, islets)
        # Work that is spread over sittings is told so, as one more line of the list.
        split = task(tracks.load("micro"), sitting=sitting_note(3, 7200), **fields)
        self.assertIn("they exist.\n- The working time is spread over sittings", split)
        self.assertIn("This is sitting 3, and 2 hours of it is left.", split)
        self.assertIn("lost between sittings, and so is anything still running.\n- This container has", split)
        self.assertIn("lasts until the working time is used up", sitting_note(2, None))

    def test_practice_games_are_the_tracks(self):
        command = practice_command(tracks.load("islets"), 16)
        self.assertEqual(command[:4], ["target/release/bitbath", "tournament", "--bot", "mine=submission"])
        for part in ("naval=python bots/naval_bot.py", "forager=target/release/forager_bot", "configs/islets.toml",
                     "naval=1000"):
            self.assertIn(part, command)
        self.assertIn("greedy=python bots/greedy_bot.py", practice_command(tracks.load("micro"), 4))

    def test_entries_are_listed_with_their_status(self):
        self.assertEqual(status({"sealed": True}), "sealed")
        self.assertEqual(status({"sealed": False, "check": {"passed": False}}), "check failed")
        self.assertEqual(status({"sealed": False, "error": "x"}), "failed")
        paused = {"id": "e1", "track": "islets", "harness": "codex", "state": "paused", "sealed": False,
                  "conditions": {"hours": 20}, "started": "2026-11-22T03:09:08+00:00",
                  "rounds": [{"seconds": 7000}, {"seconds": 200}, {"seconds": 900, "fix": True}],
                  "sittings": [{"ended": "2026-11-22T05:10:00+00:00"}, {"ended": "2026-11-23T09:30:00+00:00"}]}
        self.assertEqual(summary(paused), ["e1", "islets", "codex", "paused", "2:00", "20:00", "18:00", "3", "2",
                                           "2026-11-23 09:30"])
        # An entry from before there were tracks is the first track's.
        old = {"id": "e0", "harness": "claude", "sealed": True, "conditions": {"hours": 1},
               "rounds": [{"seconds": 3600}], "finished": "2026-11-21T02:45:00+00:00"}
        self.assertEqual(summary(old), ["e0", "micro", "claude", "sealed", "1:00", "1:00", "-", "1", "1",
                                        "2026-11-21 02:45"])

    def test_a_sitting_is_long_enough_for_a_session(self):
        self.assertIsNone(sitting_seconds(None))
        self.assertEqual(sitting_seconds(2), 7200)
        with self.assertRaises(BenchmarkError):
            sitting_seconds(0.01)


class Gpu(unittest.TestCase):
    FOUND = {"pytorch": "2.15.0+cu130", "cuda": "13.0", "numpy": "2.4.1", "python": "3.11.2",
             "cards": [{"name": "NVIDIA GeForce RTX 3090", "memory_mb": 24576, "used_mb": 16100}]}

    def containers(self, **options):
        """The `docker run` arguments of a run's proxy, of its build
        container, and of the container its bot is checked in."""
        started = []
        with mock.patch.object(sandbox.shutil, "which", return_value="docker"):
            docker = Docker("bitbath-bench:islets", cpus=16, **options)
        with mock.patch.object(Docker, "call", return_value="12"), \
                mock.patch.object(Docker, "start", side_effect=lambda name, args, env=None: started.append(args)):
            docker.agent(hosts=["api.example.com"], environment={})
            docker.offline("check")
        return started

    def test_only_the_build_container_gets_the_gpu(self):
        proxy, agent, check = self.containers(gpu=True)
        self.assertEqual(agent[agent.index("--gpus") + 1], "all")
        self.assertEqual(agent[agent.index("--shm-size") + 1], "8g")
        # PyTorch starts a thread for every CPU of the host's in each process, so it is allowed more of them.
        self.assertIn("--pids-limit=4096", agent)
        self.assertIn("type=image,source=bitbath-train,destination=/opt/train,image-subpath=opt/train", agent)
        # Its image is still the track's, so a bot runs there on what it plays on.
        self.assertEqual(agent[-1], "bitbath-bench:islets")
        plain = self.containers()
        for args in (proxy, check, *plain):
            self.assertNotIn("--gpus", args)
            self.assertNotIn("--shm-size", args)
            self.assertIn("--pids-limit=512", args)
            self.assertFalse([arg for arg in args if "/opt/train" in arg])
        # The check is the tournament's, whether or not the run had a GPU. Only its container's name differs.
        self.assertEqual(check[:3] + check[4:], plain[2][:3] + plain[2][4:])
        self.assertEqual(check[-1], "bitbath-bench:islets")

    def test_a_gpu_run_needs_the_training_image(self):
        with mock.patch.object(sandbox.shutil, "which", return_value="docker"):
            docker = Docker("bitbath-bench:islets", gpu=True)
        with self.assertRaisesRegex(BenchmarkError, "Docker 28 or later"):
            docker.training("27.5.1")
        with mock.patch.object(Docker, "call", side_effect=BenchmarkError("no such image")), \
                self.assertRaisesRegex(BenchmarkError, "benchmark.py build --gpu"):
            docker.training("29.9.3")
        with mock.patch.object(Docker, "call", return_value="sha256:abc"):
            self.assertEqual(docker.training("29.9.3"), "sha256:abc")
        # The training image holds no kit, so it is built without a track's options.
        with mock.patch.object(cli.shutil, "which", return_value="docker"):
            for track, rev, image in (("islets", None, None), (None, "HEAD", None), (None, None, "mine")):
                with self.assertRaisesRegex(BenchmarkError, "holds no kit"):
                    cli.cmd_build(argparse.Namespace(gpu=True, track=track, rev=rev, image=image, build_arg=[]))
            with self.assertRaisesRegex(BenchmarkError, "needs --track"):
                cli.cmd_build(argparse.Namespace(gpu=False, track=None, rev=None, image=None, build_arg=[]))

    def test_the_gpu_is_checked_where_a_models_commands_run(self):
        class Fake:
            def __init__(self, *answers):
                self.answers, self.commands = list(answers), []

            def run(self, container, *command, timeout=120):
                self.commands.append(list(command))
                answer = self.answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer

        answer = "a warning from the driver\n" + json.dumps(self.FOUND)
        codex, claude = Harness("codex", "m"), Harness("claude", "m")
        docker = Fake(answer)
        self.assertEqual(gpu.probe(docker, "agent", codex, "rebuild"), self.FOUND)
        self.assertEqual(docker.commands, [["/opt/train/bin/python", "-c", gpu.PROBE]])
        # Claude runs a model's commands in its own sandbox, so the GPU is tried there as well.
        self.assertEqual(codex.sandboxed(["true"]), ["true"])
        docker = Fake(answer, answer)
        self.assertEqual(gpu.probe(docker, "agent", claude, "rebuild"), self.FOUND)
        self.assertEqual(docker.commands[1][0], "/opt/bench/claude-bwrap")
        self.assertEqual(docker.commands[1][-4:], ["--", *docker.commands[0]])
        rebuild = rebuild_command(types.SimpleNamespace(image="bitbath-bench:islets"), {"name": "islets"},
                                  {"kit_commit": "bd5d697fbc7d" + "0" * 28})
        self.assertEqual(rebuild, "python benchmark.py build --track islets --rev bd5d697fbc7d")
        with self.assertRaisesRegex(BenchmarkError, "build --track islets --rev bd5d697fbc7d"):
            gpu.probe(Fake(answer, BenchmarkError("Failed to initialize NVML")), "agent", claude, rebuild)
        self.assertTrue(rebuild_command(types.SimpleNamespace(image="mine:1"), {"name": "islets"},
                                        {"kit_commit": "bd5d697fbc7d"}).endswith(" --image mine:1"))
        # A card that PyTorch can't use ends the sitting before any model call.
        for failure in (BenchmarkError("PyTorch finds no GPU it can use"), "no answer here", ""):
            with self.assertRaisesRegex(BenchmarkError, "can't use the GPU in the run's container.*\n.*build --gpu"):
                gpu.probe(Fake(failure), "agent", codex, rebuild)

    def test_a_gpu_run_is_told_it_is_for_training_only(self):
        note = gpu.note(self.FOUND, Harness("codex", "m"))
        self.assertNotIn("{", note)
        # A model on Claude Code is also told what its sandbox keeps PyTorch from.
        self.assertNotIn("Unix sockets", note)
        self.assertEqual(gpu.note(self.FOUND, Harness("claude", "m")), note + gpu.SOCKETS_NOTE)
        self.assertIn("use them with `num_workers=0`", gpu.SOCKETS_NOTE)
        self.assertIn("a GPU to train with: NVIDIA GeForce RTX 3090, with 24 GB of memory. Other", note)
        self.assertIn("PyTorch 2.15.0+cu130 and NumPy 2.4.1 are installed for it in /opt/train", note)
        fields = dict(hours="8 hours", remaining="8 hours", deadline="12:00", session=1, cpus=16, history=FIRST)
        prompt = task(tracks.load("islets"), sitting="", gpu=note, **fields)
        self.assertIn("it reports the host's.\n- This container has a GPU to train with", prompt)
        self.assertIn("`python` itself has neither.\n- PyTorch and NumPy size their thread pools by the host's", prompt)
        self.assertIn("save checkpoints as you go.\n- The GPU and /opt/train are there for training only.", prompt)
        self.assertIn("it fails the one that counts.\n- Every tournament game", prompt)
        fix = FIX.format(deadline="12:00", check="check", output="error: x", without=gpu.FIX_NOTE)
        self.assertIn("directory added, and without the GPU or /opt/train, as in the tournament. Its output:", fix)
        # What is in use is the driver's figure, and is left out where its tool gave none.
        two = {**self.FOUND, "cards": self.FOUND["cards"] + [{"name": "Tesla T4", "memory_mb": 15360, "used_mb": None}]}
        self.assertEqual(gpu.cards(two, used=True), "NVIDIA GeForce RTX 3090, with 24 GB of memory (15.7 GB of it in use)"
                                                    " and Tesla T4, with 15 GB of memory")
        self.assertEqual(gpu.cards(two), "NVIDIA GeForce RTX 3090, with 24 GB of memory and Tesla T4, with 15 GB of memory")

    def test_claudes_sandbox_is_handed_the_containers_gpu(self):
        given = ["--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--proc", "/proc", "--", "sh", "-c", "--dev x"]
        plain = ["--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--bind", "/proc", "/proc", "--",
                 "sh", "-c", "--dev x"]
        # A container without a GPU has none of its devices, and the sandbox is as it was.
        self.assertEqual(bwrap.nested_arguments(given, []), plain)
        # With one it gets the card's devices, and a /proc of its own, which CUDA needs.
        with_gpu = plain[:5] + ["--dev-bind-try", "/dev/dxg", "/dev/dxg", "--dev-bind-try", "/dev/nvidia0",
                                "/dev/nvidia0", "--unshare-pid", "--proc", "/proc"] + plain[9:]
        self.assertEqual(bwrap.nested_arguments(given, ["dxg", "nvidia0"]), with_gpu)
        # Claude asks for the container's /proc itself, in a sandbox inside a container. Other binds stay.
        nested = [*given[:6], "--bind", "/workspace", "/workspace", "--bind", "/proc", "/proc", *given[8:]]
        self.assertEqual(bwrap.nested_arguments(nested, []), nested)
        self.assertEqual(bwrap.nested_arguments(nested, ["dxg", "nvidia0"]),
                         with_gpu[:12] + ["--bind", "/workspace", "/workspace"] + with_gpu[12:])
        with tempfile.TemporaryDirectory() as directory:
            for name in ("null", "dxg", "nvidia0", "nvidiactl", "tty", "shm"):
                (Path(directory) / name).touch()
            self.assertEqual(bwrap.gpu_devices(directory), ["dxg", "nvidia0", "nvidiactl"])
            self.assertEqual(bwrap.gpu_devices(str(Path(directory) / "none")), [])
        with self.assertRaises(ValueError):
            bwrap.nested_arguments(["--args", "3"], [])


class History(unittest.TestCase):
    def test_contents_hash_ignores_order(self):
        one = archive_of({"a.py": b"1", "b.py": b"2"})
        self.assertEqual(contents_hash(one), contents_hash(archive_of({"b.py": b"2", "a.py": b"1"})))
        self.assertNotEqual(contents_hash(one), contents_hash(archive_of({"a.py": b"1", "b.py": b"3"})))

    def test_a_new_session_hears_what_the_last_one_did(self):
        self.assertEqual(history([], "h0", ""), FIRST)
        idle = {"seconds": 95, "stop": None, "contents_sha256": "h0"}
        text = history([idle], "h0", "TABLE")
        self.assertIn("one session so far, which used 2 minutes.", text)
        self.assertIn("ended itself after 2 minutes", text)
        self.assertIn("exactly as it found it", text)
        self.assertTrue(text.endswith("TABLE"))
        busy = {"seconds": 3600, "stop": "timeout", "contents_sha256": "h1"}
        text = history([idle, busy], "h0", "TABLE")
        self.assertIn("2 sessions so far, which used 1 hour 2 minutes", text)
        self.assertNotIn("ended itself", text)
        self.assertNotIn("as it found it", text)

    def test_a_run_ends_when_sessions_stop_working(self):
        quick = {"seconds": 9, "stop": None, "contents_sha256": "h1"}
        work = {"seconds": 2876, "stop": None, "contents_sha256": "h1"}
        self.assertFalse(idle([work, quick, quick], "h0"))
        self.assertTrue(idle([work, quick, quick, quick], "h0"))
        self.assertTrue(idle([dict(quick, contents_sha256="h0")] * 3, "h0"))
        # A session that changed the bot, ran long, or was cut off isn't idle.
        self.assertFalse(idle([work, quick, quick, dict(quick, contents_sha256="h2")], "h0"))
        self.assertFalse(idle([work, quick, quick, dict(quick, seconds=600)], "h0"))
        self.assertFalse(idle([work, quick, quick, dict(quick, stop="timeout")], "h0"))


if __name__ == "__main__":
    unittest.main()
