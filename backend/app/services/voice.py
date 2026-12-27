"""Universal Egyptian Arabic voice transcription service (`POST /api/v1/voice/transcribe`).

Works identically across embedded Electron/Chromium IDE browsers, Chrome, Edge,
Firefox, Safari, and mobile PWAs via `MediaRecorder` audio clips.
Enforces strict size/MIME validation, zero DB connection hold, structured
output validation, and multi-model fallback.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.services.copilot import DEFAULT_FALLBACK_MODELS

MAX_AUDIO_BYTES = 2 * 1024 * 1024  # 2 MB hard cap (~8-10 min Opus voice)
MIN_AUDIO_BYTES = 8
ALLOWED_AUDIO_MIMES: frozenset[str] = frozenset(
    {
        "audio/webm",
        "audio/ogg",
        "audio/mp4",
        "audio/wav",
        "audio/x-wav",
        "audio/mpeg",
        "audio/mp3",
        "audio/aac",
    }
)

_VOICE_SYSTEM_INSTRUCTION = (
    "أنت محرك تفريغ صوتي دقيق للهجة المصرية والعربية الفصحى في تطبيق مطبخ ومشتريات. "
    "فرّغ الكلام المنطوق في المقطع الصوتي حرفيًا إلى نص عربي نظيف فقط دون الإجابة على السؤال "
    "ودون إضافة أي شرح. إذا كان الصوت فارغًا أو ضوضاء فقط بدون كلام واضح، أعد نصًا فارغًا \"\"."
)


class VoiceValidationError(ValueError):
    """Raised when uploaded audio bytes or MIME type violate safety bounds."""


class VoiceTranscriptionError(RuntimeError):
    """Raised when voice transcription fails across all configured models."""


class _LlmVoiceTranscript(BaseModel):
    transcript: str = Field(default="", max_length=600)


@dataclass(frozen=True)
class VoiceTranscriptResult:
    transcript: str
    model_used: str


def normalize_audio_mime_type(raw_mime: str) -> str:
    base = (raw_mime or "").split(";", 1)[0].strip().lower()
    if base == "audio/x-wav":
        base = "audio/wav"
    elif base == "audio/mp3":
        base = "audio/mpeg"
    if base not in ALLOWED_AUDIO_MIMES:
        raise VoiceValidationError(f"Unsupported audio MIME type: {raw_mime!r}")
    return base


def decode_and_validate_audio(audio_base64: str) -> bytes:
    cleaned = (audio_base64 or "").strip()
    if not cleaned:
        raise VoiceValidationError("Audio payload cannot be empty")
    if cleaned.startswith("data:") and "," in cleaned:
        cleaned = cleaned.split(",", 1)[1].strip()
    # Rough pre-decode length check before allocating buffer
    if len(cleaned) > ((MAX_AUDIO_BYTES * 4) // 3) + 64:
        raise VoiceValidationError("Audio payload exceeds 2 MB maximum size")
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise VoiceValidationError("Invalid base64 audio payload") from exc
    if len(raw) < MIN_AUDIO_BYTES:
        raise VoiceValidationError("Audio clip is too short or empty")
    if len(raw) > MAX_AUDIO_BYTES:
        raise VoiceValidationError("Audio payload exceeds 2 MB maximum size")
    return raw


def _call_gemini_audio_transcribe(
    api_key: str,
    model_name: str,
    audio_bytes: bytes,
    mime_type: str,
) -> str:
    client = genai.Client(api_key=api_key)
    audio_part = types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)
    response = client.models.generate_content(
        model=model_name,
        contents=[
            audio_part,
            "فرّغ الكلام المنطوق في هذا التسجيل بالعربية بدقة.",
        ],
        config=types.GenerateContentConfig(
            system_instruction=_VOICE_SYSTEM_INSTRUCTION,
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=_LlmVoiceTranscript,
        ),
    )
    raw_text = (getattr(response, "text", None) or "").strip()
    if not raw_text:
        return ""
    parsed = _LlmVoiceTranscript.model_validate_json(raw_text)
    return parsed.transcript.strip()


def transcribe_arabic_audio(
    *,
    audio_base64: str,
    mime_type: str = "audio/webm",
    settings: Settings | None = None,
    transcribe_fn: Callable[[str, str, bytes, str], str] | None = None,
) -> VoiceTranscriptResult:
    """Validate and transcribe an Arabic audio clip outside any DB transaction."""
    clean_mime = normalize_audio_mime_type(mime_type)
    audio_bytes = decode_and_validate_audio(audio_base64)
    cfg = settings or get_settings()
    if cfg.gemini_api_key is None:
        raise VoiceTranscriptionError("Voice transcription service is not configured")

    api_key = cfg.gemini_api_key.get_secret_value()
    caller = transcribe_fn or _call_gemini_audio_transcribe

    candidate_models: list[str] = []
    for m in (cfg.gemini_model, *DEFAULT_FALLBACK_MODELS):
        if m and m not in candidate_models:
            candidate_models.append(m)

    last_exc: Exception | None = None
    for model_name in candidate_models:
        try:
            text = caller(api_key, model_name, audio_bytes, clean_mime)
            return VoiceTranscriptResult(transcript=text.strip(), model_used=model_name)
        except Exception as exc:  # noqa: BLE001 — fallback to next model
            last_exc = exc
            continue

    raise VoiceTranscriptionError(
        "Voice transcription service temporarily unavailable"
    ) from last_exc
