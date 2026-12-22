"""OpenCode playing by hand on an OpenRouter API key."""

import getpass
import json
import math
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request

from . import harnesses
from .models import opener
from .sandbox import ROOT, BenchmarkError, archive_of
from .through import SEAT, Through
from .through import Room as AnyRoom

KEY = "OPENROUTER_API_KEY"
API = "https://openrouter.ai/api/v1"
MODEL = re.compile(r"openrouter/[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*(?::[a-z0-9_-]+)?")
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "default")


def validate(model, effort):
    if not MODEL.fullmatch(model) or model.endswith((":batch", ":online")) or model == "openrouter/openrouter/auto":
        raise BenchmarkError("Use a specific OpenRouter chat model, e.g. openrouter/deepseek/deepseek-v4.1-flash")
    if effort is not None and effort not in EFFORTS:
        raise BenchmarkError(f"OpenRouter effort must be one of {', '.join(EFFORTS)}")


def fetch(resource, key=None):
    """Fixed endpoints only. Don't expose response bodies or authentication headers."""
    headers = {"Authorization": "Bearer " + key} if key else {}
    try:
        with opener().open(Request(f"{API}/{resource}", headers=headers), timeout=15) as response:
            return json.load(response)["data"]
    except HTTPError as error:
        raise BenchmarkError(f"OpenRouter /{resource} returned HTTP {error.code}. "
                             f"Check {KEY} and OpenRouter access.") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise BenchmarkError(f"Cannot read OpenRouter /{resource}. Check connectivity and try again.") from None


def profile(model, effort, prices=None):
    """Read the current catalog once per run. Its rates are per token."""
    slug = model.removeprefix("openrouter/")
    item = next((row for row in fetch("models") if row.get("id") == slug), None)
    if not item:
        raise BenchmarkError(f"OpenRouter has no model {slug}. Check its exact ID at https://openrouter.ai/models")
    supported = set(item.get("supported_parameters") or [])
    if effort != "default" and not supported.intersection({"reasoning", "reasoning_effort"}):
        raise BenchmarkError(f"{slug} does not advertise reasoning controls. Use -Effort default to omit them.")
    if not prices:
        rates = item.get("pricing") or {}
        try:
            prices = {name: float(rates[field]) * 1_000_000 for name, field in
                      (("input", "prompt"), ("output", "completion"), ("cached", "input_cache_read"),
                       ("written", "input_cache_write")) if field in rates}
        except (ValueError, TypeError):
            prices = {}
    if not {"input", "output"} <= prices.keys() or not all(math.isfinite(n) and n >= 0 for n in prices.values()):
        raise BenchmarkError(f"No usable token prices for {slug}. Give --prices IN,OUT in dollars per million tokens.")
    mode = "json_schema" if "structured_outputs" in supported else "json_object" if "response_format" in supported else None
    return prices, mode


def usage(key):
    info = fetch("key", key)
    if not isinstance(info, dict) or type(info.get("usage")) not in (int, float) or not math.isfinite(info["usage"]):
        raise BenchmarkError("OpenRouter did not report usage for this key")
    return info["usage"]


class Router:
    """One run's credentials and key-wide usage meter. Canceled requests
    may be billed even though no response with a token count reached us."""

    def __init__(self, model, effort, prices=None):
        from .play import provider_key
        validate(model, effort)
        self.prices, self.mode = profile(model, effort, prices)
        self.key = provider_key(KEY)
        prompt = not self.key and sys.stdin.isatty() and sys.stdout.isatty()
        if prompt:
            self.key = getpass.getpass(f"OpenRouter API key (saved in {harnesses.KEYS_FILE} after validation): ").strip()
        if not self.key:
            raise BenchmarkError(f"OpenCode needs {KEY}. Set it or run from a terminal to enter it privately.")
        self.initial = usage(self.key)
        if prompt:
            harnesses.save_key(KEY, self.key, harnesses.KEYS_FILE)
        self.last, self.spent = time.monotonic(), 0.0

    def cost(self, estimate, *, refresh=False):
        if refresh or time.monotonic() - self.last >= 30:
            self.spent = max(self.spent, usage(self.key) - self.initial)
            self.last = time.monotonic()
        return max(estimate, self.spent)


class OpenCode(Through):
    provider, name = "opencode", "OpenCode"


class Room(AnyRoom):
    name = OpenCode.name

    def __init__(self, track, model, effort, router):
        super().__init__(track, model, effort)
        self.router = router

    def furnish(self, docker, image):
        validate(self.model, self.effort)
        harness = harnesses.Harness("opencode", self.model, self.effort)
        # No build-agent settings, no provider keys and no starter kit.
        environment = {k: v for k, v in harness.environment().items()
                       if k.startswith("OPENCODE_") and k != "OPENCODE_CONFIG_CONTENT"}
        container = docker.agent(hosts=harness.hosts, environment=environment, kit=False)
        version = docker.run(container, "opencode", "--version").strip()
        files = {name: (ROOT / "bench" / name).read_bytes() for name in ("seat.py", "opencode_seat.py")}
        files["game.json"] = json.dumps(dict(model=self.model, effort=self.effort, mode=self.router.mode)).encode()
        docker.put(container, archive_of(files), SEAT)
        offered = self.checked(docker.run(container, "python3", f"{SEAT}/opencode_seat.py", "check", SEAT, timeout=220))
        # The subprocess reads its key from a private file on the room's tmpfs.
        docker.run(container, "sh", "-c", f"umask 077 && cat > {SEAT}/key", input_bytes=self.router.key.encode())
        self.container = container
        self.about = {"version": version, "image": image["id"], "sign_in": KEY, "offered": offered}
