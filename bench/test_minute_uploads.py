"""Minute upload jobs, with the Docker games and the remote site replaced."""

import hashlib
import io
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from bench import guests, host, minute, minute_uploads, uploads
from bench.sandbox import BenchmarkError


class MinuteUploads(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(uploads, "WORK", Path(root.name)))
        (uploads.WORK / "minute").mkdir()
        stack.enter_context(mock.patch.object(uploads, "say"))
        self.site = uploads.Site("http://test", "runner")
        self.upload = dict(id="id", name="otter", version=2, guest="otter-v2", league="minute", run="python bot.py")
        self.files = self.archive("bot/bot.py")
        self.status, self.games = [], {}
        self.site.call = self.call

    def archive(self, name):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr(name, "import bitbath")
        self.upload["sha256"] = hashlib.sha256(data.getvalue()).hexdigest()
        return data.getvalue()

    def call(self, path, data=None, raw=False):
        if path == minute.RUNNER_GAMES:
            return {"names": list(self.games)}
        if path.endswith("/archive"):
            self.assertTrue(raw)
            return self.files
        self.assertEqual(data["league"], "minute")
        if path == "/api/runner/uploads/id":
            self.status.append(data["status"])
        else:
            self.assertEqual(path, "/api/runner/uploads/id/game")
            game, = data["games"]
            self.assertNotIn(game["name"], self.games)
            self.games[game["name"]] = game

    def test_queue_does_not_take_jobs_from_a_legacy_site(self):
        with mock.patch.object(self.site, "call", return_value={"uploads": [{"guest": "old-v1"}]}) as get:
            self.assertEqual(self.site.uploads("waiting", league="minute"), [])
            get.assert_called_once_with("/api/runner/uploads?league=minute&status=waiting")
            self.assertEqual(self.site.uploads("waiting"), [{"guest": "old-v1"}])

    def test_build_inputs_and_archive_limits(self):
        bot = minute_uploads.UploadedBot(self.upload, self.files)
        self.assertEqual(host.manifest(bot.archive), ("python bot.py", None))
        self.assertTrue((uploads.WORK / "otter-v2" / "bot" / "bitbath.py").is_file())
        with mock.patch.object(guests, "MAX_BYTES", 2), self.assertRaises(BenchmarkError):
            minute_uploads.UploadedBot(self.upload, self.files)
        with self.assertRaises(BenchmarkError):
            minute_uploads.UploadedBot(self.upload, b"incorrect")
        with self.assertRaises(BenchmarkError):
            minute_uploads.UploadedBot(self.upload, self.archive("../escape.py"))

    def test_resume_skips_published_games_and_retries_a_saved_result(self):
        played = []

        def match(binary, bot, label, other, side, seed, name):
            played.append((other, side, seed))
            return dict(name=name, winner=1, reason="elimination", round=20)

        def offline(path, *args, **kwargs):
            if path.endswith("/game") and len(self.games) == 1:
                raise BenchmarkError("offline")
            return self.call(path, *args, **kwargs)

        with mock.patch.object(minute_uploads, "match", match):
            with mock.patch.object(self.site, "call", offline), self.assertRaisesRegex(BenchmarkError, "offline"):
                minute_uploads.play_upload(self.site, self.upload, "runner", 1)
            self.assertEqual(len(self.games), 1)
            self.assertEqual(self.status[-1], "playing")
            minute_uploads.play_upload(self.site, self.upload, "runner", 1)
        self.assertEqual(played, [(other, side, 8411) for side in (1, 2) for other in minute.ORDER])
        self.assertEqual(len(self.games), 2 * len(minute.ORDER))
        self.assertEqual(self.status[-1], "rated")

    def test_bad_build_or_first_game_forfeit_fails_without_a_fast_check_or_rating(self):
        with mock.patch.object(uploads, "docker_ready", return_value=True), \
                mock.patch.object(minute_uploads, "match", side_effect=[
                    minute_uploads.BuildError("no bot.toml"), dict(winner=2, reason="crash", round=1)]):
            for _ in range(2):
                minute_uploads.play_upload(self.site, self.upload, "runner", 1)
                self.assertEqual(self.status[-1], "failed")
                self.assertFalse(self.games)
