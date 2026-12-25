"""Run the PowerShell entry point with a recorder in place of the benchmark."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from bench import play
from bench.sandbox import ROOT
from bench.test_play import arguments


class RunEval(unittest.TestCase):
    @unittest.skipUnless(shutil.which("python") and (shutil.which("pwsh") or shutil.which("powershell")),
                         "needs PowerShell and python on PATH")
    def test_powershell(self):
        for shell in filter(None, map(shutil.which, ("pwsh", "powershell"))):
            with self.subTest(shell=shell), tempfile.TemporaryDirectory(prefix="eval test ") as tmp:
                root = Path(tmp)
                shutil.copy(ROOT / "runeval.ps1", root)
                log = root / "calls.jsonl"
                (root / "benchmark.py").write_text(
                    'import json, sys\nwith open("calls.jsonl", "a") as f: print(json.dumps(sys.argv[1:]), file=f)\n'
                    'if "fake-error" in sys.argv: sys.exit(9)\n', encoding="utf-8")
                work = root / "subdir"
                work.mkdir()

                def run(options, fail=False):
                    command = ("$ErrorActionPreference = 'Stop'\n$start = (Get-Location).Path\n"
                               "try { & ../runeval.ps1 " + options + " }\n"
                               "catch { if ((Get-Location).Path -ne $start) { exit 2 }; Write-Output $_; exit 1 }\n"
                               "if ((Get-Location).Path -ne $start) { exit 2 }\nexit 0")
                    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                                            cwd=work, env=play.environment("OPENAI_API_KEY", None),
                                            capture_output=True, timeout=20)
                    self.assertEqual(result.returncode, int(fail), (options, result.stdout, result.stderr))

                run("-Model 'opus-5.6' 4 -WhatIf")
                run("-Model 'neon' 4 -WhatIf")
                run("-Model 'openrouter/deepseek/deepseek-v4.1-flash' 2 -WhatIf")
                run("-Model 'vendor/model' 2 -MaxPlan 10", fail=True)
                run("-Model 'vendor/model' 1 -MaxCost 0", fail=True)
                run("-Model 'neon' 1 -MaxCost 2", fail=True)
                run("-Model 'gemini-4-neon-high' 1 -Effort medium", fail=True)
                run("-Model 'carbon-medium' 1 -Effort high", fail=True)
                run("-Model 'opus-5.6','sonnet-5.5' 4", fail=True)
                run("-Model 'opus-5.6' 0", fail=True)
                self.assertFalse(log.exists())
                run("-Model 'opus-5.6' 4")
                run("-Model 'luna' 1 -NoPublish -Against naval,brigantine -Effort xhigh -MaxPlan 30 -StopAtMaxPlan")
                run("-Model 'neon' 4")
                run("-Model 'gemini-4-neon-xhigh' 1 -NoPublish")
                run("-Model 'carbon' 4")
                run("-Model 'Gemini-4-Carbon-Medium' 2 -NoPublish")
                run("-Model 'google/gemini-4-carbon' 4")
                run("-Model 'deepseek/deepseek-v4.1-flash' 4")
                run("-Model 'openrouter/openai/gpt-oss-120b:free' 2 -Effort low -MaxCost 1.25 -NoPublish")
                run("-Model 'fake-error' 1", fail=True)
                calls = [json.loads(line) for line in log.read_text().splitlines()]
                self.assertEqual([call[0] for call in calls], ["play"] * 10)
                opus, luna, neon, xhigh, carbon, medium, google, router, free, _ = (arguments(*call[1:]) for call in calls)
                self.assertEqual(vars(router), {**vars(opus), "model": "openrouter/deepseek/deepseek-v4.1-flash",
                                                "provider": "openrouter", "account": False, "max_plan": None, "max_cost": 5})
                self.assertEqual(play.provider_of(router), "opencode")
                self.assertEqual(vars(google), {**vars(router), "model": "openrouter/google/gemini-4-carbon"})
                self.assertEqual(play.provider_of(google), "opencode")
                self.assertEqual((free.model, free.effort, free.max_cost, free.publish_each, free.max_games),
                                 ("openrouter/openai/gpt-oss-120b:free", "low", 1.25, False, 2))
                self.assertEqual(vars(neon), {**vars(opus), "model": "gemini-4-neon", "effort": "medium"})
                self.assertEqual(play.provider_of(neon), "agy")
                self.assertEqual((xhigh.model, xhigh.effort, xhigh.publish_each), ("gemini-4-neon", "xhigh", False))
                self.assertEqual(vars(carbon), {**vars(opus), "model": "gemini-4-carbon"})
                self.assertEqual(play.provider_of(carbon), "agy")
                self.assertEqual(vars(medium), {**vars(carbon), "effort": "medium", "max_games": 2, "publish_each": False})
                self.assertEqual((opus.model, play.provider_of(opus), opus.effort, opus.max_games),
                                 ("claude-opus-5-6", "claude-code", "high", 4))
                self.assertTrue(opus.account and opus.rated and opus.matchmake and opus.publish_each)
                self.assertEqual((opus.league, opus.max_plan, opus.at_once, opus.against), ("minute", 50, 1, None))
                self.assertFalse(luna.publish_each)
                self.assertEqual((luna.model, luna.effort, luna.against, luna.max_games, luna.max_plan, luna.at_max_plan),
                                 ("gpt-6-luna", "xhigh", "naval,brigantine", 1, 30, "stop"))
