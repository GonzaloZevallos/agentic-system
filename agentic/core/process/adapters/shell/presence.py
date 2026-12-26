"""Whether the owner is at the computer, read from the desktop session (GH-1614).

Idle time is `GetIdletime` of `org.gnome.Mutter.IdleMonitor`, the only monitor implemented:
it was observed answering on the owner's machine (milliseconds, D-Bus type `t`). Media or a
call is an MPRIS player that reports `Playing`, or a running output stream; the microphone
is a running capture stream, monitor captures aside. Streams come from one `pw-dump`.

Not observed, because no stream was running while probing: the shape of a running stream,
and the property that marks a monitor capture. `stream.capture.sink` is assumed.

Sleep and idle inhibitors are never read: a keep-awake tool is not the owner. Only whether
something is active leaves this module; no name, title, output or error text does.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import timedelta

from ...application.ports import Presence
from ...domain.run_limit import Unknown

_BUSCTL = ("busctl", "--user", "--json=short", "--auto-start=no")
_IDLE_MONITOR = (
    "org.gnome.Mutter.IdleMonitor",
    "/org/gnome/Mutter/IdleMonitor/Core",
    "org.gnome.Mutter.IdleMonitor",
)
_BUS_DAEMON = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
_PLAYER_PREFIX = "org.mpris.MediaPlayer2."
_PLAYER = ("/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player", "PlaybackStatus")
_PLAYBACK = ("Playing", "Paused", "Stopped")
_OUTPUT = "Stream/Output/Audio"
_CAPTURE = "Stream/Input/Audio"
_STATES = ("error", "creating", "suspended", "idle", "running")


@dataclass(frozen=True)
class _Node:
    media_class: str
    props: dict[object, object]
    state: object

    def is_monitor_capture(self) -> bool:
        """A capture of what an output plays, not of a microphone."""
        sink = self.props.get("stream.capture.sink")
        return self.media_class == _CAPTURE and (sink is True or sink == "true")


def _any_true(sources: Iterable[bool | Unknown]) -> bool | Unknown:
    """True if any source says true, false only if every one answered false, else the
    first failure. Reading stops at the first true."""
    failure: Unknown | None = None
    for source in sources:
        if source is True:
            return True
        if isinstance(source, Unknown):
            failure = failure or source
    return False if failure is None else failure


def _nodes(dump: object) -> list[_Node] | None:
    """The objects of a `pw-dump` that have a media class, or `None` when the output
    does not have the expected shape. At least one object must have one."""
    if not isinstance(dump, list):
        return None
    nodes: list[_Node] = []
    for item in dump:
        if not isinstance(item, dict):
            return None
        info = item.get("info")
        if info is None:
            continue
        if not isinstance(info, dict):
            return None
        props = info.get("props", {})
        if not isinstance(props, dict):
            return None
        if "media.class" not in props:
            continue
        media_class = props["media.class"]
        if not isinstance(media_class, str):
            return None
        nodes.append(_Node(media_class, props, info.get("state")))
    return nodes or None


def _running(nodes: list[_Node], media_class: str) -> bool | Unknown:
    """Whether a stream of this class is running, monitor captures aside."""
    return _any_true(
        node.state == "running" if node.state in _STATES else Unknown("unparseable")
        for node in nodes
        if node.media_class == media_class and not node.is_monitor_capture()
    )


@dataclass(frozen=True)
class DesktopPresence:
    """`PresenceReader` on the desktop of the current user."""

    command_s: float = 2.0
    players_s: float = 4.0  # one deadline for every player read together

    def read(self) -> Presence:
        idle = self._idle()
        players = _any_true(self._playing())
        output, capture = self._streams()
        return Presence(idle, _any_true((players, output)), capture)

    def _streams(self) -> tuple[bool | Unknown, bool | Unknown]:
        """Running output and capture streams, from one `pw-dump`."""
        dump = self._json(("pw-dump",), self.command_s)
        if isinstance(dump, Unknown):
            return dump, dump
        nodes = _nodes(dump)
        if nodes is None:
            return Unknown("unparseable"), Unknown("unparseable")
        return _running(nodes, _OUTPUT), _running(nodes, _CAPTURE)

    def _playing(self) -> Iterator[bool | Unknown]:
        """One answer per media player, in listing order, or the failure to list them."""
        names = self._player_names()
        if isinstance(names, Unknown):
            yield names
            return
        end = time.monotonic() + self.players_s
        for name in names:
            yield self._is_playing(name, min(self.command_s, end - time.monotonic()))

    def _player_names(self) -> list[str] | Unknown:
        data = self._bus("as", self.command_s, "call", *_BUS_DAEMON, "ListNames")
        if isinstance(data, Unknown):
            return data
        match data:
            case [list(names)] if all(isinstance(name, str) for name in names):
                return [name for name in map(str, names) if name.startswith(_PLAYER_PREFIX)]
        return Unknown("unparseable")

    def _is_playing(self, name: str, timeout: float) -> bool | Unknown:
        status = self._bus("s", timeout, "get-property", name, *_PLAYER)
        if isinstance(status, Unknown):
            return status
        if status not in _PLAYBACK:
            return Unknown("unparseable")
        return status == "Playing"

    def _idle(self) -> timedelta | Unknown:
        data = self._bus("t", self.command_s, "call", *_IDLE_MONITOR, "GetIdletime")
        if isinstance(data, Unknown):
            return data
        match data:
            case [int(ms)] if not isinstance(ms, bool) and ms >= 0:
                try:
                    return timedelta(milliseconds=ms)
                except OverflowError:
                    return Unknown("unparseable")
        return Unknown("unparseable")

    def _bus(self, signature: str, timeout: float, *arguments: str) -> object:
        """The `data` of a `busctl` reply of this D-Bus type, or an `Unknown`."""
        reply = self._json((*_BUSCTL, *arguments), timeout)
        if isinstance(reply, Unknown):
            return reply
        if not isinstance(reply, dict) or reply.get("type") != signature:
            return Unknown("unparseable")
        return reply.get("data")

    def _json(self, argv: tuple[str, ...], timeout: float) -> object:
        """What the command printed, parsed, or an `Unknown`. Its error text is never
        read."""
        if timeout <= 0:
            return Unknown("timed_out")
        try:
            done = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError:
            return Unknown("missing_tool")
        except subprocess.TimeoutExpired:
            return Unknown("timed_out")
        except OSError:
            return Unknown("not_runnable")
        except ValueError:  # an argument taken from a reply that no command can receive
            return Unknown("unparseable")
        if done.returncode != 0:
            return Unknown("refused")
        try:
            parsed: object = json.loads(done.stdout.decode(errors="replace"))
        except (ValueError, RecursionError):
            return Unknown("unparseable")
        return parsed
