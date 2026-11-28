"""Antigravity on a Google account in place of a Gemini API key.

Antigravity keeps an account's sign-in in the system keyring and nowhere
else. `login` has you sign in once, in a container that has a keyring of
its own, and saves what that left: the keyring's files and Antigravity's
state beside them, without its conversations and logs. A run then unpacks
that into its build container (Harness.authenticate).

The saved sign-in is a secret as a whole. It holds a Google token that is
good for more than Antigravity, and unlike a key it has no spending limit."""

import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

from . import tracks
from .harnesses import GOOGLE_TOKENS, KEYRING_ENV, Harness, error_message, failure_kind, start_keyring
from .sandbox import BenchmarkError, Docker, check_archive

DEFAULT = Path.home() / ".bitbath" / "agy-signin.tar"
KEYRING = ".local/share/keyrings"
# Antigravity gives a sign-in this long, so a link may have to be given again.
ATTEMPTS = 3
QUESTION = "Reply with the one word ready, and nothing else."
# Changes when a sign-in is stored in the keyring.
KEYRING_STATE = f"cat /home/bench/{KEYRING}/* 2> /dev/null | sha256sum"
# What of Antigravity's own directory isn't part of a sign-in: the hook file,
# which a run writes itself, what Antigravity unpacks from its own binary,
# and what a conversation leaves behind.
LEFT_OUT = ("config/hooks.json", "antigravity-cli/builtin", "antigravity-cli/updater", "antigravity-cli/conversations",
            "antigravity-cli/conversation_summaries.db*", "antigravity-cli/brain", "antigravity-cli/implicit",
            "antigravity-cli/log", "antigravity-cli/cli.log", "antigravity-cli/crashes")
COLLECT = ("set -e; rm -rf /tmp/signin; mkdir /tmp/signin; cd /home/bench; tar -cf - "
           + " ".join(f"--exclude='.gemini/{name}'" for name in LEFT_OUT)
           + f" {KEYRING} .gemini | tar -xf - -C /tmp/signin")
LOG_TAIL = "tail -n 25 /home/bench/.gemini/antigravity-cli/cli.log 2> /dev/null || true"

PASTE = """
Antigravity now prints a Google sign-in link.
  1. Open the link in your browser, and sign in with the account that has your Antigravity plan.
  2. The page then shows an authorization code. Copy it.
  3. Paste the code here and press Enter.
Antigravity waits 60 seconds for the code. If they run out, a new link follows, and
--interactive signs in without a time limit.
"""
INTERACTIVE = """
Antigravity now opens as it does on your own machine. Choose the Google sign-in, open the
link it shows in your browser, and paste the code it gives you back here. Once its prompt
box appears you are signed in: leave with /exit.
"""


def saved(auth_file=None):
    """Where the sign-in is saved: the path given, or the usual place."""
    return Path(auth_file).expanduser() if auth_file else DEFAULT


def archive(path):
    """A saved sign-in, checked to be one."""
    try:
        data = path.read_bytes()
    except OSError:
        raise BenchmarkError(f"no saved Antigravity sign-in at {path}: "
                             "run python benchmark.py login --track <track>") from None
    try:
        check_archive(data)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            names = [member.name for member in tar if member.isfile()]
    except (tarfile.TarError, EOFError):
        names = []
    if not any(f"{KEYRING}/" in name for name in names):
        raise BenchmarkError(f"{path} isn't a sign-in that `python benchmark.py login` saved")
    return data


def redact(text):
    for pattern in GOOGLE_TOKENS:
        text = pattern.sub(b"[REDACTED]", text.encode()).decode()
    return text


def sign_in(docker, image, interactive):
    """Has the user sign Antigravity in, in a container with a keyring and
    the open network that Google's sign-in needs. No model works in this
    one. Returns the sign-in as an archive."""
    name = docker.prefix + "-login"
    args = docker.base(name, network="bridge")
    for key, value in {**KEYRING_ENV, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}.items():
        args += ["--env", f"{key}={value}"]
    container = docker.start(name, args + [docker.image])
    try:
        docker.run(container, "sh", "-c", "command -v dbus-daemon dbus-send gnome-keyring-daemon > /dev/null")
    except BenchmarkError:
        raise BenchmarkError(
            f"{docker.image} was built before account sign-ins, and has no keyring. Rebuild it with the kit it "
            f"has, so that its entries and seasons stay valid: python benchmark.py build --track {image['track']} "
            f"--rev {image['kit_commit'][:12]}") from None
    start_keyring(docker, container)
    docker.run(container, "mkdir", "-p", "/tmp/login")
    before = docker.run(container, "sh", "-c", KEYRING_STATE)
    command = ["docker", "exec", "-it", "--workdir", "/tmp/login", container, "agy"]
    if not interactive:
        command += ["--print", QUESTION]
    print(INTERACTIVE if interactive else PASTE, flush=True)
    for attempt in range(1 if interactive else ATTEMPTS):
        if attempt:
            print("\nNo sign-in was stored, so here is a new link.\n", flush=True)
        subprocess.run(command)
        if docker.run(container, "sh", "-c", KEYRING_STATE) != before:
            break
    else:
        raise BenchmarkError("Antigravity stored no sign-in in the keyring, so there is nothing to save")
    docker.run(container, "sh", "-c", COLLECT)
    return docker.get(container, "/tmp/signin")


def check(docker, path, model=None):
    """Asks Antigravity one question on the saved sign-in, in a container
    made as a run's is: the same network, files and command."""
    harness = Harness("agy", model, account=True)
    reach = ", ".join(harness.hosts)
    print("Checking the sign-in in a container like a run's, which takes a minute.", flush=True)
    agent = docker.agent(hosts=harness.hosts, environment=harness.environment())
    harness.authenticate(docker, agent, path)
    command, stdin = harness.command(QUESTION)
    try:
        done = subprocess.run(["docker", "exec", "-i", "--workdir", "/workspace", agent, *command],
                              input=stdin.encode(), capture_output=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise BenchmarkError("Antigravity didn't answer within ten minutes") from None
    stdout, stderr = done.stdout.decode(errors="replace"), done.stderr.decode(errors="replace")
    if failure_kind(stdout, stderr, done.returncode):
        detail = error_message(stdout) or stderr.strip()[-1500:] or f"agy ended with code {done.returncode}"
        log = docker.run(agent, "sh", "-c", LOG_TAIL)
        raise BenchmarkError(f"the saved sign-in didn't work in a container that reaches only {reach}: "
                             + redact(detail) + (f"\nThe end of Antigravity's log:\n{redact(log)}" if log else ""))
    print(f"It works: Antigravity answered on your account, from a container that reaches only {reach}.")
    try:
        print("The models this account can run:\n" + docker.run(agent, "agy", "models", timeout=180))
    except BenchmarkError as e:
        print(f"Couldn't list the account's models: {e}")


def login(args):
    """Signs Antigravity in to a Google account and saves the sign-in for
    runs, then checks it. With --check, only checks the one that is saved."""
    track = tracks.load(args.track)
    path = saved(args.auth_file)
    image = args.image or tracks.image(track["name"])
    if args.check:
        archive(path)
    else:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise BenchmarkError("signing in needs a terminal: run this command in one yourself")
        with Docker(image) as docker:
            data = sign_in(docker, docker.preflight(track["name"]), args.interactive)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.chmod(path, 0o600)
        print(f"\nSaved the sign-in: {path}\n"
              "Keep that file to yourself. Whoever has it can use your Google account's cloud access.")
    with Docker(image) as docker:
        docker.preflight(track["name"])
        check(docker, path, args.model)
