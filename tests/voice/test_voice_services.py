"""Deterministic backend unit tests for Whistle STT and Kokoro TTS voice adapters."""

from __future__ import annotations

import io
from pathlib import Path
import struct
import sys

import pytest

from sunday.voice.kokoro import KokoroService
from sunday.voice.whistle import WhistleService


def _minimal_wav_bytes(num_samples: int = 1600, sample_rate: int = 16000) -> bytes:
    data_size = num_samples * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        data_size,
    )
    return header + (b"\x00\x00" * num_samples)


def test_whistle_hallucination_filter_guards_and_polite_thresholds():
    assert WhistleService._is_hallucination("") is True
    assert WhistleService._is_hallucination("   ") is True
    assert WhistleService._is_hallucination("Thanks for watching!") is True
    assert WhistleService._is_hallucination("Subtitles by Amara.org") is True

    # Polite short utterances filtered when speech probability is missing or high-noise
    assert WhistleService._is_hallucination("Thank you.") is True
    assert WhistleService._is_hallucination("Thank you.", no_speech_prob=0.50) is True
    # Preserved when acoustic confidence indicates genuine speech
    assert WhistleService._is_hallucination("Thank you.", no_speech_prob=0.10) is False
    assert WhistleService._is_hallucination("Open Chrome and summarize the report", no_speech_prob=0.12) is False


@pytest.mark.asyncio
async def test_whistle_transcribe_validation_and_bcp47_normalization(tmp_path: Path, monkeypatch):
    svc = WhistleService(executable=tmp_path / "missing.exe", model=tmp_path / "missing.cact")
    svc._whisper_model = None

    with pytest.raises(ValueError, match="supports only"):
        await svc.transcribe(_minimal_wav_bytes(), language="ja-JP")

    with pytest.raises(ValueError, match="44 bytes"):
        await svc.transcribe(b"RIFF", language="en")

    with pytest.raises(ValueError, match="PCM WAV"):
        await svc.transcribe(b"NOTWAV" + (b"\x00" * 64), language="en")

    captured: dict[str, object] = {}

    class _FakeWhisper:
        pass

    def _fake_transcribe(wav_bytes: bytes, lang: str):
        captured["wav_len"] = len(wav_bytes)
        captured["lang"] = lang
        return {"text": "open notepad", "language": lang, "engine": "Faster-Whisper (base.en)"}

    svc._whisper_model = _FakeWhisper()
    monkeypatch.setattr(svc, "_transcribe_faster_whisper", _fake_transcribe)
    res = await svc.transcribe(_minimal_wav_bytes(), language="en_US")
    assert res["text"] == "open notepad"
    assert captured["lang"] == "en"
    assert int(captured["wav_len"]) > 44

    st = svc.status()
    assert st["available"] is True
    assert "en" in st["languages"]
    assert "discarded" in st["retention"].lower()


def test_kokoro_cleans_markdown_validates_text_and_synthesizes_stubbed_wav(tmp_path: Path, monkeypatch):
    raw = "## Summary\n- Open `router.py`\n```python\nprint('x')\n```\nSee [Audit](file:///audit.md) **now**."
    cleaned = KokoroService._clean_speech_text(raw)
    assert "```" not in cleaned
    assert "**" not in cleaned
    assert "Summary" in cleaned
    assert "router.py" in cleaned
    assert "Audit now." in cleaned

    model_file = tmp_path / "model.onnx"
    voices_file = tmp_path / "voices.bin"
    model_file.write_bytes(b"onnx")
    voices_file.write_bytes(b"voices")
    tts = KokoroService(model_path=model_file, voices_path=voices_file)
    st = tts.status()
    assert st["available"] is True
    assert st["provider"] == "CPUExecutionProvider"
    assert st["voice"] == "am_onyx"

    with pytest.raises(ValueError, match="Speech text"):
        tts.synthesize_wav("### ***")

    with pytest.raises(ValueError, match="Speech text"):
        tts.synthesize_wav("a" * 1501)

    class _FakeEngine:
        def create(self, text: str, *, voice: str, speed: float, lang: str):
            assert voice == "am_onyx"
            assert lang == "en-us"
            return [0.0, 0.1, -0.1, 0.0], 24000

    class _FakeSF:
        @staticmethod
        def write(buf: io.BytesIO, samples, sample_rate: int, *, format: str, subtype: str):
            assert format == "WAV"
            assert subtype == "PCM_16"
            assert sample_rate == 24000
            buf.write(_minimal_wav_bytes(len(samples), sample_rate))

    monkeypatch.setattr(tts, "_get_engine", lambda: _FakeEngine())
    monkeypatch.setitem(sys.modules, "soundfile", _FakeSF())
    wav = tts.synthesize_wav("**Hello** Sunday")
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
