"""A model that plays by hand through Codex, on a ChatGPT account's sign-in
in place of an API key (through.py).

`settings` and `plain` take Codex's own tools away and leave the game's,
which the model calls as it would over an API: there is no shell, no file,
and no JavaScript to call them from, which is how Codex has these models use
tools otherwise.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from .harnesses import PERMANENT_ERRORS
from .models import ModelError
from .seat import OWN
from .through import SEAT, Through, named, scrubbed
from .through import Room as AnyRoom

# Where Codex keeps its settings in the container.
HOME = "/home/bench/.codex"
# The port of the check's stand-in for the model, which only the container sees.
STANDIN = 8399
# What a model's entry in Codex's catalog is given, so that the model calls
# tools itself and has none of Codex's own. As Codex ships them, these models
# call tools from JavaScript that they write, look tools up by searching,
# edit files with a patch tool, and get one call a reply.
PLAIN = {"tool_mode": None, "supports_search_tool": False, "apply_patch_tool_type": None,
         "experimental_supported_tools": [], "use_responses_lite": False}
# Codex's features that give the model a tool, or text about one. All off.
OFF = ("shell_tool", "unified_exec", "view_image", "goals", "apps", "plugins", "image_generation", "browser_use",
       "computer_use", "tool_suggest", "sleep_tool", "hooks", "memories")
# Codex renews a sign-in that is more than about 8 days old before it goes
# on, and OpenAI says not to share one between jobs that run at once: a job
# that renews it first can leave the others' copies refused. Every room has
# a copy of this machine's sign-in. So a game isn't begun on one that was
# renewed this many days ago, which could come to that age while games are
# played. Younger than that, no room has a reason to renew it.
RENEWED = 7


def settings(model, effort, *, standin=False):
    """Codex's config.toml for a game. With `standin`, the same but for
    where the model is: the check's stand-in, inside the container."""
    named(model, effort)
    lines = [f'model = "{model}"']
    if effort:
        lines.append(f'model_reasoning_effort = "{effort}"')
    if standin:
        lines.append('model_provider = "standin"')
    lines += [
        'model_reasoning_summary = "none"',
        f'model_catalog_json = "{SEAT}/catalog.json"',
        # The briefing, in place of Codex's instructions to a coding agent.
        f'model_instructions_file = "{SEAT}/briefing.md"',
        # Nothing about the machine, its files, or what Codex may do on it.
        "include_environment_context = false",
        "include_permissions_instructions = false",
        "include_apps_instructions = false",
        "include_collaboration_mode_instructions = false",
        'web_search = "disabled"',
        "", "[agents]", "enabled = false",
        "", "[skills]", "include_instructions = false",
        "", "[skills.bundled]", "enabled = false",
        "", "[features]", *(f"{feature} = false" for feature in OFF),
        "", "[mcp_servers.game]", 'command = "python3"', f'args = ["{SEAT}/seat.py", "mcp", "{SEAT}"]',
        "startup_timeout_sec = 30", "tool_timeout_sec = 1800",
    ]
    if standin:
        lines += ["", "[model_providers.standin]", 'name = "standin"',
                  f'base_url = "http://127.0.0.1:{STANDIN}/v1"', 'wire_api = "responses"']
    return "\n".join(lines) + "\n"


def plain(catalog, model):
    """A catalog of the one model, as Codex is offered it but without the
    ways Codex has it use tools, and the efforts it is offered at. `catalog`
    is what `codex debug models` prints."""
    try:
        models = json.loads(catalog[catalog.index("{"):])["models"]
    except (ValueError, KeyError, TypeError):
        raise ModelError("Codex didn't list the models the sign-in is offered: " + scrubbed(catalog[-300:])) from None
    entry = next((entry for entry in models if entry.get("slug") == model), None)
    if entry is None:
        offered = ", ".join(sorted(str(entry.get("slug")) for entry in models))
        raise ModelError(f"the sign-in isn't offered {model} through this Codex. It is offered: {offered}")
    levels = entry.get("supported_reasoning_levels") or []
    efforts = [level.get("effort") for level in levels if isinstance(level, dict)]
    return {"models": [{**entry, **PLAIN}]}, efforts


def renewed(auth_file, now=None):
    """How many days ago a sign-in was last renewed, by what its file says,
    or None where the file doesn't say. Nothing else of the file is used."""
    try:
        stamp = json.loads(Path(auth_file).read_text(encoding="utf-8")).get("last_refresh")
        then = datetime.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (OSError, ValueError, AttributeError):
        return None
    return ((now or datetime.now(timezone.utc)) - then).total_seconds() / 86400


class Codex(Through):
    """The model behind Codex, a turn at a time."""

    provider, name = "codex", "Codex"
    own, windows, permanent = frozenset(OWN), ("primary", "secondary"), PERMANENT_ERRORS


class Room(AnyRoom):
    """The container a game's Codex runs in, with a copy of this machine's
    sign-in."""

    name = "Codex"

    def __init__(self, track, model, effort, auth_file=None):
        super().__init__(track, model, effort)
        self.auth_file = auth_file

    def access(self):
        from .harnesses import Harness
        from .run import credentials_for
        from .sandbox import BenchmarkError
        self.harness, (_, self.auth_file, self.secrets) = credentials_for(Harness("codex", self.model, self.effort),
                                                                          self.auth_file, account=True)
        age = renewed(self.auth_file)
        if age is not None and age >= RENEWED:
            raise BenchmarkError(f"the sign-in in {self.auth_file} was last renewed {age:.0f} days ago. Codex renews "
                                 "one at about 8 days, and a renewal in a game's container can leave this machine's "
                                 "copy, and every other game's, with a sign-in that no longer works. Sign in again "
                                 "with `codex login`, then run this again")

    def furnish(self, docker, image):
        from .sandbox import ROOT, archive_of
        container = docker.agent(hosts=self.harness.hosts, environment={}, kit=False)
        self.harness.authenticate(docker, container, self.auth_file)
        version = docker.run(container, "codex", "--version").split()[-1]
        # Asked before the game's settings are there, which name a catalog of their own.
        listed = docker.run(container, "codex", "debug", "models", timeout=180)
        for secret in self.secrets:
            listed = listed.replace(secret, "[secret]")
        catalog, efforts = plain(listed, self.model)
        if self.effort and efforts and self.effort not in efforts:
            raise ModelError(f"{self.model} isn't offered at effort {self.effort} through this Codex. "
                             f"It is offered at: {', '.join(efforts)}")
        docker.put(container, archive_of({
            "seat.py": (ROOT / "bench" / "seat.py").read_bytes(),
            "catalog.json": json.dumps(catalog).encode(),
            "check/config.toml": settings(self.model, self.effort, standin=True).encode(),
        }), SEAT)
        # This too before the game's settings are there: they name a briefing that comes with the game.
        said = docker.run(container, "python3", f"{SEAT}/seat.py", "limits", SEAT, timeout=180)
        try:
            self.limits = json.loads(said.splitlines()[-1])
        except (ValueError, IndexError):
            pass
        docker.run(container, "sh", "-c", f"umask 077; cat > {HOME}/config.toml",
                   input_bytes=settings(self.model, self.effort).encode())
        offered = self.checked(docker.run(container, "python3", f"{SEAT}/seat.py", "check", SEAT, timeout=240))
        self.container = container
        self.about = {"version": version, "image": image["id"], "sign_in": str(self.auth_file), "offered": offered,
                      "efforts": efforts}
