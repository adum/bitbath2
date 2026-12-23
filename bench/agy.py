"""Playing by hand on a saved Antigravity account in the track's image."""

import json
import sys

from . import signin, tracks
from .harnesses import AGY_TOKEN, RESTORE_SIGNIN, Harness, agy_hooks, agy_settings
from .models import ModelError
from .sandbox import ROOT, BenchmarkError, archive_of
from .through import SEAT, Through, named
from .through import Room as AnyRoom

EFFORTS = {
    "gemini-4-carbon": ("low", "medium", "high"),
    "gemini-4-neon": ("low", "medium", "high", "xhigh"),
}


def validate(model, effort):
    named(model, effort)
    if model not in EFFORTS:
        raise ModelError("For Antigravity use --model gemini-4-carbon or --model gemini-4-neon "
                         "with --effort high --account")
    if effort is not None and effort not in EFFORTS[model]:
        raise ModelError(f"Choose an effort for {model} from {', '.join(EFFORTS[model])}. You selected {effort!r}.")


class Antigravity(Through):
    provider, name = "agy", "Antigravity"


class Room(AnyRoom):
    name = Antigravity.name

    def __init__(self, track, model, effort, auth_file=None):
        super().__init__(track, model, effort)
        self.path = signin.saved(auth_file)
        self.default_login = not auth_file

    def access(self):
        validate(self.model, self.effort)
        if self.effort is None:
            raise ModelError(f"Antigravity needs an effort for {self.model}.")
        if self.default_login and not self.path.exists() and sys.stdin.isatty() and sys.stdout.isatty():
            print("Sign in once to use your Antigravity account. The saved sign-in includes Google Cloud access.",
                  flush=True)
            signin.save(self.track, tracks.image(self.track), self.path, interactive=True)
        if not self.path.is_file():
            raise BenchmarkError(f"No Antigravity sign-in at {self.path}. Run "
                                 f"python benchmark.py login --track {self.track} --interactive")
        self.signin = signin.archive(self.path)

    def furnish(self, docker, image):
        harness = Harness("agy", self.model, self.effort, account=True)
        container = docker.agent(hosts=harness.hosts, environment=harness.environment(), kit=False)
        version = docker.run(container, "agy", "--version").strip()
        files = {name: (ROOT / "bench" / name).read_bytes() for name in ("seat.py", "agy_seat.py")}
        settings = dict(model=self.model, effort=self.effort, settings=agy_settings(account=True))
        files["game.json"] = json.dumps(settings).encode()
        docker.put(container, archive_of(files), SEAT)
        seat = ("python3", f"{SEAT}/agy_seat.py")
        agy_hooks(docker, container, f"python3 {SEAT}/agy_seat.py policy {SEAT}")
        # First exercise the actual CLI against a local stand-in, without the Google sign-in.
        offered = self.checked(docker.run(container, *seat, "check", SEAT, timeout=240))
        docker.run(container, "python3", "-c", RESTORE_SIGNIN, AGY_TOKEN, input_bytes=self.signin)
        self.signin = None
        quota = self.said("the quota check", docker.run(container, *seat, "limits", SEAT))
        if not quota.get("limits"):
            raise ModelError(f"Antigravity could not read your Gemini quota. Check the saved sign-in with "
                             f"python benchmark.py login --track {self.track} --check --model {self.model}-{self.effort}")
        self.limits = quota["limits"]
        self.container = container
        self.about = {"version": version, "image": image["id"], "sign_in": str(self.path), "offered": offered}
