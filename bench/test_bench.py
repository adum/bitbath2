"""Tests for the parts of the benchmark tools that need no Docker.

    python -m unittest bench.test_bench
"""

import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import argparse
import types

from bench import arena, bwrap, cli, gpu, guests, host, kit, sandbox, signin, tracks, uploads
from bench.arena import chosen_names, clear_seasons, other_seasons, reference_files, sealed_entries
from bench.harnesses import (AGY_ACCOUNT_HOSTS, CLAUDE_PLAN_ERRORS, GOOGLE_TOKENS, Harness, activity, answered,
                             error_message, failure_kind, load_keys, plan_told, usage_records)
from bench.process import Result, run_process, scrub
from bench.run import (FIRST, FIX, STANDING, bot_name, check_command, check_seconds, contents_hash, credentials_for,
                       duration, forget_plan, history, idle, plan_line, practice_command, practice_jobs,
                       rebuild_command, run_name, same_model, session, signin_note, sitting_note, sitting_seconds,
                       standing, status, summary, task)
from bench.sandbox import BenchmarkError, Docker, TimedOut, archive_of, check_archive, extract_archive

# Each track's practice bots, which are in its kit, and the reference bots it holds back.
TRACKS = {
    "micro": (["greedy", "raider", "random", "rush", "turtle", "volley"], ["bastion", "smart", "solid", "vanguard"]),
    "islets": (["forager", "naval", "supply"], ["armada", "breakwater", "brigantine", "trident"]),
    "islets-minute": (["forager", "naval", "supply"], ["armada", "breakwater", "brigantine", "trident"]),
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

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_a_kit_tells_no_held_back_bot_and_no_tournament_seed(self):
        for name in TRACKS:
            with self.subTest(track=name):
                track = tracks.load(name)
                files = kit.working_files(name)
                # The kit as the files here make it: what kit.txt lists, and the track's own README and placeholder.
                self.assertTrue({"README.md", "SPEC.md", "submission/bot.toml", "submission/bitbath.py"} <= set(files))
                self.assertEqual(files["README.md"], (kit.ROOT / track["overlay"] / "README.md").read_bytes())
                self.assertFalse([path for path in files if path.startswith(("bench/", "entries/", "guests/", "arena/"))])
                # If this fails, reword the file, or keep what it says in a file that isn't in the kit.
                self.assertEqual(kit.tells(files, track), [])
        # A held-back bot's name counts as a word in any spelling a file gives it,
        # and a tournament seed as a number on a line about seeds.
        told = kit.tells({
            "notes.md": b"Trident 2004, and the armada's order.\nThe maps are seeds 1001 to 1020.\n",
            "runner/x.rs": b'run("python bots/brigantine_bot.py")\n',
            "play.sh": b"bitbath tournament --seeds 1005,1007\n",
            "fine.md": b"Tridents aside, 1020 games were played.\nThey were on seeds 1-10 and 301-340.\n"
                       b"The naval bot's seed 12 game cost 1,010 bread.\n",
            "data.bin": b"\xff\xfe trident",
        }, tracks.load("islets"))
        held_back, seed = "a bot the track holds back", "a seed of the track's tournament"
        self.assertEqual(told, [("notes.md", f"names armada, {held_back}"), ("notes.md", f"names trident, {held_back}"),
                                ("notes.md", f"has 1001, {seed}"), ("play.sh", f"has 1005, {seed}"),
                                ("runner/x.rs", f"names brigantine, {held_back}")])
        self.assertEqual(kit.seeds_of("3,7,20-22"), {3, 7, 20, 21, 22})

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


def guest_options(name, source, **given):
    """The options of `guest add`, with the check in a container left out."""
    options = dict(name=name, source=str(source), track="islets", rev=None, as_is=False, run_command=None,
                   build_command=None, by=None, how=None, no_check=True, image=None)
    return argparse.Namespace(**{**options, **given})


def files_of(archive):
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return {member.name: tar.extractfile(member).read() for member in tar}


class Guests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_a_guest_is_a_bot_as_it_was_committed(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()) as said, \
                mock.patch.object(guests, "GUESTS", Path(directory) / "guests"):
            repository = Path(directory) / "elsewhere" / "otter"
            (repository / "bot" / "src").mkdir(parents=True)
            git = lambda *args: subprocess.run(["git", "-C", str(repository), *args], check=True,
                                               capture_output=True).stdout.decode().strip()
            git("init", "--quiet")
            for setting in ("user.name=t", "user.email=t@example.com", "core.autocrlf=true", "commit.gpgsign=false"):
                git("config", *setting.split("="))
            (repository / "README.md").write_bytes(b"not the bot\n")
            (repository / "bot" / "bot.toml").write_bytes(b'run = "target/release/otter"\nbuild = "cargo build"\n')
            (repository / "bot" / "Cargo.toml").write_bytes(b'[package]\nname = "otter"\n')
            # On disk as a Windows checkout has it. Git stores it with Unix line endings.
            (repository / "bot" / "src" / "main.rs").write_bytes(b"fn main() {}\r\n")
            git("add", ".")
            git("commit", "--quiet", "-m", "first version")
            first = git("rev-parse", "HEAD")
            # Later work that isn't committed, and what a build leaves, stay out.
            (repository / "bot" / "src" / "main.rs").write_bytes(b"fn main() { later }\n")
            (repository / "bot" / "target").mkdir()
            (repository / "bot" / "target" / "otter").write_bytes(b"built")
            kept = guests.add(guest_options("otter-1", repository / "bot", by="adum", how="search"))
            record = json.loads((kept / "guest.json").read_text(encoding="utf-8"))
            self.assertEqual(record["source"], f"otter@{first[:12]}:bot")
            self.assertEqual((record["origin"]["commit"], record["origin"]["subject"], record["origin"]["directory"]),
                             (first, "first version", "bot"))
            self.assertEqual((record["by"], record["how"], record["track"], record["check"]),
                             ("adum", "search", "islets", None))
            self.assertIn("changes that aren't committed", said.getvalue())
            files = files_of((kept / "submission.tar").read_bytes())
            self.assertEqual(sorted(files), ["Cargo.toml", "bot.toml", "src/main.rs"])
            self.assertEqual(files["src/main.rs"], b"fn main() {}\n")
            self.assertEqual((kept / "submission" / "src" / "main.rs").read_bytes(), b"fn main() {}\n")
            # A crate is made a workspace of its own, which it has to be under the arena's /workspace.
            self.assertEqual(files["Cargo.toml"], b'[package]\nname = "otter"\n\n[workspace]\n')
            self.assertEqual(len(record["changes"]), 1)
            # The arena takes what was kept, and checks that it still is what was added.
            bot = guests.bots(["otter-1"], "islets")["otter-1"]
            self.assertEqual((bot["kind"], bot["source"], files_of(bot["archive"])), ("guest", record["source"], files))
            with self.assertRaisesRegex(BenchmarkError, "for the islets track"):
                guests.bots(["otter-1"], "micro")
            for unknown in ("otter-2", "../otter-1"):
                with self.assertRaisesRegex(BenchmarkError, "no guest of that name.*The guests: otter-1"):
                    guests.bots([unknown], "islets")
            with self.assertRaisesRegex(BenchmarkError, "given twice"):
                guests.bots(["otter-1", "otter-1"], "islets")

            # A name means one version. The next one is added under its own.
            git("commit", "--quiet", "-am", "second version")
            with self.assertRaisesRegex(BenchmarkError, f"named 'otter-1', from otter@{first[:12]}:bot.*name of its own"):
                guests.add(guest_options("otter-1", repository / "bot"))
            self.assertEqual(guests.add(guest_options("otter-1", repository / "bot", rev=first)), kept)
            self.assertIn("already a guest", said.getvalue())
            later = guests.add(guest_options("otter-2", repository / "bot"))
            self.assertEqual(files_of((later / "submission.tar").read_bytes())["src/main.rs"], b"fn main() { later }\n")
            self.assertEqual(sorted(guests.records()), ["otter-1", "otter-2"])
            guests.listing(None)
            self.assertIn(f"otter-1  islets  otter@{first[:12]}:bot", said.getvalue())
            with self.assertRaisesRegex(BenchmarkError, "has no commit 'nowhere'"):
                guests.add(guest_options("otter-3", repository / "bot", rev="nowhere"))
            # A directory that the commit has nothing in isn't a bot there.
            (repository / "new").mkdir()
            (repository / "new" / "bot.toml").write_bytes(b'run = "new"\n')
            with self.assertRaisesRegex(BenchmarkError, "has no files in new/.*--as-is"):
                guests.add(guest_options("otter-3", repository / "new"))
            self.assertEqual(sorted(files_of((guests.add(guest_options("otter-3", repository / "new", as_is=True))
                                              / "submission.tar").read_bytes())), ["bot.toml"])
            # What was added is what plays.
            (kept / "submission.tar").write_bytes(archive_of({"bot.toml": b'run = "other"\n'}))
            with self.assertRaisesRegex(BenchmarkError, "isn't the file that was added"):
                guests.bots(["otter-1"], "islets")

    def test_a_guest_from_a_folder(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(guests, "GUESTS", Path(directory) / "not there yet" / "guests"):
            folder = Path(directory) / "built"
            (folder / "data").mkdir(parents=True)
            (folder / ".git").mkdir()
            (folder / ".git" / "config").write_bytes(b"not the bot's")
            (folder / "bot").write_bytes(b"\x7fELF")
            (folder / "data" / "weights.bin").write_bytes(b"\0" * 64)
            with self.assertRaisesRegex(BenchmarkError, "has no bot.toml.*--run"):
                guests.add(guest_options("built", folder, as_is=True))
            with self.assertRaisesRegex(BenchmarkError, "--build goes with --run"):
                guests.add(guest_options("built", folder, as_is=True, build_command="make"))
            kept = guests.add(guest_options("built", folder, as_is=True,
                                            run_command='./bot --weights "data/weights.bin"'))
            files = files_of((kept / "submission.tar").read_bytes())
            self.assertEqual(sorted(files), ["bot", "bot.toml", "data/weights.bin"])
            self.assertEqual(files["bot.toml"], b'run = "./bot --weights \\"data/weights.bin\\""\n')
            record = json.loads((kept / "guest.json").read_text(encoding="utf-8"))
            self.assertEqual((record["source"], record["origin"], record["files"], record["bytes"]),
                             ("built, a folder", {"folder": str(folder.resolve())}, 3, 68 + len(files["bot.toml"])))
            # Nothing is left of an add that fails, and a name that isn't a guest's is in nobody's way.
            self.assertEqual(sorted(path.name for path in guests.GUESTS.iterdir()), ["built"])
            for name in ("two words", "x" * 33, "naval", ""):
                with self.assertRaises(BenchmarkError, msg=name):
                    guests.add(guest_options(name, folder, as_is=True, run_command="./bot"))
            with self.assertRaisesRegex(BenchmarkError, "isn't a directory"):
                guests.add(guest_options("other", folder / "bot", as_is=True))
            with self.assertRaisesRegex(BenchmarkError, "--rev names a commit"):
                guests.add(guest_options("other", folder, as_is=True, rev="HEAD"))
            with mock.patch.object(guests, "MAX_BYTES", 60), self.assertRaisesRegex(BenchmarkError, "may hold"):
                guests.add(guest_options("other", folder, as_is=True, run_command="./bot"))
            (guests.GUESTS / "other").mkdir()
            with self.assertRaisesRegex(BenchmarkError, "is in the way"):
                guests.add(guest_options("other", folder, as_is=True, run_command="./bot"))

    def test_the_command_line_takes_a_guest(self):
        # What `guest add` and `arena --guest` hand on is what the code behind them reads.
        command = ["benchmark.py", "guest", "add", "otter-1", "elsewhere/otter", "--track", "islets", "--rev", "abc",
                   "--run", "./bot", "--build", "make", "--by", "adum", "--how", "search"]
        with mock.patch.object(sys, "argv", command), mock.patch.object(guests, "add") as add:
            cli.main()
        self.assertEqual(vars(add.call_args.args[0]) | {"run": None},
                         vars(guest_options("otter-1", "elsewhere/otter", rev="abc", run_command="./bot",
                                            build_command="make", by="adum", how="search", no_check=False))
                         | {"command": "guest", "action": "add", "run": None})
        with mock.patch.object(sys, "argv", ["benchmark.py", "guest", "list"]), mock.patch.object(guests, "listing") as listing:
            cli.main()
        self.assertEqual(listing.call_count, 1)
        command = ["benchmark.py", "arena", "--track", "islets", "--guest", "otter-1", "--guest", "otter-2"]
        with mock.patch.object(sys, "argv", command), mock.patch.object(arena, "arena") as play:
            cli.main()
        self.assertEqual(play.call_args.args[0].guest, ["otter-1", "otter-2"])
        with mock.patch.object(sys, "argv", command[:4]), mock.patch.object(arena, "arena") as play:
            cli.main()
        self.assertEqual(play.call_args.args[0].guest, [])

    def test_a_guests_commands_and_crate(self):
        self.assertEqual(guests.manifest("python bot.py"), b'run = "python bot.py"\n')
        self.assertEqual(guests.manifest('a "b" c\\d', "make"), b'run = "a \\"b\\" c\\\\d"\nbuild = "make"\n')
        for command in ("", "  ", "one\ntwo"):
            with self.assertRaises(BenchmarkError, msg=command):
                guests.manifest(command)
        for cargo in (b'[package]\nname = "a"\n\n[workspace]\n', b"[workspace.package]\nedition = '2021'\n",
                      b" [workspace]\nmembers = []\n"):
            files = {"Cargo.toml": cargo}
            self.assertFalse(guests.own_workspace(files), cargo)
            self.assertEqual(files["Cargo.toml"], cargo)
        files = {"Cargo.toml": b'[package]\nname = "a"  # not a [workspace]\n\n\n'}
        self.assertTrue(guests.own_workspace(files))
        self.assertEqual(files["Cargo.toml"], b'[package]\nname = "a"  # not a [workspace]\n\n[workspace]\n')
        self.assertFalse(guests.own_workspace({"bot.py": b""}))

    def test_a_guest_that_fails_its_check_isnt_added(self):
        image = {"id": "sha256:image", "kit_commit": "c" * 40}
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(guests, "GUESTS", Path(directory) / "guests"), \
                mock.patch.object(sandbox.shutil, "which", return_value="docker"), \
                mock.patch.object(Docker, "preflight", return_value=image), mock.patch.object(Docker, "close"):
            folder = Path(directory) / "bot"
            folder.mkdir()
            (folder / "bot.toml").write_bytes(b'run = "python bot.py"\n')
            with mock.patch.object(guests, "check", return_value=(False, "error: it crashed in round 3")), \
                    self.assertRaisesRegex(BenchmarkError, "fails the check, so it wasn't added(.|\n)*crashed in round 3"):
                guests.add(guest_options("broken", folder, as_is=True, no_check=False))
            self.assertEqual(list((Path(directory) / "guests").iterdir()), [])
            with mock.patch.object(guests, "check", return_value=(True, "")) as check:
                kept = guests.add(guest_options("sound", folder, as_is=True, no_check=False, image="mine:1"))
            # It is checked in the track's image, as the bot that was added.
            docker, archive, _, track = check.call_args.args
            self.assertEqual((docker.image, files_of(archive), track["name"]),
                             ("mine:1", {"bot.toml": b'run = "python bot.py"\n'}, "islets"))
            self.assertEqual(json.loads((kept / "guest.json").read_text(encoding="utf-8"))["check"],
                             {"passed": True, "image": "sha256:image", "kit_commit": "c" * 40})


class FakeArena:
    """The arena's container and the commands it runs there, as far as the
    arena's own code goes. It keeps what is put into it, its tournament
    plays two seeds and gives every game to player 1, and its ratings count
    the games."""

    def __init__(self):
        self.files, self.tournaments, self.failing, self.refreshed, self.minutes = {}, [], set(), 0, 0
        self.seeds, self.by_hand = [], 0
        # The image's kit, and the files of it that a reference bot has beside its own.
        self.kit, self.commit, self.kit_files = "kit", "c" * 40, {}

    def now(self):
        """The time, which is a minute later each time it is asked."""
        self.minutes += 1
        return f"2026-01-01T{self.minutes // 60:02d}:{self.minutes % 60:02d}:00+00:00"

    def docker(self, image, *, cpus, memory):
        self.files = {}
        return self

    def preflight(self, track):
        return {"id": "sha256:image", "track": track, "kit_commit": self.commit, "kit_sha256": self.kit}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def offline(self, label, **_):
        return "arena"

    def run(self, container, *command, **_):
        if command[1:2] == ("check",) and Path(command[2]).name in self.failing:
            raise BenchmarkError("it crashed")
        return ""

    def put(self, container, archive, destination, **_):
        self.files[destination] = files_of(archive)

    def stream(self, container, command, log, *, timeout):
        options = lambda name: [command[i + 1] for i, word in enumerate(command) if word == name]
        if command[1] == "tournament":
            (out,), names = options("--out"), [bot.split("=")[0] for bot in options("--bot")]
            results = self.files.setdefault(out, {})
            games = [json.loads(line) for line in results.get("games.jsonl", b"").decode().splitlines()]
            played = {(game["seed"], game["p1"], game["p2"]) for game in games}
            new = [(seed, a, b) for seed in (1, 2) for a in names for b in names
                   if a != b and (seed, a, b) not in played]
            for seed, a, b in new:
                replay = f"games/islets-seed{seed}-{a}-vs-{b}/replay.bbr"
                games.append({"config": "islets", "seed": seed, "p1": a, "p2": b, "winner": 1, "replay": replay})
                results[replay] = b"replay"
            results["games.jsonl"] = "".join(json.dumps(game) + "\n" for game in games).encode()
            self.tournaments.append((out, names, len(new)))
            self.seeds.append(options("--seeds")[0])
        else:
            (directory, name), (target,) = command[2].rsplit("/", 1), options("--json")
            games = [json.loads(line) for line in self.files[directory][name].decode().splitlines()]
            rows = [{"bot": bot, "wins": sum(game["p1"] == bot for game in games)}
                    for bot in sorted({game[side] for game in games for side in ("p1", "p2")})]
            self.files[target.rsplit("/", 1)[0]]["ratings.json"] = json.dumps({"games": len(games),
                                                                               "ratings": rows}).encode()
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("a table\n", encoding="utf-8")

    def download(self, container, source, destination):
        for name, content in self.files.get(source, {}).items():
            if Path(name).name in ("games.jsonl", "ratings.json", "replay.bbr"):
                path = Path(destination).joinpath(*name.split("/"))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)

    def refresh(self, root):
        self.refreshed += 1

    def refresh_players(self, root):
        """Both model tables follow the bots' ratings."""
        self.by_hand += 1


class GuestsInTheArena(unittest.TestCase):
    def play(self, world, home, **options):
        """One arena run in the season s1 under `home`, with naval and
        forager as the track's reference bots. Returns what it printed."""
        args = dict(track="islets", season="s1", entry=[], name=[], guest=[], keep_seasons=True, no_references=False,
                    allow_other_kits=False, new_kit=False, jobs=1, hours=1, cpus=2, memory="1g", image=None,
                    guest_seeds=None)
        references = lambda settings, commit: {
            name: {"kind": "reference", "source": f"bots/{name}_bot.py",
                   "archive": archive_of({"bot.toml": f'run = "{name}"\n'.encode(), **world.kit_files})}
            for name in ("naval", "forager")}
        with mock.patch.multiple(arena, Docker=world.docker, stream=world.stream, download=world.download,
                                 committed=lambda commit, path: b"", reference_bots=references, now=world.now,
                                 refresh_leaderboard=world.refresh, refresh_players=world.refresh_players, SEASONS=home / "arena",
                                 ENTRIES=home / "entries"), \
                mock.patch.object(guests, "GUESTS", home / "guests"), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            arena.arena(argparse.Namespace(**{**args, **options}))
        return said.getvalue()

    def test_guests_can_play_fewer_seeds_than_the_season(self):
        world = FakeArena()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.add(home, "visitor")
            said = self.play(world, home, guest=["visitor"], guest_seeds=3)
        # The season's own bots play every seed of the track, and the guests the first three.
        self.assertEqual(world.seeds, ["1001-1020", "1001,1002,1003"])
        self.assertIn("They play on the first 3 seeds of each map size.", said)
        self.assertEqual(arena.first_seeds("7, 2-3,3", 2), "7,2")
        self.assertEqual(arena.first_seeds("1-2", 5), "1,2")

    def add(self, home, name, **options):
        folder = home / "elsewhere" / name
        folder.mkdir(parents=True)
        (folder / "bot.toml").write_bytes(f'run = "{name}"\n'.encode())
        with mock.patch.object(guests, "GUESTS", home / "guests"), contextlib.redirect_stdout(io.StringIO()):
            guests.add(guest_options(name, folder, as_is=True, **options))

    def test_guests_play_a_season_and_leave_its_own_results_as_they_are(self):
        world = FakeArena()
        lines = lambda path: [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            season, with_guests = home / "arena" / "s1", home / "arena" / "s1" / "guests"
            own = lambda: {name: (season / name).read_bytes() for name in ("games.jsonl", "ratings.json")}
            dated = lambda: json.loads((season / "arena.json").read_text(encoding="utf-8"))["updated"]
            self.play(world, home)
            before, date = own(), dated()
            self.assertEqual((len(lines(season / "games.jsonl")), with_guests.exists()), (4, False))

            # A guest's games are a second tournament, which starts from the season's games.
            self.add(home, "visitor")
            said = self.play(world, home, guest=["visitor"])
            self.assertEqual(world.tournaments[-2:], [("/workspace/arena/out", ["naval", "forager"], 0),
                                                      ("/workspace/arena/guests", ["naval", "forager", "visitor"], 8)])
            self.assertEqual(own(), before)
            self.assertEqual(sorted(json.loads((season / "arena.json").read_text(encoding="utf-8"))["bots"]),
                             ["forager", "naval"])
            self.assertFalse((season / "games" / "islets-seed1-visitor-vs-naval").exists())
            self.assertTrue((with_guests / "games" / "islets-seed1-visitor-vs-naval" / "replay.bbr").is_file())
            self.assertEqual(len(lines(with_guests / "games.jsonl")), 12)
            self.assertEqual(json.loads((with_guests / "ratings.json").read_text(encoding="utf-8"))["games"], 12)
            record = json.loads((with_guests / "guests.json").read_text(encoding="utf-8"))
            self.assertEqual({name: (bot["kind"], bot["source"]) for name, bot in record["bots"].items()},
                             {"visitor": ("guest", "visitor, a folder")})
            self.assertIn("Now the guests: visitor.", said)
            self.assertIn("  guest visitor: visitor, a folder", said)

            # A second guest plays the season's bots and the first guest, and no game is played twice.
            self.add(home, "visitor-2")
            self.play(world, home, guest=["visitor", "visitor-2"])
            self.assertEqual(world.tournaments[-1], ("/workspace/arena/guests",
                                                     ["naval", "forager", "visitor", "visitor-2"], 12))
            # A guest that isn't named keeps its games, and plays no new ones.
            self.play(world, home, guest=["visitor-2"])
            self.assertEqual(world.tournaments[-1], ("/workspace/arena/guests", ["naval", "forager", "visitor-2"], 0))
            self.assertEqual(len(lines(with_guests / "games.jsonl")), 24)
            self.assertEqual(json.loads((with_guests / "ratings.json").read_text(encoding="utf-8"))["games"], 24)
            # The record of who the guests are isn't what the games hang on.
            (with_guests / "guests.json").unlink()
            kept = arena.games_with_guests(season, json.loads((season / "arena.json").read_text(encoding="utf-8")))
            self.assertEqual(len(kept.splitlines()), 24)
            self.assertEqual(kept[:len(before["games.jsonl"])], before["games.jsonl"])

            # An arena without guests leaves theirs alone, and the season's own are still as they were.
            guests_before = (with_guests / "games.jsonl").read_bytes()
            self.play(world, home)
            self.assertEqual(world.tournaments[-1], ("/workspace/arena/out", ["naval", "forager"], 0))
            self.assertEqual(((with_guests / "games.jsonl").read_bytes(), own()), (guests_before, before))
            self.assertEqual((world.refreshed, world.by_hand), (5, 5))

            # A season's date is that of its own last game, and the homepage shows it with the
            # standings. None of those runs played one, and a run that does moves the date.
            self.assertEqual(dated(), date)
            games = season / "games.jsonl"
            games.write_bytes(b"".join(games.read_bytes().splitlines(keepends=True)[:-1]))
            self.play(world, home)
            self.assertEqual(world.tournaments[-1], ("/workspace/arena/out", ["naval", "forager"], 1))
            self.assertGreater(dated(), date)

    def test_a_guest_that_fails_its_check_sits_out(self):
        world = FakeArena()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            for name in ("sound", "broken"):
                self.add(home, name)
            world.failing = {"broken"}
            said = self.play(world, home, guest=["sound", "broken"])
            self.assertIn("broken fails its check and sits this tournament out", said)
            self.assertEqual(world.tournaments[-1], ("/workspace/arena/guests", ["naval", "forager", "sound"], 8))
            season = home / "arena" / "s1"
            record = json.loads((season / "guests" / "guests.json").read_text(encoding="utf-8"))
            self.assertEqual((sorted(record["bots"]), record["failed_checks"]), (["sound"], {"broken": "it crashed"}))
            self.assertEqual(json.loads((season / "arena.json").read_text(encoding="utf-8"))["failed_checks"], {})
            # With no guest left to play, there is no second tournament.
            self.play(world, home, guest=["broken"])
            self.assertEqual(world.tournaments[-1][0], "/workspace/arena/out")
            with self.assertRaisesRegex(BenchmarkError, "no guest of that name"):
                self.play(world, home, guest=["nobody"])

    def seal(self, home, contents):
        """A sealed entry e1, named model, built from the first kit."""
        folder = home / "entries" / "e1"
        folder.mkdir(parents=True, exist_ok=True)
        archive = archive_of({"bot.toml": contents})
        (folder / "submission.tar").write_bytes(archive)
        record = {"id": "e1", "name": "model", "track": "islets", "sealed": True, "image": {"kit_sha256": "kit"},
                  "submission_sha256": hashlib.sha256(archive).hexdigest()}
        (folder / "entry.json").write_text(json.dumps(record), encoding="utf-8")

    def test_a_season_goes_on_with_another_kit_only_when_told_to(self):
        world = FakeArena()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            season = home / "arena" / "s1"
            state = lambda: json.loads((season / "arena.json").read_text(encoding="utf-8"))
            self.seal(home, b'run = "model"\n')
            self.play(world, home)
            first, games = state(), (season / "games.jsonl").read_bytes()
            self.assertEqual(len(games.splitlines()), 12)
            # The image is built again from a later commit: another kit, and
            # the reference bots have that kit's file beside their own.
            world.kit, world.commit, world.kit_files = "kit 2", "d" * 40, {"bitbath.py": b"the kit's"}
            with self.assertRaisesRegex(BenchmarkError, "played with another kit: .* --new-kit"):
                self.play(world, home, allow_other_kits=True)
            # The entry is of the first kit, so it plays on as any entry of another kit does.
            with self.assertRaisesRegex(BenchmarkError, "--allow-other-kits"):
                self.play(world, home, new_kit=True)
            self.assertEqual(state(), first)
            said = self.play(world, home, new_kit=True, allow_other_kits=True)
            self.assertIn("Season 's1' goes on with the image's kit, of commit dddddddddddd. Its 12 games so far "
                          "were played with the kit of commit cccccccccccc, and stay.", said)
            moved = state()
            self.assertEqual((moved["kit_sha256"], moved["kit_commit"]), ("kit 2", "d" * 40))
            (earlier,) = moved["earlier_kits"]
            self.assertEqual({key: earlier[key] for key in ("kit_sha256", "kit_commit", "image", "games")},
                             {"kit_sha256": "kit", "kit_commit": "c" * 40, "image": "sha256:image", "games": 12})
            # Its reference bots are the new kit's, and its entry is the bot it was.
            for name in ("naval", "forager"):
                self.assertNotEqual(moved["bots"][name]["sha256"], first["bots"][name]["sha256"])
            self.assertEqual(moved["bots"]["model"], first["bots"]["model"])
            # No game is played again, so the season's date stays that of its last game.
            self.assertEqual((season / "games.jsonl").read_bytes(), games)
            self.assertEqual(world.tournaments[-1][2], 0)
            self.assertEqual(moved["updated"], first["updated"])
            # From then on that is the season's kit: it needs no option, and notes nothing more.
            self.assertNotIn("goes on with the image's kit", self.play(world, home, allow_other_kits=True))
            self.assertEqual(state()["earlier_kits"], [earlier])
            self.assertNotIn("goes on with the image's kit", self.play(world, home, new_kit=True, allow_other_kits=True))
            self.assertEqual(state()["earlier_kits"], [earlier])

    def test_a_season_that_takes_another_kit_keeps_its_entries_as_they_were(self):
        world = FakeArena()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.seal(home, b'run = "model"\n')
            self.play(world, home)
            world.kit, world.kit_files = "kit 2", {"bitbath.py": b"the kit's"}
            # Only a reference bot changes with the kit. An entry's name still means the bot it was sealed as.
            self.seal(home, b'run = "another model"\n')
            with self.assertRaisesRegex(BenchmarkError, "'model' isn't the bot that season 's1' has games for"):
                self.play(world, home, new_kit=True, allow_other_kits=True)
            self.assertNotIn("earlier_kits", json.loads((home / "arena" / "s1" / "arena.json").read_text("utf-8")))

    def test_a_name_means_one_bot_in_a_season(self):
        guest = lambda sha: {"kind": "guest", "sha256": sha}
        state, guest_state = {"bots": {"naval": {}, "model": {}}}, {"bots": {"visitor": guest("a")}}
        arena.admit({"naval": {}}, {"visitor": guest("a"), "newcomer": guest("b")}, state, guest_state)
        with self.assertRaisesRegex(BenchmarkError, "under a name of its own"):
            arena.admit({"naval": {}}, {"visitor": guest("changed")}, state, guest_state)
        # A name the season has games under is taken, whether or not that bot plays this time.
        for taken in ("naval", "model"):
            with self.assertRaisesRegex(BenchmarkError, "one of the season's bots"):
                arena.admit({"naval": {}}, {taken: guest("c")}, state, guest_state)
        with self.assertRaisesRegex(BenchmarkError, "a guest's games under 'visitor'"):
            arena.admit({"naval": {}, "visitor": {}}, {}, state, guest_state)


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

    def test_codex_reports_an_error_as_its_code_or_as_a_sentence(self):
        def failed(message):
            """A Codex session that ended on this error, as `codex exec --json` prints it."""
            return "".join(json.dumps(event) + "\n" for event in (
                {"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
                {"type": "error", "message": message}, {"type": "turn.failed", "error": {"message": message}}))

        # A model the account isn't offered. Codex 0.162 passed on the provider's answer whole,
        # and 0.177 gives its sentence alone: both are the run's to stop on, not to seal on.
        sentence = "The 'gpt-6-3-astra' model is not supported when using Codex with a ChatGPT account."
        coded = json.dumps({"type": "error", "status": 400, "error": {
            "type": "invalid_request_error", "message": sentence, "code": "model_not_found",
            "subreason": "model_not_in_accessible_catalog"}})
        for message in (coded, sentence):
            self.assertEqual((failure_kind(failed(message), "", 1), error_message(failed(message))),
                             ("configuration", sentence))
        # What only the account's owner can change stops the run, with its workspace kept.
        for message in (
                "You\u2019ve hit your usage limit. Upgrade to Plus to continue using Codex "
                "(https://chatgpt.com/explore/plus), or try again at 3:15 PM.",
                "You\u2019ve hit your usage limit for GPT-6.3-Astra. Switch to another model now, or try again later.",
                "Usage limit reached. You've reached your usage limit. Increase your limits to continue using codex.",
                "You're out of credits. Your workspace is out of credits. Add credits to continue using Codex.",
                "Your workspace has reached its spend limit.",
                "Quota exceeded. Check your plan and billing details.",
                "To use Codex with your ChatGPT plan, upgrade to Plus: https://chatgpt.com/explore/plus.",
                "Your access token could not be refreshed because your refresh token was revoked. "
                "Please log out and sign in again.",
                "Your authentication session could not be refreshed automatically. Please log out and sign in again.",
                "Not logged in. Run `codex login` or set CODEX_API_KEY.",
                "ChatGPT authentication is not permitted for this account"):
            self.assertEqual(failure_kind(failed(message), "", 1), "configuration", message)
        # A busy provider and a broken connection are worth another try.
        for message in (
                "We\u2019re currently experiencing high demand, which may cause temporary errors.",
                "Codex is currently experiencing high load.",
                "Selected model is at capacity. Please try a different model.",
                "Policy-restricted capacity is unavailable. Please try again later.",
                "Flex capacity unavailable.",
                "stream disconnected before completion: error decoding response body",
                "exceeded retry limit, last status: 500 Internal Server Error",
                "Error while reading the server response: unexpected end of file",
                "idle timeout waiting for websocket",
                "stream closed before response.completed"):
            self.assertEqual(failure_kind(failed(message), "", 1), "transient", message)
        # A full context isn't a fault: the next session goes on.
        self.assertIsNone(failure_kind(failed(
            "Codex ran out of room in the model's context window. Start a new thread or clear earlier "
            "history before retrying."), "", 1))
        # Anything else is the harness's own trouble.
        self.assertEqual(failure_kind(failed("internal error; agent loop died unexpectedly"), "", 1), "harness")
        # A provider's rate limit that speaks of a quota is still worth another try.
        self.assertEqual(failure_kind(failed("429 RESOURCE_EXHAUSTED: Quota exceeded for quota metric "
                                             "'Generate requests' of service 'x'"), "", 1), "transient")
        # A retry that ended on a refused sign-in is the sign-in's fault.
        self.assertEqual(failure_kind(failed("exceeded retry limit, last status: 401 Unauthorized"), "", 1),
                         "configuration")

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

    def test_codex_on_an_account(self):
        harness, on_key = Harness("codex", "gpt-6-sol", "high", account=True), Harness("codex", "gpt-6-sol", "high")
        # It reaches the hosts it does on a key, and has none of Antigravity's tokens to look for.
        self.assertEqual(harness.hosts, on_key.hosts)
        self.assertNotEqual(harness.hosts, AGY_ACCOUNT_HOSTS)
        self.assertEqual(harness.secret_patterns(), ())
        calls = []
        docker = types.SimpleNamespace(run=lambda container, *command, **options: calls.append((command, options)))
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-key"}):
            # It is given no key, even where one is set.
            self.assertEqual((harness.credentials(), harness.environment()), ({}, {}))
            self.assertEqual(on_key.environment(), {"OPENAI_API_KEY": "sk-key"})
            saved = Path(directory) / "auth.json"
            saved.write_text('{"tokens": {"access_token": "at"}}')
            # Its sign-in is the saved file, and nothing else of Codex's or of Antigravity's.
            harness.authenticate(docker, "c", saved)
            (command, options), = calls
            self.assertEqual(command[:2], ("sh", "-c"))
            self.assertIn("cat > /home/bench/.codex/auth.json", command[2])
            self.assertEqual(options, {"input_bytes": saved.read_bytes()})
            # On a key it signs in with the key, and the file stays out.
            del calls[:]
            on_key.authenticate(docker, "c", saved)
            self.assertEqual(calls, [(("codex", "login", "--with-api-key"), {"input_bytes": b"sk-key"})])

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
            with self.assertRaisesRegex(BenchmarkError, "for the codex and agy harnesses"):
                credentials_for(Harness("claude", "m"), None, account=True)
            # The others sign in as before.
            os.environ["ANTHROPIC_API_KEY"] = "a"
            harness, (credentials, _, secrets) = credentials_for(Harness("claude", "m"))
            self.assertEqual((harness.account, sorted(credentials), "a" in secrets), (False, ["ANTHROPIC_API_KEY"], True))

    def test_codex_signs_in_with_a_key_or_its_saved_sign_in(self):
        codex = Harness("codex", "m")
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ):
            saved = Path(directory) / "auth.json"
            os.environ["OPENAI_API_KEY"] = "sk-key"
            # A key is all a run needs.
            harness, (credentials, file, secrets) = credentials_for(codex, saved)
            self.assertEqual((harness.account, credentials, file, secrets),
                             (False, {"OPENAI_API_KEY": "sk-key"}, saved, ("sk-key",)))
            self.assertEqual(signin_note(harness, credentials, saved), "Codex runs on OPENAI_API_KEY.")
            # --account takes the sign-in over the key, and the sign-in has to be there.
            with self.assertRaisesRegex(BenchmarkError, r"--account needs Codex's sign-in, and .*auth\.json isn't there: "
                                                        "sign in with `codex login`"):
                credentials_for(codex, saved, account=True)
            saved.write_text(json.dumps({"OPENAI_API_KEY": None, "tokens": {
                "access_token": "at", "refresh_token": "rt", "account_id": "id"}}))
            harness, (credentials, file, secrets) = credentials_for(codex, saved, account=True)
            self.assertEqual((harness.account, harness.model, credentials, file, secrets),
                             (True, "m", {}, saved, ("at", "rt")))
            # The container then gets no key, and the sitting says what it runs on.
            self.assertEqual(harness.environment(), {})
            self.assertEqual(signin_note(harness, credentials, saved),
                             f"Codex runs on the account sign-in in {saved}, not on an API key.")
            # Without --account the key still wins, and the sitting says how to get the sign-in.
            harness, (credentials, _, secrets) = credentials_for(codex, saved)
            self.assertEqual((harness.account, sorted(credentials), secrets), (False, ["OPENAI_API_KEY"], ("sk-key",)))
            self.assertEqual(harness.environment(), {"OPENAI_API_KEY": "sk-key"})
            self.assertEqual(signin_note(harness, credentials, saved),
                             f"Codex runs on OPENAI_API_KEY, not on the account sign-in in {saved}. "
                             "--account takes the sign-in.")
            # With no key it runs on the sign-in by itself, or says what it needs.
            del os.environ["OPENAI_API_KEY"]
            harness, (credentials, _, secrets) = credentials_for(codex, saved)
            self.assertEqual((harness.account, credentials, secrets), (True, {}, ("at", "rt")))
            saved.unlink()
            with self.assertRaisesRegex(BenchmarkError, "Codex needs OPENAI_API_KEY, or --auth-file"):
                credentials_for(codex, saved)
            # The file it looks for unasked is Codex's own.
            with mock.patch.object(Path, "home", return_value=Path(directory)):
                with self.assertRaisesRegex(BenchmarkError, "Codex needs OPENAI_API_KEY"):
                    credentials_for(codex)
                (Path(directory) / ".codex").mkdir()
                (Path(directory) / ".codex" / "auth.json").write_text("{}")
                harness, (_, file, _) = credentials_for(codex)
                self.assertEqual((harness.account, file), (True, Path(directory) / ".codex" / "auth.json"))
            # Antigravity's line is as it was, and a harness that has a key alone says nothing.
            self.assertEqual(signin_note(Harness("agy", "m", account=True), {}, saved),
                             f"Antigravity runs on the account sign-in in {saved}, not on an API key.")
            self.assertEqual(signin_note(Harness("agy", "m"), {"GEMINI_API_KEY": "k"}, saved),
                             "Antigravity runs on GEMINI_API_KEY.")
            self.assertIsNone(signin_note(Harness("claude", "m"), {"ANTHROPIC_API_KEY": "a"}, saved))

    def test_names_and_times(self):
        self.assertEqual(bot_name("anthropic/claude-opus-5.5"), "claude-opus-5-5")
        self.assertEqual(len(bot_name("x" * 80)), 32)
        self.assertEqual(duration(4 * 3600), "4 hours")
        self.assertEqual(duration(3660), "1 hour 1 minute")
        self.assertEqual(duration(20), "0 minutes")

    def test_a_run_is_named_for_its_model_and_its_time(self):
        self.assertEqual(run_name(None, "openrouter/deepseek/deepseek-v4.1-flash", 8), "deepseek-v4-1-flash-8h")
        times = [run_name(None, "m", hours) for hours in (1, 4.0, 12, 0.5, 1.5, 0.1, 0)]
        self.assertEqual(times, ["m-1h", "m-4h", "m-12h", "m-30m", "m-1h30m", "m-6m", "m-0m"])
        # A long model id gives way to the time, and a cut at a hyphen doesn't leave two of them.
        long = [run_name(None, "x" * 80, 4), run_name(None, "x" * 25 + "-abcdefgh", 1.5)]
        self.assertEqual(long, ["x" * 29 + "-4h", "x" * 25 + "-1h30m"])
        # A name that is given is the bot's name, without the time.
        self.assertEqual((run_name("mine", "m", 4), run_name("my.bot", "m", 4)), ("mine", "my-bot"))
        for name in times + long:
            self.assertEqual(bot_name(name), name)  # the arena takes each as it is

        # `run` hands the name on: it is in the entry's id, its record and its volume.
        runs, records = sys.modules["bench.run"], []
        image = {"id": "sha256:1", "kit_commit": "c" * 40, "kit_sha256": "k", "track": "islets"}

        def started(*options):
            command = ["benchmark.py", "run", "--track", "islets", "--harness", "codex", "--model", "gpt-6.3-astra"]
            with mock.patch.object(sys, "argv", command + list(options)), contextlib.redirect_stdout(io.StringIO()):
                cli.main()
            return records[-1]

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(runs, "ENTRIES", Path(directory)), \
                mock.patch.object(cli, "load_keys", return_value=([], [])), \
                mock.patch.object(runs, "credentials_for", side_effect=lambda harness, *rest: (harness, ({}, None, ()))), \
                mock.patch.object(runs, "sit", side_effect=lambda entry, record, *rest, **more: records.append(record)), \
                mock.patch.object(sandbox.shutil, "which", return_value="docker"), \
                mock.patch.object(Docker, "preflight", return_value=image):
            record = started()
            self.assertEqual((record["name"], record["conditions"]["hours"]), ("gpt-6-3-astra-4h", 4))
            self.assertRegex(record["id"], r"^\d{8}-\d{6}-gpt-6-3-astra-4h$")
            self.assertEqual(record["volume"], "bitbath-" + record["id"])
            saved = json.loads((Path(directory) / record["id"] / "entry.json").read_text(encoding="utf-8"))
            self.assertEqual((saved["id"], saved["name"]), (record["id"], "gpt-6-3-astra-4h"))
            self.assertEqual(started("--hours", "8")["name"], "gpt-6-3-astra-8h")
            self.assertEqual(started("--hours", "0.5")["name"], "gpt-6-3-astra-30m")
            self.assertEqual(started("--hours", "8", "--name", "astra.mine")["name"], "astra-mine")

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
                games = "league" if track.get("league") else "tournament"
                self.assertIn(f"it reports the host's.\n- Every {games} game", prompt)
                self.assertIn("submission/ directory added. Its output:", fix)
                table = STANDING.format(table="  #  bot", practice=track["prompt"]["practice"],
                                        caveat=track["prompt"]["caveat"])
                self.assertNotIn("{", prompt + fix + table)
                self.assertNotIn("sitting", prompt)
                # The opposition is one list with the line before it, and the check is the track's.
                self.assertIn("only result of this work.\n- The kit's bots/ directory holds", prompt)
                clock = " --time 60 --set round_limit=6" if track.get("league") else ""
                self.assertIn(f"`target/release/bitbath check submission --config {track['check_config']}{clock}`",
                              prompt)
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


TABLE = "  #  bot      rating\n  1  mine       1210\n  2  naval      1000"


class PracticeDocker:
    """A container that plays the practice games at once, or never ends them."""

    def __init__(self, over=None):
        self.over, self.commands, self.limits, self.removed = over, [], [], []

    def offline(self, label):
        return "practice"

    def put(self, container, archive, destination):
        pass

    def remove(self, container):
        self.removed.append(container)

    def run(self, container, *command, workdir=None, timeout=120):
        self.commands.append(list(command))
        self.limits.append(timeout)
        if command[1] == "tournament":
            if self.over is not None:
                raise TimedOut(f"docker exec practice took over {timeout} seconds")
            return f"4 bots, 2 maps: 24 games, 0 already played.\n\n{TABLE}\n\nRatings: /tmp/standing/ratings.json"
        if command[0] == "cat":
            if not self.over:
                raise BenchmarkError("docker exec practice failed: cat: no such file")
            return "\n".join(json.dumps({"p1": p1, "p2": p2, "winner": 1}) for p1, p2 in self.over)
        # All that `rate` prints is the table, and a command's output comes back without the space around it.
        return TABLE.strip()


class League(unittest.TestCase):
    """A track whose entries play in one of the site's leagues, on its clock."""

    def test_the_minute_kit_is_the_islets_kit_with_its_own_task(self):
        islets, minute = tracks.load("islets"), tracks.load("islets-minute")
        self.assertEqual((minute["league"], minute["turn_seconds"], minute["check_rounds"]), ("minute", 60, 6))
        self.assertNotIn("league", islets)
        # The same bots to practise against, the same ones held back, and the same rules.
        for key in ("references", "python_kit", "check_config", "anchor"):
            self.assertEqual(minute[key], islets[key], key)
        self.assertEqual(minute["practice"]["bots"], islets["practice"]["bots"])
        paths = [kit.read_allowlist((kit.ROOT / track["allowlist"]).read_text()) for track in (islets, minute)]
        self.assertEqual(paths[0], paths[1])
        for name in ("bot.py", "bot.toml"):
            self.assertEqual(*((kit.ROOT / track["overlay"] / "submission" / name).read_bytes()
                               for track in (islets, minute)))
        # Its task gives the league's clock, and the check as the benchmark runs it.
        readme = (kit.ROOT / minute["overlay"] / "README.md").read_text(encoding="utf-8")
        self.assertIn("\n" + " ".join(check_command(minute)) + "\n", readme)
        self.assertIn("60 seconds for every turn", readme)
        self.assertIn("--time 60", readme)
        self.assertNotIn("10 seconds to start with", readme)
        # The league's own seeds, which no kit names, aren't an arena's.
        self.assertFalse(kit.seeds_of(minute["maps"][0]["seeds"]) & kit.seeds_of(islets["maps"][0]["seeds"]))

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_the_minute_kit_differs_only_in_its_readme(self):
        islets, minute = kit.working_files("islets"), kit.working_files("islets-minute")
        self.assertEqual(sorted(name for name in set(islets) | set(minute) if islets.get(name) != minute.get(name)),
                         ["README.md"])

    def test_the_check_and_the_practice_games_are_on_the_leagues_clock(self):
        islets, minute = tracks.load("islets"), tracks.load("islets-minute")
        self.assertEqual(check_command(minute), ["target/release/bitbath", "check", "submission", "--config",
                                                 "configs/islets.toml", "--time", "60", "--set", "round_limit=6"])
        # Long enough for a bot that takes its whole minute, every turn of both sides, after its build.
        self.assertEqual((check_seconds(islets), check_seconds(minute)), (1800, 900 + 12 * 60))
        command = practice_command(minute, practice_jobs(minute, 16))
        self.assertEqual(command[command.index("--time") + 1], "60")
        # A league game has two CPUs, so half as many games are played at once.
        self.assertEqual((command[command.index("--jobs") + 1], practice_jobs(islets, 16)), ("8", 16))
        for other in (islets, tracks.load("micro")):
            self.assertNotIn("--time", check_command(other) + practice_command(other, 16))
            self.assertNotIn("--set", check_command(other))

    def test_the_prompt_is_about_the_league(self):
        prompt = task(tracks.load("islets-minute"), sitting="", hours="1 hour", remaining="1 hour", deadline="12:00",
                      session=1, cpus=16, history=FIRST, gpu="")
        self.assertIn("- When your time is over, your bot is entered in Bitbath's 1 Minute league", prompt)
        self.assertIn("gives each bot 60 seconds for every turn, with no bank.\n- Nobody is there", prompt)
        self.assertNotIn("tournament", prompt)
        self.assertNotIn("{", prompt)

    def test_an_entry_of_a_league_track_says_so_and_plays_in_no_arena(self):
        runs, records = sys.modules["bench.run"], []
        image = {"id": "sha256:1", "kit_commit": "c" * 40, "kit_sha256": "k", "track": "islets-minute"}

        def started(track, hours="1"):
            command = ["benchmark.py", "run", "--track", track, "--harness", "claude", "--model", "claude-opus-5-6",
                       "--effort", "xhigh", "--hours", hours]
            with mock.patch.object(sys, "argv", command), contextlib.redirect_stdout(io.StringIO()) as said:
                cli.main()
            return records[-1], said.getvalue()

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(runs, "ENTRIES", Path(directory)), \
                mock.patch.object(cli, "load_keys", return_value=([], [])), \
                mock.patch.object(runs, "credentials_for", side_effect=lambda harness, *rest: (harness, ({}, None, ()))), \
                mock.patch.object(runs, "sit", side_effect=lambda entry, record, *rest, **more: records.append(record)), \
                mock.patch.object(sandbox.shutil, "which", return_value="docker"), \
                mock.patch.object(Docker, "preflight", return_value=image):
            record, said = started("islets-minute")
            self.assertEqual((record["track"], record["league"], record["conditions"]["turn_seconds"]),
                             ("islets-minute", "minute", 60))
            self.assertEqual((record["name"], record["effort"]), ("claude-opus-5-6-1h", "xhigh"))
            self.assertIn("the islets-minute track, claude / claude-opus-5-6 at xhigh, 1 hour", said)
            record, _ = started("islets", "2")    # another name, so another entry in the same second
            self.assertNotIn("league", record)
            self.assertNotIn("turn_seconds", record["conditions"])
        # The arena takes only entries of its own track, and this track has no arena.
        with self.assertRaisesRegex(SystemExit, "has no arena: its entries play in the 1 Minute league"):
            tracks.no_league(tracks.load("islets-minute"))
        tracks.no_league(tracks.load("islets"))
        for command in (["arena", "--track", "islets-minute"], ["guest", "add", "x", ".", "--track", "islets-minute"]):
            with mock.patch.object(sys, "argv", ["benchmark.py", *command]), \
                    mock.patch.object(cli, "load_keys", return_value=([], [])), self.assertRaises(SystemExit) as stop:
                cli.main()
            self.assertIn("has no arena", str(stop.exception.code))

    def test_practice_games_that_arent_over_in_time_give_the_table_of_those_that_are(self):
        islets, minute = tracks.load("islets"), tracks.load("islets-minute")
        done = PracticeDocker()
        text = standing(done, b"", 16, minute)
        self.assertIn(TABLE, text)
        self.assertIn("with 60 seconds a turn and naval's rating fixed at 1000", text)
        self.assertNotIn("weren't over", text)
        self.assertEqual((done.limits, done.removed), ([900], ["practice"]))
        self.assertIn("--time", done.commands[0])
        # Some games are over when the time is up: the kit's bots move at once, and "mine" may not.
        some = PracticeDocker([("naval", "supply")] * 12 + [("mine", "supply"), ("forager", "mine"), ("mine", "forager")])
        text = standing(some, b"", 16, minute)
        self.assertIn(":\n\n" + TABLE + "\n\n", text)    # the whole table, its first line's indent with it
        self.assertIn("The benchmark gave these games 15 minutes, and 9 of the 24 weren't over by then, 9 of them "
                      "your bot's. The table is of the games that were over.", text)
        self.assertEqual(some.commands[-1][:3], ["target/release/bitbath", "rate", "/tmp/standing/games.jsonl"])
        self.assertEqual(some.removed, ["practice"])
        # None of its own games is over, or no game at all: there is no table to read anything from.
        for over in ([("naval", "supply")] * 12, []):
            text = standing(PracticeDocker(over), b"", 16, minute)
            self.assertIn("and couldn't:", text)
            self.assertIn("None of your bot's 12 games was over after 15 minutes", text)
            self.assertNotIn("  #  bot", text)
        # A track on the rules' own clock is told what it always was.
        late = PracticeDocker([("mine", "naval")])
        text = standing(late, b"", 16, islets)
        self.assertIn("and couldn't:", text)
        self.assertIn("took over 1800 seconds", text)
        self.assertEqual((len(late.commands), late.removed), (1, ["practice"]))


def claude_events(*events):
    return "".join(json.dumps(event) + "\n" for event in events)


def plan_event(used=0.4, **more):
    info = {"status": "allowed", "rateLimitType": "five_hour", "utilization": used, "resetsAt": 1766700000,
            "isUsingOverage": False, "unifiedWindows": {"five_hour": {"utilization": used, "resetsAt": 1766700000},
                                                         "seven_day": {"utilization": 0.33, "resetsAt": 1767000000},
                                                         "seven_day_sonnet": {"utilization": 0.9, "resetsAt": 1}}}
    return {"type": "rate_limit_event", "rate_limit_info": {**info, **more}}


def said(text, model="claude-opus-5-6"):
    return {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": text}]}}


def scripted(batches, returncode=0):
    """A stand-in for run_process: writes each batch of events, with a look
    at the session after each, as the real one gives every half minute."""
    def run(command, *, stdout, stderr, progress, **more):
        Path(stderr).write_text("", encoding="utf-8")
        with open(stdout, "wb") as file:
            for number, batch in enumerate(batches, start=1):
                file.write(claude_events(*batch).encode())
                file.flush()
                progress(30.0 * number, 0)
        return Result(returncode, 30.0 * len(batches))
    return run


class ClaudeOnAPlan(unittest.TestCase):
    """A build run through Claude Code on an account's sign-in, which draws
    on the account's plan and must not cost money beyond it."""

    OPUS = Harness("claude", "claude-opus-5-6", "xhigh")

    def start(self, directory, batches, returncode=0, harness=None):
        runs = sys.modules["bench.run"]
        with mock.patch.object(runs, "run_process", scripted(batches, returncode)), \
                mock.patch.object(runs.time, "sleep"), contextlib.redirect_stdout(io.StringIO()) as shown:
            outcome = session(None, "agent", harness or self.OPUS, "the task", Path(directory), timeout=3600,
                              secrets=(), version="2.1.325", label="session 1")
        return outcome, shown.getvalue()

    def test_what_claude_code_says_of_the_plan_is_read(self):
        limits, credits = plan_told(claude_events(plan_event(), said("rate_limit_event"), {"type": "rate_limit_event"})
                                    + "not json rate_limit_event\n", "claude-opus-5-6")
        # Only the limits that are this model's: Sonnet's own isn't.
        self.assertEqual(sorted(limits), ["five_hour", "seven_day"])
        self.assertEqual((limits["five_hour"]["used_percent"], limits["seven_day"]["window_minutes"]), (40.0, 10080))
        self.assertFalse(credits)
        self.assertEqual(plan_line(limits), "the plan: 40% of the 5-hour limit, 33% of the weekly limit")
        self.assertEqual(plan_line({}), "")
        for flag in ("isUsingOverage", "overageInUse"):
            self.assertTrue(plan_told(claude_events(plan_event(**{flag: True})), "claude-opus-5-6")[1])
        self.assertEqual(plan_told(claude_events(said("hello")), "claude-opus-5-6"), ({}, False))

    def test_a_session_stops_when_usage_credits_would_pay(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "01"
            with self.assertRaisesRegex(BenchmarkError, "usage credits, which its plan doesn't cover"):
                self.start(folder, [[plan_event(), said("Working on the bot.")],
                                    [said("More work."), plan_event(isUsingOverage=True)],
                                    [said("This is never written.")]])
            kept = (folder / "attempt-1.events.jsonl").read_text(encoding="utf-8")
            # What was said of the plan isn't kept with the entry, and the rest is.
            self.assertNotIn("rate_limit_event", kept)
            self.assertIn("Working on the bot.", kept)
            self.assertIn("More work.", kept)
            self.assertNotIn("never written", kept)

    def test_a_session_that_stays_on_the_plan_goes_on(self):
        with tempfile.TemporaryDirectory() as directory:
            batches = [[plan_event(0.1), said("Reading the kit.")]] + [[said(f"Step {n}.")] for n in range(9)] \
                + [[plan_event(0.2), said("Done."), {"type": "result", "subtype": "success", "is_error": False}]]
            outcome, shown = self.start(Path(directory) / "01", batches)
            self.assertEqual((outcome["failure"], outcome["attempts"], outcome["models"]),
                             (None, 1, ["claude-opus-5-6"]))
            self.assertNotIn("plan", outcome)
            self.assertNotIn("limits", outcome)
            # Progress is said every five minutes, with how the plan stands, and not at every look.
            self.assertEqual(shown.count("[session 1]"), 1)
            self.assertIn("5 minutes in", shown)
            self.assertIn("the plan: 10% of the 5-hour limit, 33% of the weekly limit", shown)
            self.assertNotIn("WARNING", shown)
            self.assertNotIn("rate_limit_event", (Path(directory) / "01" / "attempt-1.events.jsonl").read_text())

    def test_a_plan_that_runs_out_ends_the_sitting_and_not_the_entry(self):
        gone = {"type": "result", "subtype": "error_during_execution", "is_error": True,
                "result": "You\u2019ve hit your session limit \u00b7 resets 3am"}
        events = claude_events(said("Working."), gone)
        # In Claude Code's words it is trouble that trying again won't end. Other harnesses' words are their own.
        self.assertEqual(failure_kind(events, "", 1, permanent=CLAUDE_PLAN_ERRORS), "configuration")
        self.assertEqual(failure_kind(events, "", 1), "harness")
        self.assertEqual(error_message(events), "You\u2019ve hit your session limit \u00b7 resets 3am")
        with tempfile.TemporaryDirectory() as directory:
            outcome, _ = self.start(Path(directory) / "01", [[said("Working."), plan_event(1.0, status="rejected")], [gone]],
                                    returncode=1)
            self.assertEqual((outcome["failure"], outcome["attempts"]), ("configuration", 1))
            self.assertIn("hit your session limit", outcome["error"])
            # Codex's own sentence for the same isn't Claude's to retry either, and a passing fault still is.
            outcome, _ = self.start(Path(directory) / "02", [[{"type": "result", "is_error": True,
                                                             "result": "API Error: 529 overloaded"}]], returncode=1)
            self.assertEqual((outcome["failure"], outcome["attempts"]), ("transient", 5))

    def test_another_model_that_answers_is_named(self):
        self.assertTrue(all(same_model(name, "claude-opus-5-6") for name in
                            ("claude-opus-5-6", "claude-opus-5-6-20261101", "claude-opus-5-6[1m]")))
        self.assertFalse(any(same_model(name, "claude-opus-5-6") for name in
                             ("claude-opus-5-5", "claude-sonnet-5-6", "claude-opus-5-6-fast", "x-claude-opus-5-6")))
        events = claude_events(said("a"), said("limit", "<synthetic>"), said("b", "claude-sonnet-5-6"), {"type": "user"})
        self.assertEqual(answered(events), ["claude-opus-5-6", "claude-sonnet-5-6"])
        with tempfile.TemporaryDirectory() as directory:
            outcome, shown = self.start(Path(directory) / "01", [[said("a"), said("b", "claude-sonnet-5-6")]])
            self.assertEqual(outcome["models"], ["claude-opus-5-6", "claude-sonnet-5-6"])
            self.assertIn("WARNING: claude-sonnet-5-6 answered in this session, where claude-opus-5-6 was asked for",
                          shown)
            # Another harness's events aren't read for any of this.
            outcome, shown = self.start(Path(directory) / "02", [[plan_event(isUsingOverage=True)]],
                                        harness=Harness("codex", "gpt-6.3-astra"))
            self.assertNotIn("models", outcome)
            self.assertIn("rate_limit_event", (Path(directory) / "02" / "attempt-1.events.jsonl").read_text())

    def test_what_a_run_on_the_sign_in_is_told(self):
        note = signin_note(self.OPUS, {"CLAUDE_CODE_OAUTH_TOKEN": "t"}, None)
        self.assertIn("runs on the account's saved sign-in, and so on its plan, not on an API key", note)
        # Claude Code takes a key if it has one, and then nothing is said, as before.
        self.assertIsNone(signin_note(self.OPUS, {"ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "t"}, None))

    def test_forgetting_the_plan_keeps_everything_else(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.jsonl"
            text = claude_events(said("the words rate_limit_event are the model's here"), plan_event(), said("b"))
            path.write_bytes((text + "rate_limit_event, and not json\n").encode())
            forget_plan(path)
            kept = path.read_text(encoding="utf-8")
            self.assertEqual(kept, claude_events(said("the words rate_limit_event are the model's here"), said("b"))
                             + "rate_limit_event, and not json\n")
            forget_plan(Path(directory) / "missing.jsonl")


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

    def test_a_finished_entrys_workspace_gets_time_to_be_deleted(self):
        with mock.patch.object(sandbox.shutil, "which", return_value="docker"):
            docker = Docker("bitbath-bench:islets")
        with mock.patch.object(Docker, "call", return_value="") as call:
            docker.remove_volume("bitbath-entry")
        self.assertEqual(call.call_args.args, ("volume", "rm", "bitbath-entry"))
        # A minute wasn't enough for a 12-hour run's: Docker took ten over it.
        self.assertGreaterEqual(call.call_args.kwargs["timeout"], 1800)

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


class Publishing(unittest.TestCase):
    """The runner sends the site the games its bot pages show (bench/uploads.py: publish)."""

    class Site:
        def __init__(self, have, rated):
            self.have, self.rated, self.sent = have, rated, []

        def call(self, path, data=None):
            if data is None:
                self.asked = path
                return {"names": self.have}
            self.sent.append(data)
            return {"added": len(data["games"])}

        def uploads(self, *statuses):
            return [{"guest": name} for name in self.rated]

    def season(self, root):
        def game(folder, p1, p2, seed, winner):
            name = f"islets-seed{seed}-{p1}-vs-{p2}"
            replay = folder / "games" / name / "replay.bbr"
            replay.parent.mkdir(parents=True)
            replay.write_bytes(f"replay of {name}\n".encode())
            return json.dumps({"p1": p1, "p2": p2, "seed": seed, "winner": winner, "round": 30, "reason": "elimination",
                               "replay": f"games/{name}/replay.bbr", "army": [], "cities": [], "config": "x"})
        field, guests_dir = root / "islets-9", root / "islets-9" / "guests"
        guests_dir.mkdir(parents=True)
        (field / "games.jsonl").write_text("\n".join([game(field, "naval", "supply", 1001, 1),
                                                      game(field, "supply", "naval", 1001, None)]) + "\n")
        (guests_dir / "games.jsonl").write_text("\n".join([game(guests_dir, "otter-v1", "naval", 1001, 2),
                                                           game(guests_dir, "mcts-local", "naval", 1001, 1)]) + "\n")

    def test_sends_the_field_and_the_uploads_games_the_site_lacks(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(uploads, "SEASONS", Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.season(Path(tmp))
            site = self.Site(have=["islets-seed1001-naval-vs-supply"], rated=["otter-v1"])
            uploads.publish(site, "islets-9")
        self.assertEqual(site.asked, "/api/runner/games?season=islets-9")
        sent = [g for batch in site.sent for g in batch["games"]]
        self.assertEqual(sorted(g["name"] for g in sent),
                         ["islets-seed1001-otter-v1-vs-naval", "islets-seed1001-supply-vs-naval"])
        self.assertTrue(all(batch["season"] == "islets-9" for batch in site.sent))
        draw = next(g for g in sent if g["p1"] == "supply")
        self.assertEqual((draw["winner"], draw["seed"], draw["round"], draw["reason"]), (0, 1001, 30, "elimination"))
        self.assertEqual(gzip.decompress(base64.b64decode(draw["replay"])),
                         b"replay of islets-seed1001-supply-vs-naval\n")

    def test_sends_batches_the_worker_takes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(uploads, "SEASONS", Path(tmp)), \
                mock.patch.object(uploads, "PUBLISH_GAMES", 1), contextlib.redirect_stdout(io.StringIO()):
            self.season(Path(tmp))
            site = self.Site(have=[], rated=[])
            uploads.publish(site, "islets-9")
        self.assertEqual([len(batch["games"]) for batch in site.sent], [1, 1])


class ArenaProgress(unittest.TestCase):
    """The runner follows an arena run's output and says how it's going, and
    where each new upload stands once it's rated (bench/uploads.py)."""

    def test_says_how_the_guests_games_are_going(self):
        clock, said, told = [0.0], [], []
        progress = uploads.Progress(["up-v1"], 8, told.append)
        heading = [
            "Checking naval", "Checking up-v1", "Checking up-v2", "up-v2 fails its check and sits this tournament out",
            "18 bots, 20 maps: 6120 games, 6119 already played. Results in /workspace/arena/out",
            "[1/1] islets seed 1003: naval beat up-v1 by elimination in round 9",
            "Now the guests: up-v1. Their games and the ratings with them go to C:\\arena\\guests.",
            "They play on the first 5 seeds of each map size.",
            "19 bots, 5 maps: 1710 games, 1520 already played. Results in /workspace/arena/guests",
        ]

        def game(n):
            if n == 7:
                return f"[{n:>3}/190] islets seed 1001: up-v1 and armada drew in round 300"
            if n % 3 == 0:
                return f"[{n:>3}/190] islets seed 1002: trident beat up-v1 by elimination in round 50"
            return f"[{n:>3}/190] islets seed 1003: up-v1 beat naval by capture in round 40"

        with mock.patch.object(uploads.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(uploads, "say", said.append):
            for line in heading:
                progress(line)
            for n in range(1, 191):
                clock[0] = n * 10.0
                progress(game(n))
        self.assertEqual(said[:4], ["checking the bots in the arena's container",
                                    "up-v2 fails its check in the arena, and sits this run out",
                                    "playing 190 games, 8 at a time",
                                    "30 of 190 games played, about 27 min to go. up-v1: 19 won, 10 lost, 1 drawn"])
        # Every five minutes, and once when they're done.
        self.assertEqual(len(said), 3 + 6 + 1)
        self.assertEqual(said[-1], "played all 190 games in 32 min. up-v1: 126 won, 63 lost, 1 drawn")
        self.assertEqual(told[0], "30 of 190 games played, about 27 min to go")
        self.assertEqual(len(told), 6)

    def test_ranks_a_new_upload_as_its_page_does(self):
        rows = [{"bot": "up-v1", "rating": 1650.4, "interval": [1590.2, 1711.0], "games": 190, "wins": 120,
                 "draws": 1, "losses": 69},
                {"bot": "up-v0", "rating": 1700, "interval": None, "games": 190, "wins": 150, "draws": 0,
                 "losses": 40},
                {"bot": "mcts-local", "rating": 1900, "interval": None, "games": 900, "wins": 800, "draws": 0,
                 "losses": 100},
                {"bot": "naval", "rating": 1000, "interval": None, "games": 900, "wins": 100, "draws": 0,
                 "losses": 800}]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(uploads, "SEASONS", Path(tmp)):
            (Path(tmp) / "islets-9").mkdir()
            (Path(tmp) / "islets-9" / "ratings.json").write_text(json.dumps({"ratings": [
                {"bot": "trident", "rating": 1726}, {"bot": "armada", "rating": 1600}, {"bot": "naval", "rating": 1000}]}))
            ups = [{"guest": "up-v0"}, {"guest": "up-v1"}]
            lines = list(uploads.standings("islets-9", rows, ups, ups[1:]))
        # Behind trident and the other upload, and ahead of armada and naval; not counting a guest that
        # isn't an upload.
        self.assertEqual(lines, ["up-v1: Elo 1650 (95% interval 1590..1711), #3 of 5 bots, "
                                 "from 190 games: 120 won, 69 lost, 1 drawn"])


class ScriptedProgram:
    """A hosted bot's program for the tests: it says each line of its script
    after the seconds given with it, or stops at None, and hears what it's sent."""

    def __init__(self, script):
        self.script = list(script)
        self.heard = []
        self.process = types.SimpleNamespace(stdin=types.SimpleNamespace(close=lambda: None),
                                             wait=lambda timeout=None: 0, poll=lambda: None, kill=lambda: None)

    def send(self, lines):
        self.heard.extend(lines)

    def read(self, seconds):
        import queue
        import time
        if not self.script:
            time.sleep(max(0.0, seconds))
            raise queue.Empty
        delay, line = self.script[0]
        if delay > seconds:
            time.sleep(max(0.0, seconds))
            self.script[0] = (delay - max(0.0, seconds), line)
            raise queue.Empty
        time.sleep(delay)
        self.script.pop(0)
        return line

    def stderr(self):
        return "thread 'main' panicked"


class ScriptedReferee:
    """This PC's copy of the engine, for the tests: every order is OK."""

    def __init__(self, *_):
        pass

    def load(self, setup, checkpoint):
        pass

    def init(self, player):
        return ["INIT", "READY?"]

    def turn(self, time_ms, bank_ms):
        return [f"TIME {time_ms} {bank_ms}", "GO"]

    def order(self, line):
        return ["OK"]

    def close(self):
        pass


class HostedSite:
    """The site, for the tests: a hosted game in which it's always the bot's turn."""

    def __init__(self):
        self.sent, self.url = [], "https://site.test"
        # The engine its server runs, which it serves, or None while it can't be reached.
        self.engine = b"\0asm 1"
        self.fetches = 0

    def call(self, path, data=None, raw=False):
        if path == "/bitbath_server.wasm":
            self.fetches += 1
            if self.engine is None:
                raise sandbox.BenchmarkError("couldn't reach the site")
            return self.engine
        if data is None:
            return {"game": {"botTurn": True, "revision": 7, "round": 3}, "setup": ["RULE time_bank_ms 5000"],
                    "checkpoint": "cp"}
        self.sent.append((path.rsplit("/", 1)[-1], data))
        if path.endswith("/resign"):
            return {"game": {"outcome": "loss", "round": 3,
                             "result": {"winner": 1, "reason": data["reason"], "round": 3}}}
        return {"game": {"outcome": None}, "rejected": 0}


class FileReferee(ScriptedReferee):
    """A copy of the engine that knows which engine file it started from,
    and reads only the games of the engines in `reads`."""
    reads = (b"\0asm 1", b"\0asm 2")
    started = []

    def __init__(self, engine):
        self.engine, self.closed = engine.read_bytes(), False
        FileReferee.started.append(self)

    def load(self, setup, checkpoint):
        if self.engine not in self.reads:
            raise sandbox.BenchmarkError("this PC's copy of the engine: unknown rule 'auto_capture'")

    def close(self):
        self.closed = True


class Hosting(unittest.TestCase):
    def host(self, site=None):
        bot = {"name": "crashy", "label": "Crashy", "kind": "guest", "about": "", "rating": None, "language": "rust",
               "run": "crashy", "build": None, "group": 2001, "directory": "/workspace/host/bots/crashy"}
        # Its copy of the site's engine, as fetched when it started.
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        (folder / "engine.wasm").write_bytes(b"\0asm 1")
        played = host.Host(None, site or HostedSite(), {"crashy": bot}, mock.Mock(), "container",
                           folder / "engine.wasm")
        played.built["crashy"] = True
        return played

    def hosted_game(self, site):
        """A host with one game, whose program ends every turn at once, and
        what the host says. Returns (host, summary, game, said)."""
        played = self.host(site)
        summary = {"id": "g1234567890", "bot": "crashy", "seat": 2, "player": "Ana", "botTurn": True}
        game = played.games[summary["id"]] = host.Game(summary)
        said = []
        start = lambda game, bot, rules: setattr(game, "program", ScriptedProgram([(0, "END 3")] * 9))
        FileReferee.started = []
        for patch in (mock.patch.object(host, "Referee", FileReferee), mock.patch.object(host, "say", said.append),
                      mock.patch.object(played, "start_program", start)):
            patch.start()
            self.addCleanup(patch.stop)
        return played, summary, game, said

    def test_names_bots_as_the_site_does(self):
        self.assertEqual(host.label("claude-opus-5-5"), "Claude Opus 5.5")
        self.assertEqual(host.label("gpt-6-astra-4h"), "GPT\u20116 Astra 4h")
        self.assertEqual(host.label("deepseek-v4-1-flash-8h"), "DeepSeek V4.1 Flash 8h")

    def test_reads_a_bots_commands_from_its_manifest(self):
        manifest = b'# a bot\nrun = "python bot.py --name \\"x\\""  # its command\nbuild = \'sh build.sh\'\n'
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            info = tarfile.TarInfo("./bot.toml")
            info.size = len(manifest)
            tar.addfile(info, io.BytesIO(manifest))
        self.assertEqual(host.manifest(archive.getvalue()), ('python bot.py --name "x"', "sh build.sh"))
        self.assertEqual(host.language('python bot.py --name "x"', "sh build.sh"), "python")
        self.assertEqual(host.language("target/release/bot", "cargo build --release --offline"), "rust")

    def test_keeps_the_clock_as_the_arena_does(self):
        clock = host.Clock(host.rules_of(["RULE time_bank_ms 5000", "RULE time_increment_ms 1000",
                                          "RULE time_keep_pct 50", "RULE time_bank_cap_ms 6000"]))
        self.assertEqual(clock.available(), 6000)
        clock.spend(200)
        self.assertEqual(clock.bank, 5400)
        clock.spend(3000)
        self.assertEqual(clock.bank, 3400)
        for _ in range(10):
            clock.spend(0)
        self.assertEqual(clock.bank, 6000)

    def test_minute_hosts_only_pinned_builds_and_only_after_compiling(self):
        from bench import minute
        with mock.patch.object(minute, "CodeBot") as code, \
                mock.patch.object(host, "manifest", return_value=("target/release/bot", "cargo build --offline")):
            def pinned(name):
                return types.SimpleNamespace(archive=name.encode(), threads=2,
                    run_args=() if name == "fathom" else ("--threads", "2"),
                    run_env=("FATHOM_THREADS=2",) if name == "fathom" else ())
            code.side_effect = pinned
            bots = host.minute_bots([])
            self.assertEqual(set(bots), set(minute.BUILDS))
            self.assertEqual(len({b["group"] for b in bots.values()}), len(bots))
            self.assertEqual(bots["fathom"]["env"], ("FATHOM_THREADS=2",))
            self.assertEqual(bots["fathom"]["run"], "target/release/bot")
            self.assertEqual(bots["riptide"]["run"], "target/release/bot --threads 2")
            self.assertEqual(bots["riptide"]["archive"], b"riptide")
            self.assertEqual(set(host.minute_bots(["underflow", "undertow"])), {"underflow", "undertow"})
            with self.assertRaises(sandbox.BenchmarkError):
                host.minute_bots(["guest"])
        site = mock.Mock()
        runner = host.Host(types.SimpleNamespace(league="minute"), site, bots, None, None, None)
        self.assertEqual(runner.offered(), [])
        runner.built["riptide"] = True
        runner.beat()
        site.call.assert_called_once_with("/api/runner/host/minute", {
            "bots": [{"id": "riptide", "build": minute.BUILDS["riptide"], "threads": 2}]})
        runner.built.update(dict.fromkeys(bots, True))
        self.assertEqual({b["id"]: b["build"] for b in runner.offered()}, minute.BUILDS)
        runner.built["fathom"] = "failed"
        self.assertEqual({b["id"] for b in runner.offered()}, set(bots) - {"fathom"})

    def test_minute_keeps_beliefs_and_retries_the_submission_without_thinking_twice(self):
        site = HostedSite()
        played, summary, game, said = self.hosted_game(site)
        played.league, played.path = "minute", "/api/runner/host/minute"
        original = site.call
        revision, attempts = 1, []

        def call(path, data=None, raw=False):
            if path.endswith("/games"):
                return {"games": [dict(summary, botTurn=False)]}
            if path.endswith("/turns"):
                attempts.append(data)
                if len(attempts) == 1:
                    raise sandbox.BenchmarkError("connection lost")
            answer = original(path, data, raw)
            if not raw and data is None:
                answer["game"].update(league="minute", revision=revision)
            return answer

        site.call = call
        played.play(summary)
        program = game.program
        played.play(summary)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(program.heard, ["TIME 60000 0", "GO"])
        self.assertEqual((attempts[0]["timeMs"], attempts[0]["bankMs"]), (60000, 0))
        game.used -= host.IDLE_CLOSE + 1
        played.look(mock.Mock())
        self.assertIsNone(game.referee)
        self.assertIs(game.program, program)
        revision += 1
        played.play(summary)
        self.assertEqual(program.heard, ["TIME 60000 0", "GO"] * 2)
        self.assertEqual(attempts[-1]["revision"], revision)

    def test_plays_a_turn_against_its_own_engine(self):
        game = host.Game({"id": "g1", "bot": "crashy", "seat": 2, "player": "Ana"})
        game.referee = ScriptedReferee()
        game.program = ScriptedProgram([(0, "M 1 2 3"), (0, "D thinking"), (0, "END 3")])
        orders, _, problem = self.host().turn(game, ["TURN 3", "GO"], 6000)
        self.assertEqual((orders, problem), (["M 1 2 3"], None))
        self.assertEqual(game.program.heard, ["TURN 3", "GO", "OK"])

    def test_a_program_that_stops_mid_turn_crashed(self):
        game = host.Game({"id": "g1", "bot": "crashy", "seat": 2, "player": "Ana"})
        game.referee = ScriptedReferee()
        game.program = ScriptedProgram([(0, "M 1 2 3"), (0, None)])
        orders, _, problem = self.host().turn(game, ["GO"], 6000)
        self.assertEqual(orders, ["M 1 2 3"])
        self.assertEqual(problem, ("crash", "thread 'main' panicked"))

    def test_orders_after_the_clock_are_late_and_a_turn_never_ended_hung(self):
        game = host.Game({"id": "g1", "bot": "crashy", "seat": 2, "player": "Ana"})
        game.referee = ScriptedReferee()
        game.program = ScriptedProgram([(0.3, "M 1 2 3"), (0, "END 3")])
        with mock.patch.object(host, "SLACK", 0.05), mock.patch.object(host, "LATE", 1.0):
            orders, used, problem = self.host().turn(game, ["GO"], 10)
            self.assertEqual((orders, problem), ([], None))
            self.assertIn("ERR late the turn is over", game.program.heard)
            self.assertLess(used, 0.3)
            game.program = ScriptedProgram([])
            with mock.patch.object(host, "LATE", 0.05):
                orders, _, problem = self.host().turn(game, ["GO"], 10)
        self.assertEqual(problem[0], "hang")

    def test_a_bot_that_crashes_three_turns_in_a_row_gives_the_game_up(self):
        site = HostedSite()
        played = self.host(site)
        summary = {"id": "g1234567890", "bot": "crashy", "seat": 2, "player": "Ana", "botTurn": True}
        played.games[summary["id"]] = host.Game(summary)
        said = []
        start = lambda game, bot, rules: setattr(game, "program", ScriptedProgram([(0, "M 1 2 3"), (0, None)]))
        with mock.patch.object(host, "Referee", ScriptedReferee), mock.patch.object(host, "say", said.append), \
                mock.patch.object(played, "start_program", start):
            for _ in range(3):
                played.play(summary)
        self.assertEqual([kind for kind, _ in site.sent], ["turns", "turns", "turns", "resign"])
        self.assertEqual(site.sent[0][1]["orders"], ["M 1 2 3"])
        self.assertEqual(site.sent[-1][1]["reason"], "crash")
        self.assertNotIn(summary["id"], played.games)
        self.assertIn("(3 of 3 turns in a row)", said[2])
        self.assertTrue(said[-1].startswith("g1234567 is over in round 3: Ana won (crash)"))

    def test_a_turn_that_goes_wrong_on_this_side_is_said_once_and_tried_again_later(self):
        site = HostedSite()
        played = self.host(site)
        summary = {"id": "g1234567890", "bot": "crashy", "seat": 2, "player": "Ana", "botTurn": True}
        game = played.games[summary["id"]] = host.Game(summary)
        said = []

        class Broken(ScriptedReferee):
            def load(self, setup, checkpoint):
                raise sandbox.BenchmarkError("this PC's copy of the engine: no bb_restore")

        with mock.patch.object(host, "Referee", Broken), mock.patch.object(host, "say", said.append):
            played.play(summary)
            played.play(summary)
        self.assertEqual(len(said), 1)
        self.assertIn("Trying its turn again every 30 s", said[0])
        self.assertGreater(game.retry, 0)
        self.assertEqual(site.sent, [])

    def test_the_engine_file_changes_only_when_the_sites_engine_has(self):
        site = HostedSite()
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(host, "WORK", Path(directory) / "host"):
            path = host.engine_file(site)
            self.assertEqual((path, path.read_bytes()), (Path(directory) / "host" / "engine.wasm", b"\0asm 1"))
            written = path.stat().st_mtime_ns
            os.utime(path, ns=(written - 10 ** 9, written - 10 ** 9))
            self.assertEqual(host.engine_file(site, path).stat().st_mtime_ns, written - 10 ** 9)
            site.engine = b"\0asm 2"
            self.assertEqual(host.engine_file(site, path).read_bytes(), b"\0asm 2")
            self.assertEqual([file.name for file in path.parent.iterdir()], ["engine.wasm"])
            # What isn't an engine leaves the copy as it is.
            site.engine = b"<html>not found"
            with self.assertRaisesRegex(sandbox.BenchmarkError, "doesn't serve its server's engine"):
                host.engine_file(site, path)
            self.assertEqual(path.read_bytes(), b"\0asm 2")

    def test_a_game_starts_on_the_sites_engine_as_it_is_then(self):
        site = HostedSite()
        played, summary, game, said = self.hosted_game(site)
        # The site was deployed with another engine since this PC started hosting.
        site.engine = b"\0asm 2"
        played.play(summary)
        self.assertEqual([referee.engine for referee in FileReferee.started], [b"\0asm 2"])
        self.assertEqual(played.engine.read_bytes(), b"\0asm 2")
        self.assertEqual([kind for kind, _ in site.sent], ["turns"])
        self.assertIn("the site's engine has changed since this PC fetched it", said[0])
        # The game keeps its copy from turn to turn, and the engine isn't fetched for every turn.
        played.play(summary)
        self.assertEqual((len(FileReferee.started), site.fetches, len(site.sent)), (1, 1, 2))

    def test_a_copy_of_the_engine_that_cant_read_its_game_starts_again_from_the_sites_engine(self):
        site = HostedSite()
        played, summary, game, said = self.hosted_game(site)
        played.play(summary)
        (first,) = FileReferee.started
        self.assertEqual((first.engine, site.fetches, said[:-1]), (b"\0asm 1", 1, []))
        # The site is deployed with a rule its earlier engine didn't have, and
        # the game is one that the new engine started.
        site.engine = b"\0asm 2"
        with mock.patch.object(FileReferee, "reads", (b"\0asm 2",)):
            played.play(summary)
            self.assertTrue(first.closed)
            self.assertEqual([referee.engine for referee in FileReferee.started], [b"\0asm 1", b"\0asm 2"])
            self.assertIs(game.referee, FileReferee.started[1])
            self.assertEqual([kind for kind, _ in site.sent], ["turns", "turns"])
            self.assertEqual(game.trouble, None)
            # A second game's copy, older too, doesn't fetch the engine again: this PC has it.
            other = dict(summary, id="g2222222222")
            second = played.games[other["id"]] = host.Game(other)
            second.referee = first.__class__.__new__(FileReferee)
            second.referee.engine, second.referee.closed = b"\0asm 1", False
            fetches = site.fetches
            played.play(other)
            self.assertEqual((site.fetches, second.referee.engine), (fetches, b"\0asm 2"))
        self.assertEqual(sum("the site's engine has changed" in line for line in said), 1)

    def test_an_engine_that_cant_read_a_game_and_hasnt_changed_is_a_problem_on_this_side(self):
        site = HostedSite()
        played, summary, game, said = self.hosted_game(site)
        with mock.patch.object(FileReferee, "reads", ()):
            played.play(summary)
            played.play(summary)
        self.assertEqual(len(said), 1)
        self.assertIn("unknown rule 'auto_capture'. Trying its turn again every 30 s", said[0])
        self.assertEqual(site.sent, [])
        # It asks the site for its engine with each try, so the turn is played once the site has another.
        self.assertEqual(site.fetches, 2)

    def test_it_goes_on_with_its_copy_of_the_engine_while_the_site_cant_send_it(self):
        site = HostedSite()
        played, summary, game, said = self.hosted_game(site)
        site.engine = None
        played.play(summary)
        self.assertEqual([referee.engine for referee in FileReferee.started], [b"\0asm 1"])
        self.assertEqual([kind for kind, _ in site.sent], ["turns"])


if __name__ == "__main__":
    unittest.main()
