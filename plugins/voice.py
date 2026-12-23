# plugins/voice.py
"""Standalone CPU-only voice engine for Infinity.

- STT: faster-whisper ``base.en`` on CPU (int8), lazy-loaded on first transcription.
- TTS: edge_tts -> temp mp3 -> pygame.mixer, with pyttsx3 as an offline fallback.
- All optional packages are imported defensively; importing this module never
  crashes and never touches GPU/CUDA.
"""
from __future__ import annotations

import os
import re
import tempfile
import threading
import time
from typing import Any, List, Optional

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:
    import sounddevice as sd
except Exception:  # pragma: no cover
    sd = None  # type: ignore[assignment]

try:
    from faster_whisper import WhisperModel
except Exception:  # pragma: no cover
    WhisperModel = None  # type: ignore[assignment]

try:
    import edge_tts
except Exception:  # pragma: no cover
    edge_tts = None  # type: ignore[assignment]

try:
    import pygame
except Exception:  # pragma: no cover
    pygame = None  # type: ignore[assignment]

try:
    import pyttsx3
except Exception:  # pragma: no cover
    pyttsx3 = None  # type: ignore[assignment]


SAMPLE_RATE = 16000
_MIN_SAMPLES = int(SAMPLE_RATE * 0.3)

_CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`]*)`")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL_RE = re.compile(r"https?://\S+")
_HEADER_RE = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.MULTILINE)
_EMPHASIS_RE = re.compile(r"(\*{1,3}|_{1,3}|~~)(\S(?:.*?\S)?)\1")
_QUOTE_RE = re.compile(r"^\s*>\s?", re.MULTILINE)
_TABLE_RE = re.compile(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", re.MULTILINE)
_WS_RE = re.compile(r"\s+")


def _clean_for_speech(text: str) -> str:
    """Strip markdown, code blocks and URLs so only speakable prose remains."""
    if not text:
        return ""
    t = _CODE_BLOCK_RE.sub(" ", text)
    t = _IMAGE_RE.sub(r"\1", t)
    t = _LINK_RE.sub(r"\1", t)
    t = _URL_RE.sub(" ", t)
    t = _INLINE_CODE_RE.sub(r"\1", t)
    t = _TABLE_RE.sub(" ", t)
    t = _HEADER_RE.sub("", t)
    t = _QUOTE_RE.sub("", t)
    t = _BULLET_RE.sub("", t)
    t = _EMPHASIS_RE.sub(r"\2", t)
    t = t.replace("|", " ").replace("*", "").replace("#", "").replace("`", "")
    t = re.sub(r"(?<!\w)_|_(?!\w)", "", t)
    return _WS_RE.sub(" ", t).strip()


class VoiceEngine:
    """CPU-only speech-to-text and text-to-speech engine."""

    def __init__(self) -> None:
        self._model: Any = None
        self._model_lock = threading.Lock()
        self._rec_lock = threading.Lock()
        self._stream: Any = None
        self._frames: List[Any] = []
        self._recording = False
        self._tts_lock = threading.Lock()
        self._gen = 0
        self._pyttsx_engine: Any = None
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ STT
    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model
        with self._model_lock:
            if self._model is None:
                if WhisperModel is None:
                    raise RuntimeError("faster-whisper is not installed (pip install faster-whisper).")
                self._model = WhisperModel("base.en", device="cpu", compute_type="int8")
        return self._model

    def _audio_callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        if self._recording:
            self._frames.append(indata.copy())

    def start_recording(self) -> None:
        """Begin non-blocking 16 kHz mono float32 recording into an in-memory buffer."""
        with self._rec_lock:
            if self._recording:
                return
            if sd is None or np is None:
                print("[voice] sounddevice/numpy not available; cannot record.")
                return
            self._frames = []
            try:
                self._stream = sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    callback=self._audio_callback,
                )
                self._recording = True
                self._stream.start()
            except Exception as exc:
                self._recording = False
                self._close_stream()
                print(f"[voice] Could not start microphone: {exc}")

    def _close_stream(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def stop_and_transcribe(self) -> str:
        """Stop recording and return the stripped transcript ('' if silent/too short)."""
        with self._rec_lock:
            was_recording = self._recording
            self._recording = False
            self._close_stream()
            frames = self._frames
            self._frames = []
        if not was_recording or not frames or np is None:
            return ""
        try:
            audio = np.concatenate(frames, axis=0).astype("float32").reshape(-1)
        except Exception:
            return ""
        if audio.size < _MIN_SAMPLES:
            return ""
        try:
            model = self._load_model()
            segments, _info = model.transcribe(
                audio,
                language="en",
                beam_size=1,
                vad_filter=True,
            )
            text = " ".join(seg.text.strip() for seg in segments)
            return text.strip()
        except Exception as exc:
            print(f"[voice] Transcription failed: {exc}")
            return ""

    # ------------------------------------------------------------------ TTS
    def speak(self, text: str, voice: str = "en-GB-RyanNeural") -> None:
        """Speak ``text`` in a daemon background thread; never blocks the caller."""
        cleaned = _clean_for_speech(text)
        if not cleaned:
            return
        self.stop_speaking()
        with self._tts_lock:
            self._gen += 1
            gen = self._gen
        thread = threading.Thread(
            target=self._speak_worker, args=(cleaned, voice, gen), daemon=True, name="voice-tts"
        )
        self._thread = thread
        thread.start()

    def _cancelled(self, gen: int) -> bool:
        return gen != self._gen

    def _speak_worker(self, text: str, voice: str, gen: int) -> None:
        try:
            if self._speak_edge(text, voice, gen):
                return
        except Exception:
            pass
        if self._cancelled(gen):
            return
        try:
            self._speak_pyttsx3(text, gen)
        except Exception as exc:
            print(f"[voice] TTS unavailable: {exc}")

    def _speak_edge(self, text: str, voice: str, gen: int) -> bool:
        """Return True if playback was handled (finished or cancelled), False to fall back."""
        if edge_tts is None or pygame is None:
            return False
        import asyncio

        path = ""
        mixer_ready = False
        try:
            fd, path = tempfile.mkstemp(suffix=".mp3", prefix="infinity_tts_")
            os.close(fd)

            async def _synth() -> None:
                await edge_tts.Communicate(text, voice).save(path)

            asyncio.run(_synth())
            if self._cancelled(gen):
                return True
            if not os.path.exists(path) or os.path.getsize(path) == 0:
                return False

            if not pygame.mixer.get_init():
                pygame.mixer.init()
            mixer_ready = True
            pygame.mixer.music.load(path)
            if self._cancelled(gen):
                return True
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy() and not self._cancelled(gen):
                time.sleep(0.05)
            return True
        except Exception:
            return False
        finally:
            if mixer_ready:
                try:
                    if self._cancelled(gen):
                        pygame.mixer.music.stop()
                    pygame.mixer.music.unload()
                except Exception:
                    pass
            if path:
                for _ in range(5):
                    try:
                        os.remove(path)
                        break
                    except FileNotFoundError:
                        break
                    except Exception:
                        time.sleep(0.1)

    def _speak_pyttsx3(self, text: str, gen: int) -> None:
        if pyttsx3 is None:
            raise RuntimeError("pyttsx3 is not installed.")
        if self._cancelled(gen):
            return
        engine = pyttsx3.init()
        self._pyttsx_engine = engine
        try:
            if self._cancelled(gen):
                return
            engine.say(text)
            engine.runAndWait()
        finally:
            if self._pyttsx_engine is engine:
                self._pyttsx_engine = None
            try:
                engine.stop()
            except Exception:
                pass

    def stop_speaking(self) -> None:
        """Immediately halt any active speech (barge-in)."""
        with self._tts_lock:
            self._gen += 1
        if pygame is not None:
            try:
                if pygame.mixer.get_init():
                    pygame.mixer.music.stop()
            except Exception:
                pass
        engine = self._pyttsx_engine
        if engine is not None:
            try:
                engine.stop()
            except Exception:
                pass


_engine: Optional[VoiceEngine] = None
_engine_lock = threading.Lock()


def get_voice_engine() -> VoiceEngine:
    """Return the process-wide VoiceEngine singleton."""
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                _engine = VoiceEngine()
    return _engine


if __name__ == "__main__":
    eng = get_voice_engine()
    input("Press Enter to start recording (4 seconds)...")
    eng.start_recording()
    print("Recording...")
    time.sleep(4)
    print("Transcribing...")
    result = eng.stop_and_transcribe()
    print(f"Transcript: {result!r}")
    if result:
        eng.speak(result)
        time.sleep(0.5)
        t = eng._thread
        if t is not None:
            t.join(timeout=60)
    else:
        print("Nothing heard.")