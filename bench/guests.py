"""Guests: bots that play a season's whole field without being part of the
benchmark. A guest is neither a model's entry nor one of a track's reference
bots. It comes from somewhere else, most often a repository of its own, and
its files are in no kit and not in this repository.

guests/, which git ignores as it does entries/, holds a copy of each guest as
it was when it was added: guests/<name>/submission.tar, which is what plays,
the same files unpacked beside it to read, and guest.json, which says where
they came from. A season knows a bot by its name, so each version of a guest
is added under a name of its own."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import tracks
from .run import bot_name, check, now, write_json
from .sandbox import ROOT, BenchmarkError, Docker, archive_of, extract_archive

GUESTS = ROOT / "guests"
MANIFEST = "bot.toml"
# What a bot directory may hold before it is built. It is the runner's own
# limit (runner/src/entry.rs), which its check holds every bot to.
MAX_BYTES = 20 * 1024 * 1024


def git(directory, *args, input_bytes=None):
    """A git command's output, run in a directory."""
    try:
        done = subprocess.run(["git", "-C", str(directory), *args], input=input_bytes, capture_output=True)
    except FileNotFoundError:
        raise BenchmarkError("git is required to take a bot from a commit") from None
    if done.returncode:
        detail = done.stderr.decode(errors="replace").strip()[:500]
        raise BenchmarkError(f"git {' '.join(args[:2])} failed in {directory}: {detail}")
    return done.stdout


def repository_of(directory):
    """The git repository a directory is in, as (its top directory, the
    directory's path below it), or None if it is in none. The path ends in
    '/', and is empty for the top directory itself."""
    try:
        top, _, prefix = git(directory, "rev-parse", "--show-toplevel", "--show-prefix").decode().partition("\n")
    except BenchmarkError:
        return None
    return Path(top.strip()), prefix.strip()


def committed_files(top, commit, prefix):
    """The files below `prefix` in a commit, as {path below it: contents}.
    They are read as git stores them, so they are byte for byte what was
    committed. A checkout gives text files the line endings of the machine
    it is made on, and so does `git archive`."""
    listed = git(top, "ls-tree", "-r", "-z", "--full-tree", commit, *(["--", prefix] if prefix else []))
    wanted = []
    for item in filter(None, listed.split(b"\0")):
        meta, _, path = item.partition(b"\t")
        mode, kind, blob = meta.decode().split()
        name = path.decode()[len(prefix):]
        if kind != "blob" or mode == "120000":
            what = "a symbolic link" if kind == "blob" else "a submodule"
            raise BenchmarkError(f"{name} is {what}, which a bot directory can't hold")
        wanted.append((name, blob))
    if not wanted:
        return {}
    answer = git(top, "cat-file", "--batch", input_bytes="".join(blob + "\n" for _, blob in wanted).encode())
    files, at = {}, 0
    for name, blob in wanted:
        end = answer.index(b"\n", at)
        header = answer[at:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise BenchmarkError(f"git has no contents for {name} in commit {commit[:12]}")
        size = int(header[2])
        files[name] = answer[end + 1:end + 1 + size]
        at = end + 1 + size + 1
    return files


def too_large(size):
    return BenchmarkError(f"it holds {size / 2**20:.1f} MB, and a bot directory may hold {MAX_BYTES // 2**20} MB "
                          "before it is built: name a directory with only what the bot needs")


def folder_files(directory):
    """The files in a folder as they are on disk, as {path: contents},
    without a .git that is in it. For a bot that isn't committed anywhere,
    or that was built beforehand."""
    paths = []
    for here, folders, names in os.walk(directory):
        here = Path(here)
        if here == directory:
            folders[:] = [name for name in folders if name != ".git"]
            names = [name for name in names if name != ".git"]
        for name in folders + names:
            if (here / name).is_symlink():
                raise BenchmarkError(f"{(here / name).relative_to(directory).as_posix()} is a symbolic link, "
                                     "which a bot directory can't hold")
        paths += [here / name for name in names]
    size = sum(path.stat().st_size for path in paths)
    if size > MAX_BYTES:
        raise too_large(size)
    return {path.relative_to(directory).as_posix(): path.read_bytes() for path in sorted(paths)}


def manifest(run, build=None):
    """A bot.toml with these commands, as the runner reads one: a value's
    only escapes are those of a quote and of a backslash."""
    lines = []
    for key, command in (("run", run), ("build", build)):
        if command is None:
            continue
        if not command.strip() or "\n" in command or "\r" in command:
            raise BenchmarkError(f"--{key} takes one command, on one line")
        lines.append(f'{key} = "' + command.replace("\\", "\\\\").replace('"', '\\"') + '"\n')
    return "".join(lines).encode()


def own_workspace(files):
    """Makes a cargo crate a workspace of its own if it isn't one, and says
    whether it did. The arena keeps bot directories under /workspace, which
    is the kit's own cargo workspace, and a crate there that isn't one of
    its members doesn't build."""
    cargo = files.get("Cargo.toml")
    if cargo is None or re.search(rb"(?m)^\s*\[workspace[\].]", cargo):
        return False
    files["Cargo.toml"] = cargo.rstrip() + b"\n\n[workspace]\n"
    return True


def taken(source, rev, as_is):
    """A bot's files from where it lives, as (the files, where they came
    from in a few words, the same as a record, notes for whoever adds it)."""
    found = None if as_is else repository_of(source)
    if not found:
        if rev:
            raise BenchmarkError("--rev names a commit, and " + ("--as-is takes the files on disk" if as_is else
                                                                  f"{source} isn't in a git repository"))
        return folder_files(source), f"{source.name}, a folder", {"folder": str(source)}, []
    top, prefix = found
    try:
        commit = git(top, "rev-parse", "--verify", "--quiet", f"{rev or 'HEAD'}^{{commit}}").decode().strip()
    except BenchmarkError:
        raise BenchmarkError(f"{top} has no commit '{rev or 'HEAD'}'") from None
    files = committed_files(top, commit, prefix)
    if not files:
        raise BenchmarkError(f"commit {commit[:12]} of {top} has no files in {prefix or 'it'}. "
                             "--as-is takes the files that are on disk, for a bot that isn't committed")
    when, _, subject = git(top, "log", "-1", "--format=%cI%n%s", commit).decode().strip().partition("\n")
    origin = {"repository": str(top), "directory": prefix.rstrip("/") or ".", "commit": commit,
              "committed": when, "subject": subject}
    where = f"{top.name}@{commit[:12]}" + (f":{prefix.rstrip('/')}" if prefix else "")
    notes = []
    if not rev and git(top, "status", "--porcelain", "--", prefix or ".").strip():
        notes.append("The directory has changes that aren't committed. They aren't in this copy, "
                     "which is the bot as it was committed.")
    return files, where, origin, notes


def checked(directory, archive, track, image_name):
    """Builds a bot and plays it against itself in the track's image, in a
    container with no network, as the arena does before a tournament. A bot
    that fails isn't added. Returns what it was checked in."""
    docker = Docker(image_name or tracks.image(track["name"]))
    image = docker.preflight(track["name"])
    print(f"Checking it in {docker.image}, with no network: it is built there, and plays one game against itself",
          flush=True)
    with docker:
        passed, output = check(docker, archive, directory, track)
    if not passed:
        raise BenchmarkError("it fails the check, so it wasn't added. The check's output ends:\n\n"
                             + output[-3000:].strip() + "\n\n--no-check adds a bot without checking it")
    return {"passed": True, "image": image["id"], "kit_commit": image["kit_commit"]}


def add(args):
    """Copies a bot into guests/ under a name, from a commit of the
    repository its directory is in, or from the directory as it is."""
    name = args.name
    if bot_name(name) != name:
        raise BenchmarkError(f"'{name}' can't be a bot's name: a name is up to 32 letters, digits, '-' and '_'")
    track = tracks.load(args.track)
    tracks.no_league(track)
    if name in track["references"]:
        raise BenchmarkError(f"'{name}' is one of the {track['name']} track's reference bots: "
                             "give the guest another name")
    source = Path(args.source)
    if not source.is_dir():
        raise BenchmarkError(f"{source} isn't a directory: name the bot's directory, which holds its {MANIFEST}")
    files, where, origin, notes = taken(source.resolve(), args.rev, args.as_is)
    if args.run_command:
        files[MANIFEST] = manifest(args.run_command, args.build_command)
    elif args.build_command:
        raise BenchmarkError(f"--build goes with --run: the two are the bot's {MANIFEST}")
    if MANIFEST not in files:
        raise BenchmarkError(f"{where} has no {MANIFEST}, which says how to run a bot and how to build it. "
                             "Add one there, or give --run and, if the bot needs building, --build")
    changes = []
    if own_workspace(files):
        changes.append("Cargo.toml got an empty [workspace] table, which a crate needs under the arena's /workspace.")
    size = sum(map(len, files.values()))
    if size > MAX_BYTES:
        raise too_large(size)
    archive = archive_of(files)
    sha256 = hashlib.sha256(archive).hexdigest()

    directory = GUESTS / name
    if (directory / "guest.json").is_file():
        known = json.loads((directory / "guest.json").read_text(encoding="utf-8"))
        if known["submission_sha256"] == sha256:
            print(f"{name} is already a guest, with these same files: {directory}")
            return directory
        raise BenchmarkError(f"there is already a guest named '{name}', from {known['source']}, and it holds "
                             "other files. A season knows a bot by its name, so add this version under a name "
                             "of its own")
    if directory.exists():
        raise BenchmarkError(f"{directory} is in the way: it has no guest.json, so it isn't a guest. "
                             "Move it or delete it")

    print(f"Guest {name}: {where}, {len(files)} files, {size / 1024:.0f} KB")
    for line in changes + notes:
        print(f"  {line}")
    record = {"name": name, "track": track["name"], "added": now(), "source": where, "origin": origin,
              "by": args.by, "how": args.how, "changes": changes, "files": len(files), "bytes": size,
              "submission_sha256": sha256, "check": None}
    GUESTS.mkdir(parents=True, exist_ok=True)
    # Made under another name first, so that a directory with a guest's name
    # always holds a whole guest.
    staging = Path(tempfile.mkdtemp(prefix=f".{name}-", dir=GUESTS))
    try:
        (staging / "submission.tar").write_bytes(archive)
        extract_archive(archive, staging / "submission")
        if not args.no_check:
            record["check"] = checked(staging, archive, track, args.image)
        write_json(staging / "guest.json", record)
        staging.rename(directory)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    print(f"  Kept in {directory}")
    print(f"  To play it: python benchmark.py arena --track {track['name']} --guest {name}")
    return directory


def records():
    """Every guest's record, by name."""
    found = {}
    for path in sorted(GUESTS.glob("*/guest.json")):
        if path.parent.name.startswith("."):
            continue
        try:
            found[path.parent.name] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found[path.parent.name] = {}
    return found


def listing(args):
    """Prints every guest, with where it came from."""
    rows = [["guest", "track", "from", "added (UTC)", "size", "built by"]]
    for name, record in records().items():
        rows.append([name, record.get("track", "?"), record.get("source", "?"),
                     record.get("added", "")[:16].replace("T", " "), f"{record.get('bytes', 0) / 1024:.0f} KB",
                     record.get("by") or "-"])
    if len(rows) == 1:
        print(f"No guests. `python benchmark.py guest add` copies a bot into {GUESTS}.")
        return
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  ".join(c.rjust(w) if i == 4 else c.ljust(w) for i, (c, w) in enumerate(zip(row, widths))).rstrip())


def bots(names, track):
    """The named guests of a track as bots by name, as the arena takes them."""
    found = {}
    for name in names:
        directory = GUESTS / name
        if bot_name(name) != name or not (directory / "guest.json").is_file():
            known = ", ".join(records()) or "there are none: `python benchmark.py guest add` adds one"
            raise BenchmarkError(f"--guest {name}: no guest of that name in {GUESTS}. The guests: {known}")
        if name in found:
            raise BenchmarkError(f"--guest {name} is given twice")
        record = json.loads((directory / "guest.json").read_text(encoding="utf-8"))
        if record["track"] != track:
            raise BenchmarkError(f"guest {name} was added for the {record['track']} track")
        archive = (directory / "submission.tar").read_bytes()
        if hashlib.sha256(archive).hexdigest() != record["submission_sha256"]:
            raise BenchmarkError(f"guest {name}: submission.tar isn't the file that was added")
        found[name] = {"kind": "guest", "source": record["source"], "archive": archive}
    return found
