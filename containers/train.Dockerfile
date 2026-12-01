# The training image, for runs that give a model a GPU (`run --gpu`): PyTorch
# and NumPy in a Python environment of their own, /opt/train. `python
# benchmark.py build --gpu` builds it.
#
# It holds no kit and no harness, and no model works in it. A run mounts its
# /opt/train, read-only, into the container the model works in, which is the
# track's own image. So PyTorch is there to train with, while `python`, which
# a bot is run with, has none of it: there as in the tournament, which gets
# neither this image nor a GPU.
#
# The environment's interpreter is the /usr/bin/python3 of the container it
# is mounted in. So it is made here with the Python of the Debian release
# that the benchmark image is built on.
FROM debian:bookworm-slim

ARG TORCH_VERSION=2.15.0

# From PyPI, PyTorch for Linux is the build for NVIDIA cards, and brings the
# CUDA libraries it needs. The card's driver comes from the host.
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/train \
    && /opt/train/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/train/bin/pip install --no-cache-dir torch==${TORCH_VERSION} numpy \
    && /opt/train/bin/pip freeze > /opt/train/packages.txt

CMD ["/opt/train/bin/pip", "freeze"]
