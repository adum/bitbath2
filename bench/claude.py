"""A model that plays by hand through Claude Code, on a Claude account's
sign-in in place of an API key (through.py). `claude_seat.py` is the half
inside the container: it starts Claude Code with the game's tools alone.

The sign-in is a token that Claude Code makes for use away from a browser
(`claude setup-token`), good for a year and for asking the models on the
account's plan. `python benchmark.py login --claude` (`login` here) has you
make one, and keeps it with the providers' keys. It goes into the game's
container as an environment variable, and nowhere else.

What differs from Codex:

- Claude Code keeps no list of the models an account has, and hears how much
  of the plan is used only with a model's reply. So a room opens with one
  small request to the model itself, which takes a sliver of the plan.
- Each reply is held to the tokens that the turn had when it began.
- An account can have usage credits, which pay for what its plan doesn't
  cover, and Claude Code doesn't ask before it uses them when nobody is at
  the keyboard. A game stops rather than cost money.
"""

import json
import subprocess
import sys
import webbrowser

from .models import ModelError
from .through import SEAT, Through, named, scrubbed
from .through import Room as AnyRoom

TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"
# What making a token takes: where Claude Code trades the code from the page
# for one, and where it reads whose it is. A page can be gone back to a few times.
SIGN_IN_HOSTS, ATTEMPTS = ["platform.claude.com", "api.anthropic.com"], 3
# The model that a sign-in is tried on.
SMALLEST = "claude-haiku-5-5"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# What Claude Code says when a limit of the plan is reached, and the words for
# the other trouble that going on won't end: its own names for the kinds of
# error, and what it says where only usage credits would do.
SPENT = ("ve hit your", "ve reached your")
PERMANENT = SPENT + (
    "authentication_failed", "oauth_org_not_allowed", "account_on_hold", "billing_error", "model_not_found",
    "invalid_request", "usage credits", "out of usage", "spend limit", "disabled for your org")


class Claude(Through):
    """The model behind Claude Code, a turn at a time."""

    provider, name = "claude-code", "Claude Code"
    permanent = PERMANENT


class Room(AnyRoom):
    """The container a game's Claude Code runs in, with the account's token."""

    name = "Claude Code"

    def access(self):
        from .play import provider_key
        from .sandbox import BenchmarkError
        named(self.model, self.effort)
        if self.effort and self.effort not in EFFORTS:
            raise BenchmarkError(f"Claude Code has the efforts {', '.join(EFFORTS)}, and not {self.effort}")
        self.token = provider_key(TOKEN)
        if not self.token:
            raise BenchmarkError("a game through Claude Code needs your Claude account's sign-in, and there is none: "
                                 f"run python benchmark.py login --track {self.track} --claude")

    def furnish(self, docker, image):
        from .harnesses import PROVIDERS
        from .sandbox import ROOT, archive_of
        container = docker.agent(hosts=PROVIDERS["anthropic"][0], environment={TOKEN: self.token}, kit=False)
        version = docker.run(container, "claude", "--version").split()[0]
        files = {name: (ROOT / "bench" / name).read_bytes() for name in ("seat.py", "claude_seat.py")}
        files["game.json"] = json.dumps({"model": self.model, "effort": self.effort}).encode()
        docker.put(container, archive_of(files), SEAT)
        seat = ("python3", f"{SEAT}/claude_seat.py")
        offered = self.checked(docker.run(container, *seat, "check", SEAT, timeout=240))
        # Only once that has passed is the model itself asked, with what is now known to be safe.
        trial = self.said("the trial", docker.run(container, *seat, "trial", SEAT, timeout=480))
        self.limits = trial.get("limits") or {}
        if not trial.get("answered"):
            trouble = scrubbed(trial.get("trouble"))
            if not any(word in trouble.lower() for word in SPENT):
                raise ModelError(f"{self.model} can't be played through Claude Code on this sign-in: {trouble}")
            self.spent = trouble
        self.container = container
        self.about = {"version": version, "image": image["id"], "sign_in": TOKEN, "offered": offered}


PAGE = """
Claude's sign-in page opens in your browser now. If it doesn't, open this address yourself:

{address}

  1. Sign in there with the account that has your Claude plan, and allow it.
  2. The page then shows a code. Copy it.
  3. Paste the code here and press Enter.
"""


def sign_in(docker):
    """Has the user sign Claude Code in, and returns the token that it makes.
    It runs in a container like a game's, which reaches only what that takes."""
    from .sandbox import ROOT, BenchmarkError, archive_of
    container = docker.agent(hosts=SIGN_IN_HOSTS, environment={}, kit=False)
    docker.put(container, archive_of({"setup_token.py": (ROOT / "bench" / "setup_token.py").read_bytes()}), SEAT)
    command = ["docker", "exec", "-i", container, "python3", f"{SEAT}/setup_token.py"]
    for attempt in range(ATTEMPTS):
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8") as process:
            def hear():
                return json.loads(process.stdout.readline() or '{"is": "trouble", "said": "nothing: it ended"}')

            message = hear()
            if message["is"] == "address":
                print(PAGE.format(address=message["address"]), flush=True)
                webbrowser.open(message["address"])
                code = ""
                while not code.strip():
                    try:
                        code = input("The code: ")
                    except EOFError:
                        raise KeyboardInterrupt from None
                process.stdin.write(json.dumps({"code": code}) + "\n")
                process.stdin.flush()
                message = hear()
        if message["is"] == "token":
            return message["token"]
        print(f"\nThat didn't work. Claude Code said: {scrubbed(message.get('said'))}"
              + ("\nHere is a new page, with a code of its own." if attempt < ATTEMPTS - 1 else ""), flush=True)
    raise BenchmarkError("Claude Code isn't signed in, so there is nothing to save")


def login(args):
    """Signs Claude Code in to a Claude account, keeps the sign-in with the
    providers' keys, and tries it. With --check, only tries the one there is."""
    from . import tracks
    from .harnesses import KEYS_FILE, save_key
    from .play import window
    from .sandbox import BenchmarkError, Docker
    if args.interactive or args.auth_file or args.image:
        raise BenchmarkError("--interactive, --auth-file and --image are for signing in to Antigravity, not to Claude")
    if not args.check:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise BenchmarkError("signing in needs a terminal: run this command in one yourself")
        with Docker(tracks.image(args.track), cpus=2, memory="2g") as docker:
            docker.preflight(args.track)
            token = sign_in(docker)
        save_key(TOKEN, token, KEYS_FILE)
        print(f"\nSaved the sign-in in {KEYS_FILE}, as {TOKEN}. It is good for a year.\n"
              "Keep that file to yourself. Whoever has it can use your Claude plan.")
    model = args.model or SMALLEST
    print(f"Trying the sign-in with a small question to {model}, which takes a sliver of the plan.", flush=True)
    with Room(args.track, model, None) as room:
        used = [f"{limit['used_percent']:g}% of the plan's {window(limit['window_minutes'], name)}"
                for name, limit in room.limits.items()]
        print(f"The sign-in works, but the plan has nothing left for now: {room.spent}" if room.spent else
              f"It works: {model} answered through Claude Code {room.about['version']}."
              + (f" Used so far: {', '.join(used)}." if used else ""))
