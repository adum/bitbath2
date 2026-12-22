#!/usr/bin/env python3
"""Uploads a Bitbath bot to the site, where it is played against the Islets
tournament field and rated (the site's My bots page).

    python bitbath_upload.py bots/my_bot.py --league minute
    python bitbath_upload.py path/to/my-bot-folder --league fast

The first time, it asks for the email and password of your account on the
site, or makes you one, and keeps an API key in ~/.bitbath/upload.json, so
every later upload is that one command. Each upload under a name is that
bot's next version.

To let a coding agent upload, log in once yourself, in your own terminal:

    python bitbath_upload.py --login

and point the agent at the site's /agents.md, which tells it the rest. It
then uploads with no key in its conversation. --login takes your email and
password, or the API key your profile page on the site shows. A script can
also give the key with --key or BITBATH_API_KEY. --wait follows an upload
until it is rated or has failed, and prints why it failed.

What it sends:
- A folder: its files, without .git, build output and caches. Its bot.toml
  says how to run the bot (run = "python my_bot.py") and, if it needs one,
  how to build it. Without one, --run gives the command, or a folder with
  one .py file runs that.
- One .py file: that file, the files it imports from the folder it's in and
  from the repository (kits/python/bitbath.py, the bots it builds on), and a
  bot.toml that runs it.

Bots play in a Linux container with Python, Rust, g++, make and Node, with
no network and no added packages. Needs only Python 3.8 or newer.
"""

import argparse
import ast
import base64
import getpass
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

SITE = "https://bitbath-arena.adum.workers.dev"
CONFIG = Path.home() / ".bitbath" / "upload.json"
MAX_ZIP = 768 * 1024
SKIP_DIRS = {".git", "__pycache__", "target", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache",
             ".idea", ".vscode", "runs", "dist", "build"}
SKIP_FILES = {".DS_Store", "Thumbs.db"}
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
WORDS = {"waiting": "waiting for the runner", "building": "being built and checked", "playing": "playing its games",
         "rated": "rated", "failed": "failed"}


class Problem(Exception):
    pass


def load_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(config):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(CONFIG, 0o600)
    except OSError:
        pass


def call(site, path, token=None, data=None, method=None):
    """A JSON request to the site, as (status, answer)."""
    body = None if data is None else json.dumps(data).encode()
    request = urllib.request.Request(site + path, data=body, method=method or ("POST" if body else "GET"))
    request.add_header("User-Agent", "bitbath-upload/1")
    if body:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            status, text = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, text = error.code, error.read()
    except urllib.error.URLError as error:
        raise Problem(f"Couldn't reach {site}: {error.reason}") from None
    try:
        return status, json.loads(text) if text else {}
    except ValueError:
        return status, {"error": text.decode(errors="replace")[:300]}


def log_in(site):
    """Signs in with an email and password, or makes an account, and returns
    the account's API key and name."""
    unattended = Problem("Not logged in, and there's no terminal to type a password in. Give --key with the "
                         "account's API key, which its profile page on the site shows, or set BITBATH_API_KEY.")
    if not sys.stdin.isatty():
        raise unattended

    def ask(prompt):
        # Windows counts the null device as a terminal, so a run with no input gets this far.
        try:
            return input(prompt).strip()
        except EOFError:
            raise unattended from None

    print(f"Log in to {site} with your email and password, or paste the API key that your profile page there shows. "
          "If you don't have an account yet, give the email and password you want.")
    email = ask("Email or API key: ")
    if email.startswith("bb1_"):
        status, me = call(site, "/api/v1/me", token=email)
        if status != 200:
            raise Problem(f"{site} doesn't take that API key: copy it again from your profile page there.")
        print(f"Logged in as {me['account']['name']}. Your API key is kept in {CONFIG}.")
        return email, me["account"]["name"]
    password = getpass.getpass("Password: ")
    status, answer = call(site, "/api/account/login", data={"email": email, "password": password})
    if status == 401:
        if ask("No account has that email and password. Make one? [y/N] ").lower() not in ("y", "yes"):
            raise Problem("Not logged in.")
        name = ask("Your name, as the site shows it: ")
        status, answer = call(site, "/api/account/register", data={"name": name, "email": email, "password": password})
    if status not in (200, 201):
        raise Problem(answer.get("error") or f"The site answered {status}.")
    session = answer["token"]
    status, key = call(site, "/api/account/key", token=session)
    call(site, "/api/account/logout", token=session, data={})
    if status != 200 or not key.get("key"):
        raise Problem(key.get("error") or "The site gave no API key.")
    print(f"Logged in as {answer['user']['name']}. Your API key is kept in {CONFIG}.")
    return key["key"], answer["user"]["name"]


def credentials(config, site, again=False):
    sites = config.setdefault("sites", {})
    if again or not sites.get(site, {}).get("key"):
        key, name = log_in(site)
        sites[site] = {"key": key, "name": name}
        save_config(config)
    return sites[site]["key"]


def repository_of(path):
    """The Bitbath checkout a file is in, if any: the folder with kits/python/bitbath.py."""
    for folder in [path, *path.parents][:6]:
        if (folder / "kits" / "python" / "bitbath.py").is_file():
            return folder
    return None


def imports(path):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError as error:
        raise Problem(f"{path.name} doesn't parse: {error}") from None
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def with_imports(files, places):
    """Adds the Python files that `files` import, directly or not, from
    `places`, under their own names. Returns the names it added."""
    added, todo = [], [name for name in files if name.endswith(".py")]
    while todo:
        source = files[todo.pop()]
        for module in sorted(imports(source)):
            name = module + ".py"
            if name in files:
                continue
            found = next((place / name for place in places if (place / name).is_file()), None)
            if found:
                files[name] = found
                added.append(name)
                todo.append(name)
    return added


def gather(path, run):
    """The bot's files as {name in the zip: path on disk}, and its run command
    if it has no bot.toml of its own."""
    repo = repository_of(path.resolve().parent if path.is_file() else path.resolve())
    places = [repo / "kits" / "python", repo / "bots"] if repo else []
    if path.is_file():
        if path.suffix != ".py":
            raise Problem("Give a bot's folder, or one .py file.")
        files = {path.name: path}
        added = with_imports(files, [path.resolve().parent, *places])
        if added:
            print("With what it imports: " + ", ".join(added))
        return files, run or f"python {path.name}"
    if not path.is_dir():
        raise Problem(f"{path} isn't a file or a folder.")
    files = {}
    for here, folders, names in os.walk(path):
        folders[:] = sorted(f for f in folders if f not in SKIP_DIRS and not f.startswith("."))
        for name in sorted(names):
            full = Path(here) / name
            if name in SKIP_FILES or name.endswith((".pyc", ".pyo")) or full.is_symlink():
                continue
            files[full.relative_to(path).as_posix()] = full
    if not files:
        raise Problem(f"{path} holds no files.")
    added = with_imports(files, places)
    if added:
        print("Adding what it imports from the repository: " + ", ".join(added))
    if run or "bot.toml" in files:
        return files, run
    tops = [name for name in files if "/" not in name and name.endswith(".py")]
    if len(tops) == 1:
        return files, f"python {tops[0]}"
    raise Problem(f"{path} has no bot.toml. Add one with the command that runs the bot, or give --run.")


def zipped(files, run, build):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, full in sorted(files.items()):
            if run and name == "bot.toml":
                continue
            archive.write(full, name)
        if run:
            quote = lambda command: '"' + command.replace("\\", "\\\\").replace('"', '\\"') + '"'
            toml = f"run = {quote(run)}\n" + (f"build = {quote(build)}\n" if build else "")
            archive.writestr("bot.toml", toml)
    data = buffer.getvalue()
    if len(data) > MAX_ZIP:
        raise Problem(f"The bot zips to {len(data) // 1024} KB, and uploads may be {MAX_ZIP // 1024} KB. "
                      "Leave out build output and data the bot doesn't need.")
    return data


def default_name(path):
    stem = path.stem if path.is_file() else path.resolve().name
    stem = re.sub(r"_bot$", "", stem.lower())
    name = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")[:24].strip("-")
    return name if NAME.match(name) else None


def show(uploads):
    if not uploads:
        print("You haven't uploaded a bot yet.")
        return
    for u in uploads:
        rating = f"Elo {round(u['rating'])}, {u['wins']} wins in {u['games']} games" if u.get("rating") is not None else ""
        league = "1 Minute" if u.get("league") == "minute" else "Fast"
        print(f"  {u['name']} v{u['version']} ({league}): {WORDS.get(u['status'], u['status'])}"
              + (f", {rating}" if rating else ""))
        if u["status"] == "failed" and u.get("message"):
            print("    " + u["message"].strip().splitlines()[-1][:200])


def wait(site, key, upload):
    """Follows one upload until it is rated or has failed."""
    shown = None
    print("Following it. Ctrl+C stops following; the upload stays where it is.")
    while True:
        status, answer = call(site, "/api/uploads", token=key)
        if status != 200:
            raise Problem(answer.get("error") or f"The site answered {status}.")
        mine = next((u for u in answer["uploads"] if u["id"] == upload["id"]), None)
        if not mine:
            raise Problem("The upload is gone.")
        # While it plays, the message says every few minutes how many of its games are done.
        last = mine["status"]
        if (last, mine.get("message")) != shown:
            shown = (last, mine.get("message"))
            print(f"  {time.strftime('%H:%M')} {mine['name']} v{mine['version']} is {WORDS.get(last, last)}"
                  + (f": {mine['message']}" if mine.get("message") and last != "failed" else ""))
        if last == "rated":
            print(f"Elo {round(mine['rating'])} ({round(mine['interval'][0])} to {round(mine['interval'][1])}), "
                  f"{mine['wins']} wins in {mine['games']} games.")
            return
        if last == "failed":
            print(mine.get("message") or "It failed.")
            return
        time.sleep(30)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    parser.add_argument("bot", nargs="?", help="the bot's folder, or one .py file")
    parser.add_argument("--name", help="the bot's name on the site (default: the one it had last time, or its file or folder's name)")
    parser.add_argument("--run", help="the command that runs the bot, if it has no bot.toml (it replaces one that's there)")
    parser.add_argument("--build", help="with --run: the command that builds it, if it needs building")
    parser.add_argument("--site", help=f"the site's address (default: the last one used, or {SITE})")
    parser.add_argument("--league", choices=("fast", "minute"), default="fast",
                        help="play Fast (default) or 1 Minute (60 seconds per turn, no bank)")
    parser.add_argument("--wait", action="store_true", help="follow the upload until it is rated or fails")
    parser.add_argument("--list", action="store_true", help="list your uploads and how they did, and upload nothing")
    parser.add_argument("--login", action="store_true",
                        help="log in, or log in again as another account, with an email and password or an API key, "
                             "and keep the key for later uploads")
    parser.add_argument("--key", help="the account's API key, which its profile page on the site shows, to run with no "
                                      "prompts, as a coding agent does (default: BITBATH_API_KEY, or the key kept from "
                                      "logging in)")
    args = parser.parse_args()
    config = load_config()
    site = (args.site or config.get("site") or SITE).rstrip("/")
    if not site.startswith(("https://", "http://")):
        site = "https://" + site
    config["site"] = site
    given = (args.key or os.environ.get("BITBATH_API_KEY") or "").strip()
    if given and not given.startswith("bb1_"):
        raise Problem("An API key starts with bb1_: copy it from your profile page on the site.")
    key = given or credentials(config, site, again=args.login)

    def again():
        """A key after the site turned this one down: a given key is wrong, and a kept one is logged in afresh."""
        if given:
            raise Problem(f"{site} doesn't take that API key: copy it again from your profile page there.")
        return credentials(config, site, again=True)

    if args.list or not args.bot:
        status, answer = call(site, "/api/uploads", token=key)
        if status == 401:
            key = again()
            status, answer = call(site, "/api/uploads", token=key)
        if status != 200:
            raise Problem(answer.get("error") or f"The site answered {status}.")
        show(answer["uploads"])
        if not args.bot:
            print("To upload one: python bitbath_upload.py <the bot's folder, or one .py file>")
        return

    if args.build and not args.run:
        raise Problem("--build goes with --run: the two make the bot's bot.toml.")
    path = Path(args.bot)
    remembered = config.setdefault("names", {})
    name = (args.name or remembered.get(str(path.resolve())) or default_name(path) or "").lower()
    if not NAME.match(name):
        raise Problem("Give the bot a name with --name: 2 to 24 lowercase letters, digits and dashes.")
    files, run = gather(path, args.run)
    data = zipped(files, run, args.build)
    print(f"Uploading {name}: {len(files)} files, {len(data) // 1024 + 1} KB.")
    body = {"name": name, "league": args.league, "archive": base64.b64encode(data).decode(),
            "run": run, "build": args.build}
    status, answer = call(site, "/api/uploads", token=key, data=body)
    if status == 401:
        key = again()
        status, answer = call(site, "/api/uploads", token=key, data=body)
    if status != 201:
        raise Problem(answer.get("error") or f"The site answered {status}.")
    remembered[str(path.resolve())] = name
    save_config(config)
    upload = answer["upload"]
    league = "1 Minute" if upload.get("league") == "minute" else "Fast"
    print(f"Uploaded {upload['name']} v{upload['version']} to {league}. "
          f"Follow its games at {site}/mybots.html or with --list.")
    if args.wait:
        wait(site, key, upload)


if __name__ == "__main__":
    try:
        main()
    except Problem as problem:
        sys.exit(str(problem))
    except KeyboardInterrupt:
        sys.exit(1)
