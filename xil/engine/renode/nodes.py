# SPDX-License-Identifier: Apache-2.0
"""What the nodes of a renode world are: emulated images, and stated stand-ins for the ECUs without an image."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from xil.contract import Binding, NodeSpec

_OPTIONS = {Binding.EMULATED: {"image", "constants"}, Binding.MODEL: {"stand_in", "constants"}}


@dataclass(frozen=True)
class Node:
    name: str
    image: Path | None  # None for a stand-in
    constants: Mapping[str, float]  # probe values for symbols the image or the stand-in does not have


def expand(text: str) -> str:
    """{env:NAME} becomes the variable's value; paths never stand in the source."""
    def value(match: re.Match) -> str:
        if not os.environ.get(match[1]):
            raise ValueError(f"the environment variable {match[1]} is not set")
        return os.environ[match[1]]

    return re.sub(r"\{env:(\w+)\}", value, text)


def plan(specs: Sequence[NodeSpec], folder: Path) -> list[Node]:
    nodes = []
    for spec in specs:
        allowed = _OPTIONS.get(spec.binding)
        if allowed is None:
            raise ValueError(f"node {spec.name}: this engine serves emulated images and model stand-ins, "
                             f"not binding {spec.binding.value}")
        unknown = sorted(set(spec.options) - allowed)
        if unknown:
            raise ValueError(f"node {spec.name}: unknown option(s) {unknown}")
        image = None
        if spec.binding is Binding.EMULATED:
            if not spec.options.get("image"):
                raise ValueError(f"node {spec.name}: an emulated node needs the option 'image'")
            image = folder / expand(str(spec.options["image"]))
        elif spec.options.get("stand_in") != "replay":
            raise ValueError(f"node {spec.name}: a model node needs the option stand_in: replay")
        nodes.append(Node(spec.name, image, dict(spec.options.get("constants") or {})))
    return nodes
