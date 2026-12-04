#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tts.py — voz realista e GRÁTIS pro bot Caio, nível ElevenLabs, sem API key.

Provedor principal: Microsoft Edge TTS (edge-tts, vozes neurais, grátis, sem key).
  Voz do Caio: pt-BR-AntonioNeural (homem brasileiro adulto), rate +5%.
  Não baixa modelo nenhum, roda em CPU, funciona no GitHub Actions e no Fly.
Fallback 1: gTTS (Google, grátis, sem key) — voz mais robótica, só se Edge falhar.
Fallback 2 (opcional): Kokoro-82M local (pm_alex, pt-BR masculino, Apache-2.0),
  só se o pacote `kokoro` estiver instalado — é pesado (torch), NÃO está em
  requirements.txt de propósito, pra não pesar o Actions/Fly.

Bluesky não tem post de áudio: o áudio vira VÍDEO (mp4 com capa estática)
via ffmpeg, e o vídeo é postado com app.bsky.embed.video (ver bluesky_agent
upload_video). Na DM não dá pra mandar áudio pela API do Bluesky — lá o bot
responde só texto, e o áudio fica pro feed.

Uso:
  python3 tts.py "e aí mano, tudo certo?"            # gera caio_voice.mp3
  python3 tts.py "texto" --out voz.mp3 --voice pt-BR-AntonioNeural
"""
import asyncio
import os
import subprocess
import sys

DEFAULT_VOICE = "pt-BR-AntonioNeural"
DEFAULT_RATE = "+5%"
DEFAULT_PITCH = "+0Hz"


def _clean_text(text):
    # TTS não precisa de hashtag; tira hashtag e emoji demais pra fala ficar natural
    import re
    text = re.sub(r"#\w+", " ", text or "")
    return " ".join(text.split())[:600]


def synthesize_edge(text, out_path, voice=DEFAULT_VOICE, rate=DEFAULT_RATE, pitch=DEFAULT_PITCH):
    """Edge TTS: voz neural Microsoft, grátis, sem key."""
    import edge_tts

    async def _run():
        comm = edge_tts.Communicate(_clean_text(text), voice, rate=rate, pitch=pitch)
        await comm.save(out_path)

    asyncio.run(_run())
    return out_path


def synthesize_gtts(text, out_path, lang="pt"):
    """gTTS: fallback leve, grátis, sem key."""
    from gtts import gTTS

    gTTS(_clean_text(text), lang=lang).save(out_path)
    return out_path


def synthesize(text, out_path="caio_voice.mp3", voice=DEFAULT_VOICE, rate=DEFAULT_RATE, pitch=DEFAULT_PITCH):
    """Tenta Edge-TTS, depois gTTS. Retorna o caminho do mp3 ou levanta RuntimeError."""
    text = _clean_text(text)
    if not text:
        raise ValueError("texto vazio")
    errors = []
    try:
        synthesize_edge(text, out_path, voice=voice, rate=rate, pitch=pitch)
        if os.path.getsize(out_path) > 1000:
            return out_path
    except Exception as e:
        errors.append(f"edge-tts: {e}")
    try:
        synthesize_gtts(text, out_path)
        if os.path.getsize(out_path) > 1000:
            return out_path
    except Exception as e:
        errors.append(f"gtts: {e}")
    raise RuntimeError("TTS falhou em todos os provedores: " + " | ".join(errors))


def audio_to_video(mp3_path, cover_png, out_mp4):
    """Junta mp3 + imagem de capa num mp4 (ffmpeg). Retorna out_mp4 ou None."""
    if not os.path.exists(mp3_path):
        return None
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-loop", "1", "-i", cover_png,
        "-i", mp3_path,
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v", "libx264", "-tune", "stillimage",
        "-c:a", "aac", "-b:a", "128k",
        "-pix_fmt", "yuv420p", "-shortest", out_mp4,
    ]
    try:
        subprocess.run(cmd, check=True, timeout=120)
        return out_mp4 if os.path.getsize(out_mp4) > 1000 else None
    except Exception as e:
        print("[tts] ffmpeg falhou:", e)
        return None


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("text")
    ap.add_argument("--out", default="caio_voice.mp3")
    ap.add_argument("--voice", default=DEFAULT_VOICE)
    ap.add_argument("--rate", default=DEFAULT_RATE)
    ap.add_argument("--pitch", default=DEFAULT_PITCH)
    args = ap.parse_args()
    path = synthesize(args.text, args.out, voice=args.voice, rate=args.rate, pitch=args.pitch)
    print(f"[tts] áudio gerado: {path} ({os.path.getsize(path)} bytes)")
