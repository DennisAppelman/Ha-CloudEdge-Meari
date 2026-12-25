"""Coordinator side of talk: get the camera live, then feed the talk queue.

Talk only works inside a running live session (the official app enforces the
same), so ``async_talk_start`` requests one and waits until video arrives.
While talk runs the live window is kept open a few seconds past the queued
audio; the talk channel itself limits one talk to TALK_MAX_S.

Based on github.com/Selim9898/Ha-CloudEdge-Meari (MIT).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ..p2p_streamer.talk import TalkChannel, TalkPushResult

TALK_LIVE_TIMEOUT_S = 45.0
TALK_LIVE_LINGER_S = 5.0
TALK_VIDEO_FRESH_S = 2.0
TALK_CAPABLE_VTK = (1, 3, 4)  # speaker only, half duplex, full duplex


class TalkError(RuntimeError):
    """Talk cannot start or continue."""


class TalkMixin:
    """Coordinator mixin: talk session lifecycle on top of the live window."""

    charging_mode: bool
    _device: dict[str, Any]
    _running: bool
    _live_deadline: float
    _stream_started_at: float
    _last_p2p_video_time: float
    _talk: TalkChannel | None = None

    @property
    def talk_channel(self) -> TalkChannel:
        """The camera's talk queue; it outlives single P2P sessions."""
        if self._talk is None:
            self._talk = TalkChannel()
        return self._talk

    def _check_talk_supported(self) -> None:
        if str(self._device.get("deviceP2P") or "").lower() == "ppcs":
            raise TalkError("Talk is not supported on PPCS cameras yet")
        vtk = self.iot_capability("vtk")
        if vtk is not None and vtk not in TALK_CAPABLE_VTK:
            raise TalkError(f"This camera reports no talk support (vtk={vtk})")
        if self.charging_mode:
            raise TalkError("The camera is in Charging Mode")

    def _talk_session_live(self) -> bool:
        last = self._last_p2p_video_time
        return (
            0.0 < self._stream_started_at <= last
            and time.monotonic() - last < TALK_VIDEO_FRESH_S
        )

    async def async_talk_start(self, timeout_s: float = TALK_LIVE_TIMEOUT_S) -> None:
        """Make sure the camera is live, then open a talk session."""
        self._check_talk_supported()
        deadline = time.monotonic() + timeout_s
        if not self._talk_session_live():
            self.wake_camera()
        while not self._talk_session_live():
            if not self._running:
                raise TalkError("Camera is not running")
            if time.monotonic() >= deadline:
                raise TalkError("Camera did not go live")
            self._keep_live_for_talk()
            await asyncio.sleep(0.25)
        self.talk_channel.begin()
        self._keep_live_for_talk()

    def talk_push(self, ulaw: bytes) -> TalkPushResult:
        """Queue G.711 u-law audio (8 kHz mono) for the camera speaker."""
        try:
            result = self.talk_channel.push(ulaw)
        except RuntimeError as exc:
            raise TalkError(str(exc)) from exc
        self._keep_live_for_talk()
        return result

    def talk_stop(self) -> None:
        """End talk; audio already queued on an open session still plays."""
        self.talk_channel.stop()

    def _keep_live_for_talk(self) -> None:
        until = time.monotonic() + self.talk_channel.queued_s + TALK_LIVE_LINGER_S
        self._live_deadline = max(self._live_deadline, until)
