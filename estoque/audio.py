"""Transcrição de áudio local com faster-whisper (roda no próprio computador, sem custo)."""
from functools import lru_cache

from .config import WHISPER_MODELO


@lru_cache(maxsize=1)
def _modelo():
    from faster_whisper import WhisperModel

    # Na primeira vez baixa o modelo (~500 MB para "small"). "base" é menor e mais rápido.
    return WhisperModel(WHISPER_MODELO, device="cpu", compute_type="int8")


def transcrever(caminho: str) -> str:
    segmentos, _ = _modelo().transcribe(caminho, language="pt", vad_filter=True)
    return " ".join(s.text.strip() for s in segmentos).strip()
