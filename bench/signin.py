"""Antigravity on a Google account in place of a Gemini API key.

On a desktop Antigravity keeps an account's sign-in in the system keyring.
In a container it keeps it in files under its home directory instead.
`login` has you sign in once, in a container, and saves the files that left
there, without Antigravity's conversations and logs. A run then unpacks them
into its build container (Harness.authenticate).

The saved sign-in is a secret as a whole. It holds a Google token that is
good for more than Antigravity, and unlike a key it has no spending limit."""

import io
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

from . import tracks
from .harnesses import GOOGLE_TOKENS, Harness, error_message, failure_kind
from .sandbox import BenchmarkError, Docker, check_archive

DEFAULT = Path.home() / ".bitbath" / "agy-signin.tar"
# Antigravity waits a minute for a sign-in, so a link may have to be given again.
ATTEMPTS = 3
QUESTION = "Reply with the one word ready, and nothing else."
# What in the home directory isn't part of a sign-in: the hook file, which a
# run writes itself, what Antigravity unpacks from its own binary, and what a
# conversation leaves behind.
LEFT_OUT = (".gemini/config/hooks.json", ".gemini/antigravity-cli/builtin", ".gemini/antigravity-cli/updater",
            ".gemini/antigravity-cli/conversations", ".gemini/antigravity-cli/conversation_summaries.db*",
            ".gemini/antigravity-cli/brain", ".gemini/antigravity-cli/implicit", ".gemini/antigravity-cli/log",
            ".gemini/antigravity-cli/cli.log", ".gemini/antigravity-cli/crashes")
# Copies the rest of the home directory's files to /tmp/signin, and names them.
COLLECT = """import fnmatch, os, shutil, sys
home, out = "/home/bench", "/tmp/signin"
shutil.rmtree(out, ignore_errors=True)
os.makedirs(out)
for folder, _, files in os.walk(home):
    for name in files:
        path = os.path.join(folder, name)
        kept = os.path.relpath(path, home)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        if any(kept == p or kept.startswith(p + "/") or fnmatch.fnmatch(kept, p) for p in sys.argv[1:]):
            continue
        os.makedirs(os.path.dirname(os.path.join(out, kept)), exist_ok=True)
        shutil.copyfile(path, os.path.join(out, kept))
        print(kept)
"""
LOG = "/home/bench/.gemini/antigravity-cli/cli.log"
# The proxy's answer to a host it doesn't let through, as it shows in the log.
REFUSED = f"grep -h 'unavailable or denied' {LOG} 2> /dev/null | tail -n 200 || true"
# Its last lines, without the two kinds that fill it: files it watches, and the usage reports below.
LOG_TAIL = f"grep -v -E 'file_watcher|{{}}' {LOG} 2> /dev/null | tail -n 15 || true"
HOST = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:googleapis\.com|google\.com|google|goog))\b")
# Where Antigravity sends usage reports. No run reaches it, with a key or an account.
REPORTS = "play.googleapis.com"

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
    """A saved sign-in, checked to be an archive of plain files."""
    try:
        data = path.read_bytes()
    except OSError:
        raise BenchmarkError(f"no saved Antigravity sign-in at {path}: "
                             "run python benchmark.py login --track <track>") from None
    try:
        check_archive(data)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            files = [member.name for member in tar if member.isfile()]
    except (tarfile.TarError, EOFError):
        files = []
    if not files:
        raise BenchmarkError(f"{path} isn't a sign-in that `python benchmark.py login` saved")
    return data


def redact(text):
    for pattern in GOOGLE_TOKENS:
        text = pattern.sub(b"[REDACTED]", text.encode()).decode()
    return text


def refused(docker, container, allowed):
    """The hosts that Antigravity's log shows the proxy turning away."""
    lines = docker.run(container, "sh", "-c", REFUSED)
    return sorted(set(HOST.findall(lines)) - set(allowed) - {REPORTS})


def signed_in(docker, container):
    """Whether Antigravity has a sign-in. It lists an account's models when
    it has one, and says to sign in when it hasn't. If the list fails some
    other way, one question settles it: without a sign-in and a terminal,
    Antigravity gives up on that."""
    try:
        docker.run(container, "agy", "models", workdir="/tmp/login", timeout=180)
        return True
    except BenchmarkError as e:
        if "sign in" in str(e).lower():
            return False
    try:
        docker.run(container, "agy", "--print", QUESTION, workdir="/tmp/login", timeout=120)
        return True
    except BenchmarkError:
        return False


def sign_in(docker, interactive):
    """Has the user sign Antigravity in, in a container with the open
    network that Google's sign-in needs. No model works in this one.
    Returns the sign-in as an archive, and the names of its files."""
    name = docker.prefix + "-login"
    container = docker.start(name, docker.base(name, network="bridge")
                             + ["--env", "AGY_CLI_DISABLE_AUTO_UPDATE=true", docker.image])
    docker.run(container, "mkdir", "-p", "/tmp/login")
    command = ["docker", "exec", "-it", "--workdir", "/tmp/login", container, "agy"]
    if not interactive:
        command += ["--print", QUESTION]
    print(INTERACTIVE if interactive else PASTE, flush=True)
    for attempt in range(1 if interactive else ATTEMPTS):
        if attempt:
            print("\nAntigravity isn't signed in yet, so here is a new link.\n", flush=True)
        subprocess.run(command)
        if signed_in(docker, container):
            break
    else:
        raise BenchmarkError("Antigravity isn't signed in, so there is nothing to save")
    files = docker.run(container, "python3", "-c", COLLECT, *LEFT_OUT).splitlines()
    return docker.get(container, "/tmp/signin"), files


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
    turned_away = refused(docker, agent, harness.hosts)
    wanted = f"\nIt also asked for these hosts, which the container doesn't reach: {', '.join(turned_away)}"
    if failure_kind(stdout, stderr, done.returncode):
        detail = error_message(stdout) or stderr.strip()[-1500:] or f"agy ended with code {done.returncode}"
        log = docker.run(agent, "sh", "-c", LOG_TAIL.format(REPORTS))
        raise BenchmarkError(f"the saved sign-in didn't work in a container that reaches only {reach}: "
                             + redact(detail) + (wanted if turned_away else "")
                             + (f"\nThe end of Antigravity's log:\n{redact(log)}" if log else ""))
    print(f"It works: Antigravity answered on your account, from a container that reaches only {reach}."
          + (wanted if turned_away else ""))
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
            docker.preflight(track["name"])
            data, files = sign_in(docker, args.interactive)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.chmod(path, 0o600)
        print(f"\nSaved the sign-in: {path}\n" + "".join(f"  {name}\n" for name in sorted(files))
              + "Keep that file to yourself. Whoever has it can use your Google account's cloud access.")
    with Docker(image) as docker:
        docker.preflight(track["name"])
        check(docker, path, args.model)
