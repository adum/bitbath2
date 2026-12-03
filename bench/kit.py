"""The starter kit: the files a model gets to build its bot from.

Each track (bench/tracks.py) has a kit of its own. It holds the paths that
the track's kit.txt lists, as they are in one commit, and the files in the
track's kit/ directory.
"""

import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path

from . import tracks

ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    """Runs git in the repository and returns its output as bytes."""
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if done.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def unpack(archive, dest):
    """Unpacks a tar archive from git into `dest`."""
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        # The archive is git's own, of this repository. Pythons before 3.12
        # may not have the stricter "data" filter.
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, filter="data")
        else:
            tar.extractall(dest)


def read_allowlist(text, name="the allowlist"):
    """The allowlist's paths, and its copies as {destination: source}."""
    include, copies = [], {}
    for raw in text.splitlines():
        line = raw.split("#")[0].strip()
        if "=" in line:
            target, source = (part.strip() for part in line.split("=", 1))
            copies[target] = source
        elif line:
            include.append(line)
    for target, source in copies.items():
        if not any(source == path or source.startswith(path + "/") for path in include):
            raise SystemExit(f"{name}: {target} copies {source}, which isn't listed")
    return include, copies


def workspace_manifest(commit, members):
    """A Cargo.toml for the kit: the repository's, with only the kit's crates."""
    cargo = git("show", f"{commit}:Cargo.toml").decode()
    # Profile sections name crates, and one that isn't in the kit would be
    # an error there. The kit builds with the default profiles.
    cargo = cargo.split("[profile")[0].rstrip() + "\n"
    listed = re.search(r"^members = \[(.*?)\]", cargo, re.MULTILINE | re.DOTALL)
    if not listed:
        raise SystemExit("Cargo.toml: no 'members = [...]' line")
    kept = [m for m in re.findall(r'"([^"]+)"', listed.group(1)) if m in members]
    return cargo[: listed.start()] + f"members = {json.dumps(kept)}" + cargo[listed.end() :]


def seeds_of(listed):
    """The seeds in a list such as 1-10 or 3,7,20-22, as the runner reads one."""
    seeds = set()
    for part in listed.split(","):
        low, _, high = part.partition("-")
        seeds.update(range(int(low), int(high or low) + 1))
    return seeds


def tells(files, track):
    """What a kit's files give away that a model shouldn't learn from its
    kit, as (path, what) pairs: the name of a reference bot that the track
    holds back, as a word anywhere in a file, or a seed of the track's
    tournament, as a number on a line about seeds. `files` is the kit as
    {path: contents}, and `track` is the track's settings."""
    held_back = sorted(set(track["references"]) - set(track["practice"]["bots"]))
    seeds = set().union(*(seeds_of(maps["seeds"]) for maps in track["maps"]))
    found = []
    for path, content in sorted(files.items()):
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for bot in held_back:
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(bot)}(?![A-Za-z0-9])", text, re.IGNORECASE):
                found.append((path, f"names {bot}, a bot the track holds back"))
        for line in text.splitlines():
            if "seed" in line.lower():
                named = {int(number) for number in re.findall(r"(?<![0-9.,])[0-9]+(?![0-9.])", line)} & seeds
                if named:
                    found.append((path, f"has {min(named)}, a seed of the track's tournament"))
                    break
    return found


def working_files(track):
    """A track's kit as the files here would make it, as {path in the kit:
    contents}: the allowlist's paths and the kit/ directory as they are on
    disk, committed or not. For a check that should fail before a commit
    and not after it. `export` is what writes a kit."""
    allowlist, overlay = (tracks.load(track)[key] for key in ("allowlist", "overlay"))
    include, copies = read_allowlist((ROOT / allowlist).read_text(encoding="utf-8"), allowlist)

    def on_disk(*paths):
        listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *paths).decode()
        return [name for name in listed.split("\0") if name and (ROOT / name).is_file()]

    files = {name: (ROOT / name).read_bytes() for name in on_disk(*include)}
    for name in on_disk(overlay):
        files[name[len(overlay) + 1:]] = (ROOT / name).read_bytes()
    for target, source in copies.items():
        files[target] = files[source]
    return files


def export(dest, rev, track):
    """Writes a track's starter kit to `dest` and returns its manifest."""
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"{dest} isn't empty")
    settings = tracks.load(track)
    allowlist, overlay = settings["allowlist"], settings["overlay"]
    commit = git("rev-parse", "--verify", f"{rev}^{{commit}}").decode().strip()
    include, copies = read_allowlist(git("show", f"{commit}:{allowlist}").decode(), allowlist)

    # The kit comes from the commit, not from the files on disk, so that
    # work in progress here never reaches it.
    changed = git("status", "--porcelain", "--", *include, allowlist, overlay).decode().splitlines()
    if changed and rev == "HEAD":
        print("warning: these have changes that aren't committed, and so aren't in the kit:", file=sys.stderr)
        for line in changed:
            print(f"  {line}", file=sys.stderr)

    dest.mkdir(parents=True, exist_ok=True)
    unpack(git("archive", "--format=tar", commit, "--", *include), dest)
    unpack(git("archive", "--format=tar", f"{commit}:{overlay}"), dest)
    for target, source in copies.items():
        (dest / target).parent.mkdir(parents=True, exist_ok=True)
        (dest / target).write_bytes((dest / source).read_bytes())
    (dest / "Cargo.toml").write_text(workspace_manifest(commit, include), encoding="utf-8", newline="\n")

    files, contents = {}, {}
    for path in sorted(p for p in dest.rglob("*") if p.is_file()):
        name = path.relative_to(dest).as_posix()
        contents[name] = path.read_bytes()
        files[name] = hashlib.sha256(contents[name]).hexdigest()
    # A kit of an older commit may still be wanted as it was, so this warns and goes on.
    told = tells(contents, settings)
    if told:
        print(f"warning: this kit tells a model what the {track} track keeps from it:", file=sys.stderr)
        for name, what in told:
            print(f"  {name} {what}", file=sys.stderr)
    listing = "".join(f"{h}  {name}\n" for name, h in files.items())
    return {"track": track, "commit": commit, "sha256": hashlib.sha256(listing.encode()).hexdigest(), "files": files}
