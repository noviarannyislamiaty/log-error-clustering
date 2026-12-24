"""Drain-style online log template miner, implemented from scratch.

Reference idea: He et al., "Drain: An Online Log Parsing Approach with
Fixed Depth Tree" (ICWS 2017). Messages are masked (UUIDs, IPs, hex ids,
numbers), tokenised, routed through a fixed-depth prefix tree keyed by token
count and the first ``depth - 2`` tokens, and matched against the clusters in
the leaf by positional token similarity. Differing positions become ``<*>``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

WILDCARD = "<*>"

MASKS = [
    ("UUID", re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
    ("IP", re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?(?![\d.])")),
    ("HEX", re.compile(r"\b0x[0-9a-fA-F]+\b|\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{12,}\b")),
    ("NUM", re.compile(r"(?<![A-Za-z_<])[-+]?\d+(?:\.\d+)?")),
]
SPLIT_RE = re.compile(r"[\s/?&=,;:()\[\]{}\"']+")


def mask(message: str) -> str:
    """Replace variable fragments by typed placeholders (``<UUID>``, ``<IP>``...)."""
    out = message
    for name, rx in MASKS:
        out = rx.sub(f"<{name}>", out)
    return out


def tokenize(message: str) -> list:
    return [t for t in SPLIT_RE.split(message) if t]


def is_param(token: str) -> bool:
    return token == WILDCARD or (token.startswith("<") and token.endswith(">")) or any(c.isdigit() for c in token)


@dataclass
class LogCluster:
    cluster_id: int
    tokens: list
    size: int = 0
    services: dict = field(default_factory=dict)
    sample: str = ""

    @property
    def template(self) -> str:
        return " ".join(self.tokens)


@dataclass
class _Node:
    children: dict = field(default_factory=dict)
    clusters: list = field(default_factory=list)  # cluster ids (leaf only)


class Drain:
    """Online template miner.

    Parameters
    ----------
    depth: total tree depth (>= 3). ``depth - 2`` leading tokens route a message.
    sim_threshold: minimum positional similarity to join an existing cluster.
    max_children: max children per internal node before routing to ``<*>``.
    use_masking: apply :func:`mask` before tokenising.
    """

    def __init__(self, depth: int = 4, sim_threshold: float = 0.6, max_children: int = 100,
                 use_masking: bool = True):
        if depth < 3:
            raise ValueError("depth must be >= 3")
        if not 0.0 < sim_threshold <= 1.0:
            raise ValueError("sim_threshold must be in (0, 1]")
        self.depth = depth
        self.sim_threshold = sim_threshold
        self.max_children = max_children
        self.use_masking = use_masking
        self.root = _Node()
        self.clusters: dict = {}

    # -------------------------------------------------------------- public
    def preprocess(self, message: str) -> list:
        return tokenize(mask(message) if self.use_masking else message)

    def add(self, message: str, service: str = "") -> LogCluster:
        tokens = self.preprocess(message)
        leaf = self._leaf(tokens, create=True)
        cluster = self._best_match(leaf, tokens)
        if cluster is None:
            cluster = LogCluster(len(self.clusters) + 1, list(tokens), sample=message[:300])
            self.clusters[cluster.cluster_id] = cluster
            leaf.clusters.append(cluster.cluster_id)
        else:
            cluster.tokens = [a if a == b else WILDCARD for a, b in zip(cluster.tokens, tokens)]
        cluster.size += 1
        if service:
            cluster.services[service] = cluster.services.get(service, 0) + 1
        return cluster

    def match(self, message: str) -> Optional[LogCluster]:
        """Find the cluster for ``message`` without modifying the model."""
        tokens = self.preprocess(message)
        leaf = self._leaf(tokens, create=False)
        if leaf is None:
            return None
        return self._best_match(leaf, tokens)

    def templates(self) -> list:
        return sorted(self.clusters.values(), key=lambda c: -c.size)

    # -------------------------------------------------------------- internals
    def _leaf(self, tokens: list, create: bool) -> Optional[_Node]:
        node = self.root.children.get(len(tokens))
        if node is None:
            if not create:
                return None
            node = self.root.children.setdefault(len(tokens), _Node())
        for tok in tokens[: self.depth - 2]:
            key = WILDCARD if is_param(tok) else tok
            nxt = node.children.get(key)
            if nxt is None:
                if not create:
                    nxt = node.children.get(WILDCARD)
                    if nxt is None:
                        return None
                elif len(node.children) < self.max_children:
                    nxt = node.children.setdefault(key, _Node())
                else:
                    nxt = node.children.setdefault(WILDCARD, _Node())
            node = nxt
        return node

    @staticmethod
    def similarity(template: list, tokens: list) -> tuple:
        """Return (similarity, wildcard_count) between a template and tokens."""
        if len(template) != len(tokens) or not tokens:
            return 0.0, 0
        same = params = 0
        for a, b in zip(template, tokens):
            if a == WILDCARD:
                params += 1
            elif a == b:
                same += 1
        return same / len(tokens), params

    def _best_match(self, leaf: _Node, tokens: list) -> Optional[LogCluster]:
        best, best_key = None, (-1.0, -1)
        for cid in leaf.clusters:
            c = self.clusters[cid]
            sim, params = self.similarity(c.tokens, tokens)
            if (sim, params) > best_key:
                best, best_key = c, (sim, params)
        if best is not None and best_key[0] >= self.sim_threshold:
            return best
        if best is not None and tokens and best_key[0] + best_key[1] / len(tokens) >= 1.0 - 1e-9:
            return best  # all non-wildcard positions equal
        return None
