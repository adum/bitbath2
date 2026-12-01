"""Training on a GPU. A run with --gpu gives the container a model works in
an NVIDIA card, and PyTorch to use it with, from an image of its own
(containers/train.Dockerfile) that is mounted at /opt/train.

Both are for training only. The check that seals a bot, the practice games
between sessions, and the tournament run in the track's image as it is, with
no GPU and no /opt/train. A bot therefore plays with what its submission
holds: the weights it trained, and inference of its own on a CPU."""

import json
import subprocess
import tempfile

from .sandbox import ROOT, TRAIN, TRAIN_IMAGE, BenchmarkError

PYTHON = f"{TRAIN}/bin/python"

# Run with the training image's Python where a model's commands run: what
# PyTorch is there, and the cards it reaches, with a small product worked
# out on the first one, since a card can be listed and still not compute.
# How much of a card's memory is in use comes from the driver's own tool,
# which counts every program on the host. PyTorch's figure for what is free
# leaves the host's other programs out under WSL.
PROBE = """import json, subprocess, sys
try:
    import numpy, torch
except Exception as e:
    sys.exit(f"PyTorch doesn't load: {e}")
if not torch.cuda.is_available():
    sys.exit("PyTorch finds no GPU it can use")
side = 256
grid = torch.ones(side, side, device="cuda")
if float((grid @ grid).sum()) != side ** 3:
    sys.exit("a matrix product on the GPU came out wrong")
count, cards = torch.cuda.device_count(), []
try:
    listed = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
                            capture_output=True, text=True, timeout=60).stdout
    for line in listed.splitlines():
        name, total, used = (part.strip() for part in line.rsplit(",", 2))
        cards.append({"name": name, "memory_mb": int(total), "used_mb": int(used)})
except Exception:
    cards = []
if len(cards) != count:
    cards = [{"name": torch.cuda.get_device_name(index), "memory_mb": torch.cuda.mem_get_info(index)[1] >> 20,
              "used_mb": None} for index in range(count)]
print(json.dumps({"pytorch": torch.__version__, "cuda": torch.version.cuda, "numpy": numpy.__version__,
                  "python": sys.version.split()[0], "cards": cards}))
"""

NOTE = """- This container has a GPU to train with: {cards}. Other programs may be using part of its \
memory, and `nvidia-smi` shows how much. PyTorch {pytorch} and NumPy {numpy} are installed for it in \
{train}, and `{python}` runs them. `python` itself has neither.
- PyTorch and NumPy size their thread pools by the host's CPUs, not by this container's, in every \
process that loads them, unless you set their thread counts. Whatever is still running when a session \
ends is stopped, a training job included, so save checkpoints as you go.
- The GPU and {train} are there for training only. The tournament has neither, and the check that \
admits your bot to it is run without them. Your bot has to play with what is in submission/ alone: the \
weights you trained, within the 20 MB limit, and inference of your own on a CPU, within the game's \
clock. A bot that starts `{python}` can pass the check in this container, and it fails the one that counts.
"""

# For a harness that runs a model's commands in a sandbox of its own, which
# Claude Code does. Its sandbox is set to refuse new Unix sockets
# (claude_settings in bench/harnesses.py), and PyTorch's data loaders hand
# tensors over through them: with worker processes they hang there.
SOCKETS_NOTE = """- Your commands run in a sandbox that refuses new Unix sockets. PyTorch's data loaders pass \
tensors from their worker processes through those, and hang or fail there, so use them with \
`num_workers=0`. Pools of processes work.
"""

# What the fix session is told about where the check failed.
FIX_NOTE = f", and without the GPU or {TRAIN}, as in the tournament"


def gigabytes(megabytes):
    """A card's memory in GB, as a card is sold: 24576 MB is "24"."""
    return f"{megabytes / 1024:.1f}".removesuffix(".0")


def cards(found, used=False):
    """The cards a probe found, in words: "NVIDIA GeForce RTX 3090, with 24 GB
    of memory". With `used`, also how much of that was in use, by the host's
    other programs or another run, where the driver's tool said."""
    listed = []
    for card in found["cards"]:
        text = f"{card['name']}, with {gigabytes(card['memory_mb'])} GB of memory"
        if used and card.get("used_mb") is not None:
            text += f" ({gigabytes(card['used_mb'])} GB of it in use)"
        listed.append(text)
    return " and ".join(listed)


def note(found, harness):
    """The prompt's lines about the GPU, for a run that has one."""
    text = NOTE.format(cards=cards(found), pytorch=found["pytorch"], numpy=found["numpy"], train=TRAIN, python=PYTHON)
    return text + (SOCKETS_NOTE if harness.own_sandbox else "")


def answer(output):
    """What the probe printed, which is the last line of its output."""
    lines = output.strip().splitlines()
    try:
        found = json.loads(lines[-1]) if lines else None
    except ValueError:
        found = None
    if not isinstance(found, dict) or not found.get("cards"):
        raise BenchmarkError(f"the GPU's check printed no answer: {output.strip()[-300:] or 'nothing'}")
    return found


def probe(docker, container, harness, rebuild):
    """Makes sure PyTorch reaches the GPU from where the model's commands
    run, before any model call. Returns what it found there. `rebuild` is
    the command that builds the run's image again with the kit it has."""
    command = [PYTHON, "-c", PROBE]
    try:
        found = answer(docker.run(container, *command, timeout=600))
    except BenchmarkError as e:
        raise BenchmarkError(f"PyTorch can't use the GPU in the run's container: {e}\n"
                             "If the training image is older than the card's driver or the benchmark image, "
                             "build it again: python benchmark.py build --gpu") from None
    if harness.own_sandbox:
        # Claude runs a model's commands in a sandbox of its own, which has
        # the card only if the image's wrapper hands it on (bench/bwrap.py).
        try:
            answer(docker.run(container, *harness.sandboxed(command), timeout=600))
        except BenchmarkError as e:
            raise BenchmarkError(f"PyTorch reaches the GPU in the run's container, but not in the sandbox that "
                                 f"{harness.name} runs a model's commands in: {e}\n"
                                 "That sandbox gets the card from the image's wrapper, bench/bwrap.py. If the image "
                                 f"is from before the wrapper did that, build it again, which keeps its kit: {rebuild}"
                                 ) from None
    return found


def build(args):
    """Builds the training image, and tries it on the card."""
    # The Dockerfile copies nothing in, so its build context is empty.
    with tempfile.TemporaryDirectory(prefix="bb-image-") as context:
        command = ["docker", "build", "--file", str(ROOT / "containers" / "train.Dockerfile"), "--tag", TRAIN_IMAGE]
        for pin in args.build_arg:
            command += ["--build-arg", pin]
        if subprocess.run([*command, context]).returncode:
            raise BenchmarkError("docker build failed")
    try:
        done = subprocess.run(["docker", "run", "--rm", "--network", "none", "--gpus", "all", TRAIN_IMAGE,
                               PYTHON, "-c", PROBE], capture_output=True, timeout=900)
    except subprocess.TimeoutExpired:
        raise BenchmarkError(f"Image {TRAIN_IMAGE} is built, but its check on the GPU took over 15 minutes") from None
    if done.returncode:
        raise BenchmarkError(f"Image {TRAIN_IMAGE} is built, but PyTorch can't use a GPU from a container here: "
                             f"{done.stderr.decode(errors='replace').strip()[-1000:]}")
    found = answer(done.stdout.decode(errors="replace"))
    print(f"Image {TRAIN_IMAGE}: PyTorch {found['pytorch']} for CUDA {found['cuda']}, NumPy {found['numpy']}, "
          f"Python {found['python']}")
    print(f"It reaches the GPU: {cards(found, used=True)}")
