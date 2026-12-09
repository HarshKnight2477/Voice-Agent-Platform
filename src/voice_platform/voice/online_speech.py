"""Online speech services as LiveKit speech models (see providers/speech/online.py)."""

from __future__ import annotations

from livekit import rtc
from livekit.agents import (
    APIConnectionError,
    APIConnectOptions,
    APIError,
    APIStatusError,
    LanguageCode,
    stt,
    tts,
    utils,
)
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, NotGivenOr

from voice_platform.connections.online import ServiceError
from voice_platform.providers.speech.online import SAMPLE_RATE, OnlineSpeech


def _for_livekit(exc: ServiceError) -> APIError:
    if exc.status == 0:
        return APIConnectionError(str(exc), retryable=True)
    return APIStatusError(str(exc), status_code=exc.status, retryable=exc.retryable)


class OnlineSTT(stt.STT):  # type: ignore[type-arg]
    def __init__(self, speech: OnlineSpeech, language: str) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self._speech = speech
        self._language = language

    @property
    def model(self) -> str:
        return self._speech.service.model

    @property
    def provider(self) -> str:
        return self._speech.service.vendor

    async def _recognize_impl(
        self,
        buffer: utils.AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions,
    ) -> stt.SpeechEvent:
        del language, conn_options
        wav = rtc.combine_audio_frames(buffer).to_wav_bytes()
        try:
            text = await self._speech.transcribe(wav, self._language)
        except ServiceError as exc:
            raise _for_livekit(exc) from None
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(text=text, language=LanguageCode(self._language))],
        )

    async def aclose(self) -> None:
        await self._speech.aclose()


class OnlineTTS(tts.TTS):  # type: ignore[type-arg]
    def __init__(self, speech: OnlineSpeech, voice: str, language: str, rate: float) -> None:
        super().__init__(
            capabilities=tts.TTSCapabilities(streaming=False),
            sample_rate=SAMPLE_RATE,
            num_channels=1,
        )
        self.speech = speech
        self.voice = voice
        self.language = language
        self.rate = rate

    @property
    def model(self) -> str:
        return self.speech.service.model

    @property
    def provider(self) -> str:
        return self.speech.service.vendor

    def synthesize(
        self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS
    ) -> tts.ChunkedStream:
        return _Sentence(tts=self, input_text=text, conn_options=conn_options)

    async def aclose(self) -> None:
        await self.speech.aclose()


class _Sentence(tts.ChunkedStream):
    _tts: OnlineTTS

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        t = self._tts
        output_emitter.initialize(
            request_id=utils.shortuuid(),
            sample_rate=SAMPLE_RATE,
            num_channels=1,
            mime_type="audio/pcm",
        )
        try:
            async for sound in t.speech.speak(
                self.input_text, voice=t.voice, language=t.language, rate=t.rate
            ):
                output_emitter.push(sound)
        except ServiceError as exc:
            raise _for_livekit(exc) from None
        output_emitter.flush()
