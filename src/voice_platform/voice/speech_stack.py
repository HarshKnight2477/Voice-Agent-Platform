"""Builds the speech-to-text and text-to-speech models for a call.

An online service, if the platform's operator connected one (connections/). Otherwise
SPEECH_PROVIDER: "local" uses free open-source servers from compose.yaml (profile "speech"),
Whisper (faster-whisper via Speaches) and Kokoro, both behind OpenAI-compatible APIs, which
LiveKit's OpenAI plugin can talk to (docs.livekit.io/agents/models/tts/kokoro, checked
2026-11-26); "none" means calls can't be held until a service is connected.
"""

from __future__ import annotations

from typing import Any

# LiveKit plugins must be imported on the main thread at startup, never inside a job.
from livekit.agents import tokenize, tts
from livekit.plugins import openai

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.connections.online import OnlineService
from voice_platform.connections.service import NotConnectedError
from voice_platform.providers.speech.online import OnlineSpeech
from voice_platform.shared.config import Settings
from voice_platform.voice.catalog import pick_voice, voices_for
from voice_platform.voice.online_speech import OnlineSTT, OnlineTTS


def build_stt(settings: Settings, config: AgentConfig, service: OnlineService | None = None) -> Any:
    if service is not None:
        return OnlineSTT(OnlineSpeech(service), config.language)
    if settings.speech_provider == "none":
        raise NotConnectedError("listen")
    return openai.STT(
        model=settings.local_stt_model,
        base_url=settings.local_stt_url,
        api_key="not-needed",  # local server; the client library refuses an empty key
        language=config.language.split("-")[0],
        use_realtime=False,  # plain transcription requests; VAD decides when speech ends
    )


def sentences() -> tokenize.SentenceTokenizer:
    """Each sentence is spoken as soon as it is ready, so the first one must be short. LiveKit's
    default takes "8 am to 8 pm. Tuesday: 8 am to 8 pm. ..." for one sentence, and a caller who
    asks for the opening hours waits until all of it has been turned into sound."""
    return tokenize.basic.SentenceTokenizer(retain_format=True)


def build_tts(settings: Settings, config: AgentConfig, service: OnlineService | None = None) -> Any:
    voice = _build_voice(settings, config, service)
    return tts.StreamAdapter(tts=voice, sentence_tokenizer=sentences())


def _build_voice(settings: Settings, config: AgentConfig, service: OnlineService | None) -> Any:
    wanted = config.voice.voice_id or settings.local_tts_voice
    voice = pick_voice(voices_for(service), wanted, config.language)
    if service is not None:
        return OnlineTTS(OnlineSpeech(service), voice, config.language, config.voice.speaking_rate)
    if settings.speech_provider == "none":
        raise NotConnectedError("speak")
    return openai.TTS(
        model="kokoro",
        voice=voice,
        speed=config.voice.speaking_rate,
        base_url=settings.local_tts_url,
        api_key="not-needed",
        response_format="pcm",  # raw 24 kHz PCM: playback can start before synthesis ends
    )


def stt_identity(settings: Settings, service: OnlineService | None = None) -> tuple[str, str]:
    """(provider, model) of the speech-to-text in use, as named in the price book."""
    return (service.vendor, service.model) if service else ("speaches", settings.local_stt_model)


def tts_identity(service: OnlineService | None = None) -> tuple[str, str]:
    """(provider, model) of the text-to-speech in use, as named in the price book."""
    return (service.vendor, service.model) if service else ("kokoro", "kokoro")
