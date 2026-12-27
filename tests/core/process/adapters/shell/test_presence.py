"""The desktop presence adapter against hand-written stubs of `busctl` and `pw-dump`: the
stub directory is the whole PATH, so no real desktop tool ever answers."""

import json
import logging
import shutil
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from agentic.core.process.adapters.shell.presence import DesktopPresence
from agentic.core.process.application.ports import Presence
from agentic.core.process.domain.run_limit import Unknown, UnreadCause

FLAGS = "--user --json=short --auto-start=no"
PREFIX = "org.mpris.MediaPlayer2."


def stub(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def say(payload: object) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return f"printf '%s\\n' '{text}'"


def idle_reply(ms: object = 1000, signature: str = "t") -> str:
    return say({"type": signature, "data": [ms]})


def status_reply(status: object, signature: str = "s") -> str:
    return say({"type": signature, "data": status})


def node(media_class: str, state: str | None = "running", **props: object) -> dict[str, object]:
    info: dict[str, object] = {"props": {"media.class": media_class, **props}}
    if state is not None:
        info["state"] = state
    return {"id": 1, "type": "PipeWire:Interface:Node", "info": info}


SINK = node("Audio/Sink", "suspended")


@pytest.fixture
def path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "bin"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))
    return directory


def desktop(
    path: Path,
    *,
    idle: str | None = None,
    players: tuple[str, ...] = (),
    names: str | None = None,
    dump: str | None = None,
    app: str = "invented",
) -> None:
    """A desktop answering with these shell bodies; `players` are one body per player."""
    listed = [f"{PREFIX}{app}{index}" for index in range(len(players))]
    names = names or say({"type": "as", "data": [["org.example.Other", *listed]]})
    cases = [
        f'"call org.gnome.Mutter.IdleMonitor") {idle or idle_reply()} ;;',
        f'"call org.freedesktop.DBus") {names} ;;',
        *(f'"get-property {name}") {body} ;;' for name, body in zip(listed, players, strict=True)),
    ]
    stub(
        path,
        "busctl",
        f'[ "$1 $2 $3" = "{FLAGS}" ] || exit 9\n'
        'case "$4 $5" in\n' + "\n".join(cases) + "\n*) exit 9 ;;\nesac\n",
    )
    stub(path, "pw-dump", dump or say([SINK]))


@pytest.mark.parametrize("ms", [0, 3_600_000])
def test_idle_time_is_what_the_idle_monitor_says(path, ms):
    desktop(path, idle=idle_reply(ms))

    assert DesktopPresence().read().idle == timedelta(milliseconds=ms)


@pytest.mark.parametrize(("status", "playing"), [("Playing", True), ("Paused", False)])
def test_a_player_counts_only_while_it_reports_playing(path, status, playing):
    desktop(path, players=(status_reply(status),))

    assert DesktopPresence().read().media_or_call is playing


OUTPUT = "Stream/Output/Audio"
CAPTURE = "Stream/Input/Audio"


@pytest.mark.parametrize(
    ("streams", "media", "microphone"),
    [
        ([], False, False),
        ([node(OUTPUT)], True, False),
        ([node(CAPTURE)], False, True),
        ([node(OUTPUT, "idle"), node(CAPTURE, "suspended")], False, False),
        ([node(CAPTURE, **{"stream.capture.sink": True})], False, False),
        ([node(CAPTURE, **{"stream.capture.sink": "true"})], False, False),
        # A capture that cannot be classified as a monitor capture is the microphone.
        ([node(CAPTURE, **{"stream.capture.sink": False})], False, True),
        ([node(CAPTURE, **{"stream.capture.sink": 1})], False, True),
    ],
)
def test_running_streams_say_media_and_microphone(path, streams, media, microphone):
    desktop(path, dump=say([SINK, {"id": 2, "type": "PipeWire:Interface:Metadata"}, *streams]))

    reading = DesktopPresence().read()

    assert (reading.media_or_call, reading.microphone_in_use) == (media, microphone)


def test_an_active_keep_awake_inhibitor_is_not_presence(path, tmp_path):
    mark = tmp_path / "asked"
    stub(path, "systemd-inhibit", f": > {mark}\n")
    desktop(path, idle=idle_reply(3_600_000))

    reading = DesktopPresence().read()

    assert reading == Presence(timedelta(hours=1), False, False)
    assert not mark.exists()


def unknowns(cause: UnreadCause) -> Presence:
    return Presence(Unknown(cause), Unknown(cause), Unknown(cause))


SLEEP = shutil.which("sleep")  # looked up before any test narrows PATH to the stubs
HANG = f"exec {SLEEP} 30"
FAILING = DesktopPresence(command_s=0.3, players_s=0.6)


@pytest.mark.parametrize(
    ("body", "mode", "cause"),
    [
        (None, 0o755, "missing_tool"),
        ("exit 0", 0o644, "not_runnable"),
        ("echo no bus >&2; exit 1", 0o755, "refused"),  # no desktop session
        (HANG, 0o755, "timed_out"),
    ],
)
def test_tools_that_cannot_answer_leave_every_reading_unknown(path, body, mode, cause):
    if body is not None:
        for name in ("busctl", "pw-dump"):
            stub(path, name, body + "\n")
            (path / name).chmod(mode)

    assert FAILING.read() == unknowns(cause)


UNPARSEABLE = Unknown("unparseable")


@pytest.mark.parametrize("state", [None, "paused"])
@pytest.mark.parametrize(("media_class", "field"), [(OUTPUT, 0), (CAPTURE, 1)])
def test_a_stream_state_that_is_not_known_makes_only_its_class_unknown(
    path, media_class, field, state
):
    desktop(path, dump=say([SINK, node(media_class, state)]))

    reading = DesktopPresence().read()

    answers = [reading.media_or_call, reading.microphone_in_use]
    assert answers[field] == UNPARSEABLE
    assert answers[1 - field] is False


def test_a_running_stream_wins_over_one_with_an_unknown_state(path):
    streams = [node(c, s) for c in (OUTPUT, CAPTURE) for s in (None, "running")]
    desktop(path, dump=say(streams))

    reading = DesktopPresence().read()

    assert (reading.media_or_call, reading.microphone_in_use) == (True, True)


@pytest.mark.parametrize(
    "dump",
    [
        [],
        {"info": {}},
        "not json",
        "[" * 100_000,
        [{"id": 1, "info": {"props": {}}}],
        [SINK, "not an object"],
        [SINK, {"info": "not an object"}],
        [SINK, {"info": {"props": None}}],
        [SINK, {"info": {"props": []}}],
        [SINK, {"info": {"props": {"media.class": 3}}}],
    ],
    ids=[
        "empty",
        "not-a-list",
        "not-json",
        "too-deep",
        "no-media-class",
        "item-not-object",
        "info-not-object",
        "null-props",
        "list-props",
        "class-not-string",
    ],
)
def test_an_unexpected_dump_leaves_both_stream_readings_unknown(path, dump):
    # Through a file: some of these are too long for an argument.
    text = dump if isinstance(dump, str) else json.dumps(dump)
    (path / "dump.json").write_text(text + "\n")
    desktop(path, dump=f"read -r line < {path / 'dump.json'}; printf '%s' \"$line\"")

    reading = DesktopPresence().read()

    assert (reading.media_or_call, reading.microphone_in_use) == (UNPARSEABLE, UNPARSEABLE)


@pytest.mark.parametrize(
    "reply",
    [
        idle_reply(signature="u"),
        idle_reply(-1),
        idle_reply(1.5),
        idle_reply("5"),
        idle_reply(True),
        idle_reply(10**30),
        say({"type": "t", "data": []}),
        say({"type": "t"}),
        say([1]),
        say("not json"),
    ],
)
def test_an_invalid_idle_reply_is_unknown(path, reply):
    desktop(path, idle=reply)

    assert DesktopPresence().read() == Presence(UNPARSEABLE, False, False)


@pytest.mark.parametrize(
    "answers",
    [
        {"players": (status_reply("Buffering"),)},
        {"players": (status_reply("Playing", signature="v"),)},
        {"names": say({"type": "s", "data": [[]]})},
        {"names": say({"type": "as", "data": []})},
        {"names": say({"type": "as", "data": [[1]]})},
        # A name no command can receive.
        {"names": say({"type": "as", "data": [[PREFIX + "\0"]]})},
    ],
)
def test_an_unexpected_player_reply_leaves_media_unknown(path, answers):
    desktop(path, **answers)

    assert DesktopPresence().read().media_or_call == UNPARSEABLE


PLAYING, PAUSED, REFUSING = status_reply("Playing"), status_reply("Paused"), "exit 1"


@pytest.mark.parametrize(
    ("players", "media"),
    [
        ((REFUSING, PLAYING), True),
        ((PLAYING, REFUSING), True),
        ((HANG, PLAYING), True),
        ((PLAYING, HANG), True),
        ((REFUSING, PAUSED), Unknown("refused")),
        ((HANG, PAUSED), Unknown("timed_out")),
        ((REFUSING, HANG), Unknown("refused")),
    ],
)
def test_one_playing_player_wins_over_a_failed_one(path, players, media):
    desktop(path, players=players)

    assert FAILING.read().media_or_call == media


def test_players_not_reached_before_the_overall_deadline_are_timed_out(path):
    slow = f"{SLEEP} 0.4; {PAUSED}"
    desktop(path, players=(slow, slow, PLAYING))

    reading = DesktopPresence(command_s=5, players_s=0.5).read()

    assert reading.media_or_call == Unknown("timed_out")


@pytest.mark.parametrize(
    ("players", "streams", "media"),
    [
        ((PLAYING,), None, True),
        ((PAUSED,), None, Unknown("refused")),
        ((REFUSING,), [SINK, node(OUTPUT)], True),
        ((REFUSING,), [SINK], Unknown("refused")),
    ],
)
def test_players_and_output_streams_are_combined(path, players, streams, media):
    desktop(path, players=players, dump="exit 1" if streams is None else say(streams))

    reading = DesktopPresence().read()

    assert reading.media_or_call == media
    assert reading.microphone_in_use == (Unknown("refused") if streams is None else False)


@pytest.mark.parametrize(
    ("player", "dump", "media", "microphone"),
    [
        (status_reply("Buffering"), "exit 1", "unparseable", "refused"),
        (REFUSING, say("not json"), "refused", "unparseable"),
    ],
    ids=["player-unparseable", "player-refused"],
)
def test_the_reason_of_a_player_comes_before_the_one_of_the_streams(
    path, player, dump, media, microphone
):
    desktop(path, players=(player,), dump=dump)

    reading = DesktopPresence().read()

    assert reading.media_or_call == Unknown(media)
    assert reading.microphone_in_use == Unknown(microphone)


def test_a_title_that_is_not_utf8_leaves_the_readings_correct(path):
    text = json.dumps([node(CAPTURE, **{"media.name": "TITLE"})]).replace("TITLE", "\\377\\376")
    desktop(path, dump=f"printf '{text}'")

    reading = DesktopPresence().read()

    assert (reading.media_or_call, reading.microphone_in_use) == (False, True)


@pytest.mark.parametrize("state", ["running", "invented state"])
def test_no_title_or_application_name_leaves_the_adapter(path, capfd, caplog, state):
    marker = "ZyxwvuInventedMarker"
    titled = {"media.name": marker, "application.name": marker}
    desktop(
        path,
        app=marker,
        players=(status_reply(marker), f"echo {marker} >&2; exit 1"),
        dump=f"{say([node(OUTPUT, state, **titled)])}; echo '{marker}' >&2",
    )

    with caplog.at_level(logging.DEBUG):
        reading = DesktopPresence().read()

    captured = capfd.readouterr()
    assert marker not in repr(reading) + captured.out + captured.err + caplog.text
