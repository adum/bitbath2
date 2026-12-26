"""Containers for the benchmark. Everything a model or its bot runs, runs in
one of these; nothing falls back to the host."""

import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from pathlib import Path, PurePosixPath

from .process import run_process
from .tracks import FIRST as FIRST_TRACK

ROOT = Path(__file__).resolve().parents[1]
CLAUDE_SECCOMP = ROOT / "containers" / "claude-seccomp.json"
# The user a model and its bot run as in a build container.
AGENT_USER = "1000:1000"
# The image that holds PyTorch, for a run with a GPU, and the directory of it
# that such a run's build container gets (containers/train.Dockerfile).
TRAIN_IMAGE = "bitbath-train"
TRAIN = "/opt/train"
# The processes and threads a build container may hold, and what one with a
# GPU may. PyTorch and NumPy start a thread for each CPU they see, in every
# process that loads them, and they see the host's CPUs: sixteen such
# processes on a 36-CPU host are over the first limit before they do any work.
PIDS, TRAIN_PIDS = 512, 4096
# How long Docker gets to delete an entry's workspace once the entry is done.
VOLUME_REMOVAL_SECONDS = 1800
# The most a submission's archive may hold. The runner's own check holds the
# bot directory to less; this bounds what is read off an untrusted container.
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024

# Stops every process in a container but its supervisor, then writes one
# directory to stdout as a tar archive. Run before copying files out, so that
# nothing a model left running changes them halfway.
QUIESCE_AND_TAR = """import os, signal, sys, time
keep = {1, int(sys.argv[1]), os.getpid()}
deadline = time.monotonic() + 10
while True:
    live = []
    for name in os.listdir('/proc'):
        if not name.isdigit() or int(name) in keep:
            continue
        try:
            if open('/proc/' + name + '/stat').read().split(') ', 1)[1][0] != 'Z':
                live.append(int(name))
        except (FileNotFoundError, ProcessLookupError):
            pass
    if not live:
        break
    if time.monotonic() >= deadline:
        raise SystemExit('could not stop the processes in the container')
    for pid in live:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    time.sleep(0.02)
os.execv('/bin/tar', ['tar', '-cf', '-', '-C', sys.argv[2], '.'])
"""


class BenchmarkError(RuntimeError):
    pass


class TimedOut(BenchmarkError):
    """A command that was given up on because it took too long."""


def checked(command, *, input_bytes=None, timeout=60, env=None):
    """Runs a command and returns its stdout as text. Raises if it fails."""
    try:
        done = subprocess.run(command, input=input_bytes, capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise TimedOut(f"{' '.join(command[:3])} took over {timeout} seconds") from None
    if done.returncode:
        detail = done.stderr.decode(errors="replace").strip()[:1000]
        raise BenchmarkError(f"{' '.join(command[:3])} failed: {detail}")
    return done.stdout.decode(errors="replace").strip()


def check_archive(data, *, limit=MAX_ARCHIVE_BYTES):
    """Makes sure a tar archive from a container holds only plain files and
    directories, under relative paths, within the size limit."""
    total, seen = 0, set()
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or "\\" in member.name:
                raise BenchmarkError(f"the archive has an unsafe path: {member.name}")
            if not (member.isfile() or member.isdir()):
                raise BenchmarkError(f"the archive has a link or special file: {member.name}")
            if name.as_posix() in seen:
                raise BenchmarkError(f"the archive has {member.name} twice")
            seen.add(name.as_posix())
            total += member.size
            if total > limit or len(seen) > 20000:
                raise BenchmarkError("the archive is over the size or file-count limit")


def extract_archive(data, destination, *, limit=MAX_ARCHIVE_BYTES):
    """Unpacks a checked archive, for people to read. File modes aren't kept
    on every host, which is why the archive itself is what gets submitted."""
    check_archive(data, limit=limit)
    destination = Path(destination)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            path = destination.joinpath(*PurePosixPath(member.name).parts)
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, path.open("wb") as target:
                    shutil.copyfileobj(source, target)


def archive_of(files):
    """A tar archive of {path: bytes}, with every file readable and runnable."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, content in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(content))
    return stream.getvalue()


class Docker:
    """Starts, fills, and removes the benchmark's containers."""

    def __init__(self, image, *, cpus=4, memory="8g", gpu=False):
        if not shutil.which("docker"):
            raise BenchmarkError("Docker is required: install and start Docker Desktop or Docker Engine")
        if not re.fullmatch(r"[1-9][0-9]*[mgMG]", memory):
            raise BenchmarkError("memory must be a size such as 4096m or 8g")
        self.image = image
        self.cpus = cpus
        self.memory = memory
        # With `gpu`, the build container gets the host's NVIDIA cards and the
        # training image's PyTorch. No other container gets either.
        self.gpu = gpu
        self.train = None
        self.prefix = "bb-" + uuid.uuid4().hex[:12]
        self.containers = []
        self.networks = []
        self.supervisors = {}

    def call(self, *args, **kwargs):
        return checked(["docker", *args], **kwargs)

    def preflight(self, track=None):
        """The image's id and the kit it was built with. With `track`, the
        image must be that track's."""
        build = "python benchmark.py build" + (f" --track {track}" if track else "")
        try:
            version = self.call("info", "--format", "{{.ServerVersion}}", timeout=30)
        except BenchmarkError:
            raise BenchmarkError("Docker isn't running: start Docker Desktop or the Docker service") from None
        if self.gpu:
            self.train = self.training(version)
        try:
            data = json.loads(self.call("image", "inspect", self.image, "--format", "{{json .}}", timeout=30))
        except BenchmarkError:
            raise BenchmarkError(f"no image {self.image}: run {build}") from None
        labels = data.get("Config", {}).get("Labels") or {}
        if "bitbath.kit.commit" not in labels:
            raise BenchmarkError(f"{self.image} isn't a benchmark image: run {build}")
        # Images from before there were tracks hold the first track's kit.
        built_for = labels.get("bitbath.track", FIRST_TRACK)
        if track and built_for != track:
            raise BenchmarkError(f"{self.image} holds the {built_for} track's kit, and this is the {track} track: "
                                 f"run {build}, or name that track's image with --image")
        return {"id": data["Id"], "track": built_for, "kit_commit": labels["bitbath.kit.commit"],
                "kit_sha256": labels["bitbath.kit.sha256"]}

    def training(self, version):
        """The id of the training image, for a run with a GPU. `version` is
        Docker's own: mounting an image into a container came with Docker 28."""
        release = re.match(r"\d+", version)
        if release and int(release.group()) < 28:
            raise BenchmarkError(f"a run with a GPU needs Docker 28 or later, and this is Docker {version}")
        try:
            return self.call("image", "inspect", TRAIN_IMAGE, "--format", "{{.Id}}", timeout=30)
        except BenchmarkError:
            raise BenchmarkError(f"no image {TRAIN_IMAGE}, which holds PyTorch for a run with a GPU: "
                                 "run python benchmark.py build --gpu") from None

    def base(self, name, *, network="none", user=AGENT_USER, caps=(), pids=PIDS, workspace=None, kit=True):
        """The `docker run` arguments every benchmark container shares.
        `workspace` names a volume to keep /workspace in; without it the
        container gets a volume of its own, which is removed with it.
        Without `kit`, /workspace is empty and can't be written to."""
        scratch = "rw,exec,nosuid,nodev,size=1024m,mode=1777"
        args = [
            "run", "--detach", "--name", name, "--init", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", f"--pids-limit={pids}",
            "--cpus", str(self.cpus), "--memory", self.memory, "--memory-swap", self.memory,
            "--ulimit", "nofile=4096:4096", "--user", user, "--network", network,
            "--tmpfs", f"/tmp:{scratch}", "--tmpfs", f"/home/bench:{scratch}",
            # Docker fills a new volume with the image's kit. An empty filesystem
            # mounted there hides it instead.
            *(("--mount", f"type=volume,{f'source={workspace},' if workspace else ''}destination=/workspace")
              if kit else ("--tmpfs", "/workspace:ro,noexec,nosuid,nodev,size=1m")),
            "--workdir", "/workspace",
            "--env", "HOME=/home/bench", "--env", "TMPDIR=/tmp",
        ]
        for cap in caps:
            args.append(f"--cap-add={cap}")
        return args

    def start(self, name, args, *, env=None):
        # Registered before it exists, so a start that half fails is still removed.
        self.containers.append(name)
        self.call(*args, env=env, timeout=120)
        children = self.call("exec", name, "cat", "/proc/1/task/1/children").split()
        if not children:
            raise BenchmarkError("the container has no supervisor process")
        self.supervisors[name] = children[0]
        return name

    def agent(self, *, hosts, environment, seccomp=None, workspace=None, kit=True):
        """A build container: the kit in /workspace, and a network that
        reaches only `hosts`, through a proxy in a container of its own.
        With `workspace`, /workspace is that named volume, which outlives
        the container. Without `kit`, the container has no kit at all."""
        internal, external = self.prefix + "-internal", self.prefix + "-egress"
        for network, extra in ((internal, ["--internal"]), (external, [])):
            self.networks.append(network)
            self.call("network", "create", *extra, network)
        proxy = self.prefix + "-proxy"
        args = self.base(proxy, network=external)
        args += ["--env", "INFERENCE_HOSTS=" + ",".join(hosts), self.image, "python3", "/opt/bench/proxy.py"]
        self.start(proxy, args)
        self.call("network", "connect", "--alias", "inference-proxy", internal, proxy)

        name = self.prefix + "-agent"
        args = self.base(name, network=internal, workspace=workspace, pids=TRAIN_PIDS if self.gpu else PIDS, kit=kit)
        if seccomp is not None:
            args += ["--security-opt", f"seccomp={seccomp}"]
        args += ["--dns", "127.0.0.1"]
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
            args += ["--env", f"{key}=http://inference-proxy:8080"]
        args += ["--env", "NO_PROXY=localhost,127.0.0.1", "--env", "no_proxy=localhost,127.0.0.1"]
        # Named only: docker takes the values from this call's environment,
        # which keeps them out of its arguments and of `docker inspect` logs.
        for key in environment:
            args += ["--env", key]
        if self.gpu:
            # The cards, and PyTorch from the training image, read-only. The
            # image stays the track's, so what a bot runs on is unchanged.
            # /dev/shm, which is 64 MB otherwise, is where PyTorch's worker
            # processes hand each other tensors. It counts as the container's
            # memory, so it gets no smaller limit of its own.
            args += ["--gpus", "all", "--shm-size", self.memory, "--mount",
                     f"type=image,source={self.train or TRAIN_IMAGE},destination={TRAIN},image-subpath={TRAIN[1:]}"]
        try:
            return self.start(name, args + [self.image], env={**os.environ, **environment})
        except BenchmarkError as e:
            if self.gpu and "gpu" in str(e).lower():
                raise BenchmarkError(f"{e}\nA run with a GPU needs an NVIDIA card that Docker can hand to a "
                                     "container: `docker run --rm --gpus all debian nvidia-smi` shows whether it can") from None
            raise

    def offline(self, label, *, user=AGENT_USER, caps=(), pids=PIDS):
        """A container with the kit in /workspace and no network at all."""
        name = f"{self.prefix}-{label}"
        return self.start(name, self.base(name, user=user, caps=caps, pids=pids) + [self.image])

    def run(self, container, *command, user=None, workdir=None, input_bytes=None, timeout=120):
        """Runs a short command in a container and returns its output."""
        args = ["exec"]
        if input_bytes is not None:
            args.append("-i")
        if user:
            args += ["--user", user]
        if workdir:
            args += ["--workdir", workdir]
        return self.call(*args, container, *command, input_bytes=input_bytes, timeout=timeout)

    def put(self, container, archive, destination, *, user=None):
        """Unpacks a tar archive into a new directory in the container."""
        script = 'rm -rf "$1" && mkdir -p "$1" && tar --no-same-owner -xf - -C "$1"'
        self.run(container, "sh", "-c", script, "sh", destination, user=user, input_bytes=archive)

    def get(self, container, directory):
        """Stops everything running in the container, then returns one of its
        directories as a checked tar archive."""
        with tempfile.TemporaryDirectory(prefix="bb-export-") as temporary:
            path = Path(temporary) / "export.tar"
            done = run_process(
                ["docker", "exec", container, "python3", "-c", QUIESCE_AND_TAR,
                 self.supervisors[container], directory],
                stdout=path, stderr=Path(temporary) / "stderr", timeout=180, max_output=MAX_ARCHIVE_BYTES,
            )
            if done.stop == "output_limit":
                raise BenchmarkError(f"{directory} holds over {MAX_ARCHIVE_BYTES // 2**20} MB")
            if done.returncode or done.stop:
                detail = (Path(temporary) / "stderr").read_text(errors="replace").strip()[:500]
                raise BenchmarkError(f"couldn't copy {directory} out of the container: {detail}")
            data = path.read_bytes()
        check_archive(data)
        return data

    def volume_exists(self, volume):
        try:
            self.call("volume", "inspect", volume, timeout=30)
            return True
        except BenchmarkError:
            return False

    def volume_users(self, volume):
        """The containers, running or not, that have a volume mounted."""
        return self.call("ps", "--all", "--quiet", "--filter", f"volume={volume}", timeout=30).split()

    def remove_volume(self, volume):
        # A long run's workspace can hold so many files that Docker takes
        # minutes over them: it took ten to delete a 12-hour run's.
        self.call("volume", "rm", volume, timeout=VOLUME_REMOVAL_SECONDS)

    def remove(self, name):
        self.call("rm", "--force", "--volumes", name, timeout=60)
        self.containers.remove(name)

    def close(self):
        for name in reversed(self.containers):
            try:
                self.call("rm", "--force", "--volumes", name, timeout=60)
            except BenchmarkError:
                pass
        for name in reversed(self.networks):
            try:
                self.call("network", "rm", name, timeout=60)
            except BenchmarkError:
                pass
        self.containers.clear()
        self.networks.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
