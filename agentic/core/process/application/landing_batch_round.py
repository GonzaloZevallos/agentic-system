"""The round of a landing batch in three steps (ADR-0121, GH-1690): `read` before the registry
lock, `decide` inside it and `launch` after it. No production caller yet."""

from __future__ import annotations

from collections.abc import Collection

from agentic.shared.configuration import Configuration

from .landing_batch_verdict import BatchRead, read_batch
from .ports import BatchGit, LiveSnapshot, Ports


def read(
    *,
    ports: Ports,
    git: BatchGit,
    cfg: Configuration,
    snapshot: LiveSnapshot,
    key: bool,
    dry: bool,
    ended_owners: Collection[int],
) -> BatchRead:
    """Before the registry lock; may use the network. `key` is the stack switch `merge_batch` at
    the caller's tip. `ended_owners` are the owner issues whose merge child had already ended:
    they are taken before this call fetches master, so a child that merged is never read as
    stopped."""
    return read_batch(
        ports=ports,
        git=git,
        cfg=cfg,
        snapshot=snapshot,
        key=key,
        dry=dry,
        ended_owners=ended_owners,
    )
