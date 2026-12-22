"""Antigravity on a Google account in place of a Gemini API key.

On a desktop Antigravity keeps an account's sign-in in the system keyring.
In a container it keeps it in one file under its home directory instead.
`login` has you sign in once, in a container, and saves that file. A run
then puts it in its build container (Harness.authenticate).

The saved sign-in is a secret. It is a Google token that is good for more
than Antigravity, and unlike a key it has no spending limit."""

import io
import os
import posixpath
import re
import subprocess
import sys
import tarfile
from pathlib import Path

from . import tracks
from .harnesses import AGY_TOKEN, GOOGLE_TOKENS, Harness, error_message, failure_kind
from .sandbox import BenchmarkError, Docker, check_archive

DEFAULT = Path.home() / ".bitbath" / "agy-signin.tar"
# Antigravity waits a minute for a sign-in, so a link may have to be given again.
ATTEMPTS = 3
QUESTION = "Reply with the one word ready, and nothing else."
# Copies the sign-in's file, named by $1, to a directory of its own.
COLLECT = ('set -e; rm -rf /tmp/signin; mkdir -p "/tmp/signin/$(dirname "$1")"; '
           'cp "/home/bench/$1" "/tmp/signin/$1"')
# The home directory's files, apart from what Antigravity unpacks from itself.
HOME_FILES = "cd /home/bench && find . -type f -not -path './.gemini/antigravity-cli/builtin/*' | sort | head -n 60"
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
    """A saved sign-in, checked to be an archive that holds Antigravity's token file."""
    try:
        data = path.read_bytes()
    except OSError:
        raise BenchmarkError(f"no saved Antigravity sign-in at {path}: "
                             "run python benchmark.py login --track <track>") from None
    try:
        check_archive(data)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            files = [posixpath.normpath(member.name) for member in tar if member.isfile()]
    except (tarfile.TarError, EOFError):
        files = []
    if AGY_TOKEN not in files:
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
    Returns the sign-in as an archive."""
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
    try:
        docker.run(container, "sh", "-c", COLLECT, "sh", AGY_TOKEN)
    except BenchmarkError:
        # Another version of Antigravity may keep it elsewhere: say where to look.
        raise BenchmarkError(f"Antigravity is signed in, but its sign-in isn't in ~/{AGY_TOKEN}, where this version "
                             "of the benchmark expects it. Its files are:\n"
                             + docker.run(container, "sh", "-c", HOME_FILES)) from None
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
    turned_away = ", ".join(refused(docker, agent, harness.hosts))
    if failure_kind(stdout, stderr, done.returncode):
        detail = error_message(stdout) or stderr.strip()[-1500:] or f"agy ended with code {done.returncode}"
        log = docker.run(agent, "sh", "-c", LOG_TAIL.format(REPORTS))
        raise BenchmarkError(
            f"the saved sign-in didn't work in a container that reaches only {reach}: " + redact(detail)
            + (f"\nIt also asked for these hosts, which the container doesn't reach: {turned_away}" if turned_away else "")
            + (f"\nThe end of Antigravity's log:\n{redact(log)}" if log else ""))
    print(f"It works: Antigravity answered on your account, from a container that reaches only {reach}."
          + (f"\nIt asked for {turned_away} too, and did without." if turned_away else ""))
    try:
        print("The models this account can run:\n" + docker.run(agent, "agy", "models", timeout=180))
    except BenchmarkError as e:
        print(f"Couldn't list the account's models: {e}")


def save(track, image, path, *, interactive):
    """Complete the Google sign-in in a separate, disposable login container."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise BenchmarkError("signing in needs a terminal: run this command in one yourself")
    with Docker(image) as docker:
        docker.preflight(track)
        data = sign_in(docker, interactive)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, 0o600)
    print(f"\nSaved the sign-in: {path}\n"
          "Keep that file to yourself. Whoever has it can use your Google account's cloud access.")


def login(args):
    """Signs Antigravity in to a Google account and saves the sign-in for
    runs, then checks it. With --check, only checks the one that is saved."""
    track = tracks.load(args.track)
    path = saved(args.auth_file)
    image = args.image or tracks.image(track["name"])
    if args.check:
        archive(path)
    else:
        save(track["name"], image, path, interactive=args.interactive)
    with Docker(image) as docker:
        docker.preflight(track["name"])
        check(docker, path, args.model)
