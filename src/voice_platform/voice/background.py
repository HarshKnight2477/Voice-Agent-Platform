"""Keep people talking in the background from being taken for the caller.

Speech detection only tells speech from other sounds, so a busy cafe or a TV behind the
caller counts as "the caller is still speaking" and the agent never gets a turn. The person
on the phone is the loudest voice, so this follows how loud the room is between words and,
once switched on, turns down whatever isn't clearly louder. The worker switches it on when
"the caller" goes on and on at the room's own level (other noise doesn't need it).
"""

from __future__ import annotations

from collections import deque

import numpy as np
from livekit import rtc

# How far back "how loud is the room" looks. Shorter, and someone who talks without a break
# is taken for the room.
WINDOW_SECONDS = 8.0
ROOM_SHARE = 0.2  # the room is heard in at least this share of it (pauses between words)
LOUDER = 3.2  # times the room's level (10 dB): the caller
RECENT_SECONDS = 2.5  # for only_background: in this time,
ABOVE_ROOM = 2.0  # less than a fifth is twice as loud as the room
HOLD_SECONDS = 0.35  # stays open after a loud moment: soft word endings
TURNED_DOWN = 0.05
CALLER_SHARE = 0.3  # of the loudest moment so far: below it, someone further away
FORGET_PER_SECOND = 0.98  # the caller may hold the phone differently later
QUIET_ROOM = 60.0  # levels (of 32767) below this are an ordinary quiet line: leave it alone


class BackgroundGate(rtc.FrameProcessor[rtc.AudioFrame]):
    def __init__(self) -> None:
        self._enabled = True
        self.active = False
        self._levels: deque[tuple[float, float]] = deque()  # (seconds, level)
        self._seconds = 0.0
        self._open_until = 0.0
        self._gain = 1.0
        self._loudest = 0.0

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = value

    def _room_level(self) -> float:
        levels = sorted(level for _, level in self._levels)
        return levels[int(len(levels) * ROOM_SHARE)]

    def only_background(self) -> bool:
        """The last seconds were hardly louder than the room. A caller's own voice goes up and
        down more than that, and the line was quieter before they spoke."""
        if self._seconds < RECENT_SECONDS:
            return False
        room = self._room_level()
        recent = [level for _, level in self._levels]
        recent = recent[-round(RECENT_SECONDS / self._levels[-1][0]) :]
        loud = sum(level > room * ABOVE_ROOM for level in recent)
        return room >= QUIET_ROOM and loud < 0.2 * len(recent)

    def _process(self, frame: rtc.AudioFrame) -> rtc.AudioFrame:
        samples = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32)
        if not len(samples):
            return frame
        level = float(np.sqrt(np.mean(samples**2)))
        seconds = frame.samples_per_channel / frame.sample_rate
        self._seconds += seconds
        self._levels.append((seconds, level))
        while len(self._levels) * seconds > WINDOW_SECONDS:
            self._levels.popleft()
        self._loudest = max(level, self._loudest * FORGET_PER_SECOND**seconds)
        if not self.active:
            return frame
        room = self._room_level()
        if room < QUIET_ROOM or level > max(room * LOUDER, self._loudest * CALLER_SHARE):
            self._open_until = self._seconds + HOLD_SECONDS
        target = 1.0 if self._seconds <= self._open_until else TURNED_DOWN
        if target == self._gain == 1.0:
            return frame
        ramp = np.linspace(self._gain, target, len(samples), dtype=np.float32)  # no clicks
        self._gain = target
        return rtc.AudioFrame(
            (samples * ramp).astype(np.int16).tobytes(),
            frame.sample_rate,
            frame.num_channels,
            frame.samples_per_channel,
        )

    def _close(self) -> None:
        self._levels.clear()
