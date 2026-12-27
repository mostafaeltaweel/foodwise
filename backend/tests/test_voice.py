"""Unit and API tests for Egyptian Arabic voice transcription (`POST /api/v1/voice/transcribe`)."""

from __future__ import annotations

import base64
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.main import create_app, get_settings
from app.services.voice import (
    VoiceTranscriptionError,
    VoiceValidationError,
    decode_and_validate_audio,
    normalize_audio_mime_type,
    transcribe_arabic_audio,
)


def _dummy_settings(*, with_gemini_key: bool = True) -> Settings:
    return Settings(
        app_env="development",
        database_url="postgresql://postgres:test-pass@localhost:5432/postgres",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="sb_publishable_dummy_key_12345",
        gemini_api_key="test-gemini-key" if with_gemini_key else None,
        gemini_model="gemini-3.5-flash-lite",
    )


def test_normalize_audio_mime_type_strips_codec_params() -> None:
    assert normalize_audio_mime_type("audio/webm;codecs=opus") == "audio/webm"
    assert normalize_audio_mime_type("AUDIO/MP4; codecs=mp4a.40.2") == "audio/mp4"
    assert normalize_audio_mime_type("audio/ogg;codecs=opus") == "audio/ogg"


def test_normalize_audio_mime_type_rejects_unsupported_type() -> None:
    with pytest.raises(VoiceValidationError, match="Unsupported audio"):
        normalize_audio_mime_type("text/plain")


def test_decode_and_validate_audio_accepts_data_uri_and_raw_base64() -> None:
    sample = b"OggS-fake-opus-voice-bytes-123456"
    b64 = base64.b64encode(sample).decode("ascii")
    assert decode_and_validate_audio(b64) == sample
    assert decode_and_validate_audio(f"data:audio/webm;base64,{b64}") == sample


def test_decode_and_validate_audio_rejects_empty_or_oversized() -> None:
    with pytest.raises(VoiceValidationError):
        decode_and_validate_audio("")
    huge = base64.b64encode(b"x" * (2 * 1024 * 1024 + 10)).decode("ascii")
    with pytest.raises(VoiceValidationError, match="exceeds"):
        decode_and_validate_audio(huge)


def test_transcribe_arabic_audio_falls_back_across_models() -> None:
    calls: list[str] = []

    def fake_caller(api_key: str, model_name: str, audio_bytes: bytes, mime_type: str) -> str:
        calls.append(model_name)
        if len(calls) == 1:
            raise RuntimeError("503 model overloaded")
        return "هات ٢ كيلو طماطم ولتر لبن"

    sample_b64 = base64.b64encode(b"webm-audio-bytes-payload").decode("ascii")
    settings = Settings(
        app_env="development",
        database_url="postgresql://postgres:test-pass@localhost:5432/postgres",
        supabase_url="https://example.supabase.co",
        supabase_anon_key="sb_publishable_dummy_key_12345",
        gemini_api_key="test-gemini-key",
        gemini_model="gemini-4-hydrogen",
    )
    result = transcribe_arabic_audio(
        audio_base64=sample_b64,
        mime_type="audio/webm;codecs=opus",
        settings=settings,
        transcribe_fn=fake_caller,
    )
    assert result.transcript == "هات ٢ كيلو طماطم ولتر لبن"
    assert result.model_used == "gemini-3.5-flash-lite"
    assert calls == ["gemini-4-hydrogen", "gemini-3.5-flash-lite"]


def test_transcribe_arabic_audio_requires_gemini_key() -> None:
    sample_b64 = base64.b64encode(b"webm-audio-bytes-payload").decode("ascii")
    with pytest.raises(VoiceTranscriptionError, match="not configured"):
        transcribe_arabic_audio(
            audio_base64=sample_b64,
            mime_type="audio/webm",
            settings=_dummy_settings(with_gemini_key=False),
        )


def test_voice_transcribe_endpoint_returns_transcript() -> None:
    app = create_app(manage_pool=False, cors_origins=["http://localhost:5173"])
    app.dependency_overrides[get_settings] = _dummy_settings
    client = TestClient(app)

    sample_b64 = base64.b64encode(b"webm-audio-bytes-payload").decode("ascii")
    with patch(
        "app.services.voice._call_gemini_audio_transcribe",
        return_value="عاوز أكلة مصرية بالفراخ والبطاطس",
    ):
        res = client.post(
            "/api/v1/voice/transcribe",
            json={"audio_base64": sample_b64, "mime_type": "audio/webm;codecs=opus"},
        )
    assert res.status_code == 200
    body = res.json()
    assert body["transcript"] == "عاوز أكلة مصرية بالفراخ والبطاطس"
    assert body["model_used"] == "gemini-3.5-flash-lite"
