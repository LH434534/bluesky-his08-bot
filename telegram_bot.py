#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""telegram_bot.py — o bot do Telegram @minhasafadezasbot como IA
especialista em seguranca defensiva / hacking etico, usando
ai_engine.py (G4F gratis, sem key).

Como funciona:
  - Long polling na API do Telegram (só stdlib, sem dependência nova):
    getUpdates com timeout 30s, responde, confirma o offset no próximo
    getUpdates — assim nenhuma mensagem se perde nem se repete entre runs.
  - Cada run roda por TG_RUN_MINUTES (padrão 110 min, quase tempo real)
    e morre; o cron do GitHub + o gatilho do Muse disparam de novo, igual ao
    bot do Bluesky. Se a run morrer, o gatilho de 15 min dispara outra.
  - A IA é a de segurança defensiva: ai_engine.AIEngine.generate_chat(),
    que injeta TELEGRAM_CHAT_SYSTEM (especialista em segurança defensiva,
    hacking ético) — NUNCA a PERSONA_HUMANO do Caio, que continua só no
    Bluesky. O bot ensina a se proteger (phishing, prompt injection,
    jailbreak, engenharia social, senha, golpe) e ajuda a testar a
    segurança dos PRÓPRIOS modelos/bots do usuário. Ele NUNCA gera
    prompt jailbreak funcional, nunca ajuda a criar IA sem censura e
    nunca ajuda a burlar filtro ou sistema de ninguém: pedido assim
    recebe recusa curta + oferta da alternativa defensiva.
  - No privado responde tudo. Em grupo só responde quando marcam
    @minhasafadezasbot ou respondem uma mensagem dele.
  - Também 'vê' figurinha, GIF, vídeo e foto: baixa o arquivo, descreve
    com visão (ai_engine.describe_image) e reage ao conteúdo de verdade.

Env:
  TELEGRAM_BOT_TOKEN (obrigatório, via secret do GitHub)
  G4F=1 (IA grátis, igual ao bot do Bluesky)
  TG_RUN_MINUTES (padrão 8)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import ai_engine as aie

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
RUN_MINUTES = float(os.environ.get("TG_RUN_MINUTES", "110"))
API = f"https://api.telegram.org/bot{TOKEN}/" if TOKEN else ""

if not TOKEN:
    print("[!] Sem TELEGRAM_BOT_TOKEN (secret do GitHub).")
    sys.exit(1)

ai = aie.AIEngine()
print(f"[ia] provider={ai.provider} — {'IA pronta' if ai.available() else 'SEM provider de IA (fallback)'}")

# histórico curto por chat (só na memória desta run)
history = {}

# memória simples de longo prazo (só na run): poucos fatos por chat
# (nome, cidade, gostos), extraídos por regex, no máximo 10 por chat.
# /esquecer apaga tudo do chat. Nada é persistido entre runs.
memory = {}
MEMORY_MAX_FACTS = 10

_FACT_RES = (
    ("nome", re.compile(r"\bmeu nome [eé]\s+([A-Za-zÀ-ÿ]{2,20})", re.I)),
    ("nome", re.compile(r"\bme chamo\s+([A-Za-zÀ-ÿ]{2,20})", re.I)),
    ("cidade", re.compile(r"\bmoro em\s+([A-Za-zÀ-ÿ]+(?:\s+[A-Za-zÀ-ÿ]+){0,2})", re.I)),
    ("cidade", re.compile(r"\bsou de\s+([A-Za-zÀ-ÿ]+(?:\s+[A-Za-zÀ-ÿ]+){0,2})", re.I)),
    ("gosta", re.compile(r"\b(?:gosto de|amo|adoro|curto)\s+([^.,;!?]{2,40})", re.I)),
)


def learn_facts(chat_id, text):
    """Extrai poucos fatos (nome/cidade/gostos) do texto do usuário."""
    facts = memory.setdefault(chat_id, {})
    for key, rx in _FACT_RES:
        m = rx.search(text or "")
        if not m:
            continue
        val = m.group(1).strip().strip(".,!? ")
        if not val:
            continue
        if key == "gosta":
            lst = facts.setdefault("gosta", [])
            if val.lower() not in [v.lower() for v in lst] and len(lst) < 3:
                lst.append(val)
        elif key not in facts and len(facts) < MEMORY_MAX_FACTS:
            facts[key] = val
        elif key in facts:
            facts[key] = val


def memory_line(chat_id):
    """1-2 linhas com o que o bot lembra da pessoa, p/ injetar no prompt."""
    facts = memory.get(chat_id) or {}
    if not facts:
        return ""
    parts = []
    if facts.get("nome"):
        parts.append(f"o nome dele é {facts['nome']}")
    if facts.get("cidade"):
        parts.append(f"mora em {facts['cidade']}")
    g = facts.get("gosta")
    if g:
        parts.append("gosta de " + ", ".join(g if isinstance(g, list) else [g]))
    if not parts:
        return ""
    return "Lembra dessa pessoa: " + "; ".join(parts) + "."


def tg(method, payload=None, timeout=35):
    data = json.dumps(payload or {}).encode() if payload is not None else None
    req = urllib.request.Request(
        API + method, data=data, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "telegram-security-bot"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"  [tg erro] {method} HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:200]}")
        return {"ok": False}
    except Exception as e:
        print(f"  [tg erro] {method}: {e}")
        return {"ok": False}


def send(chat_id, text, reply_to=None):
    # Telegram corta em 4096 caracteres
    for i in range(0, len(text), 4000):
        part = text[i:i + 4000]
        payload = {"chat_id": chat_id, "text": part}
        if reply_to and i == 0:
            payload["reply_to_message_id"] = reply_to
        r = tg("sendMessage", payload)
        if not r.get("ok"):
            print("  [tg erro] sendMessage falhou")
            return False
    return True


def download_file(file_id):
    """Baixa um arquivo do Telegram (getFile) e devolve o caminho local."""
    r = tg("getFile", {"file_id": file_id}, timeout=30)
    fp = (r.get("result") or {}).get("file_path")
    if not fp:
        return None
    url = f"https://api.telegram.org/file/bot{TOKEN}/{fp}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "telegram-security-bot"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
        suffix = os.path.splitext(fp)[1] or ".bin"
        fd, path = tempfile.mkstemp(suffix=suffix, prefix="tgmedia_")
        os.write(fd, data)
        os.close(fd)
        return path
    except Exception as e:
        print("  [tg erro] download:", e)
        return None


def extract_frame(video_path):
    """Extrai 1 frame (1s) de um video/GIF com ffmpeg. None se sem ffmpeg."""
    if not shutil.which("ffmpeg"):
        return None
    try:
        out = video_path + ".frame.jpg"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", video_path,
                        "-vframes", "1", out], timeout=30, check=True)
        return out if os.path.exists(out) else None
    except Exception as e:
        print("  [midia] ffmpeg falhou:", e)
        return None


def media_context(msg):
    """Monta o contexto de uma mensagem de midia pro generate_chat.
    Retorna (rotulo_pro_historico, texto_pro_chat) ou None.
    Apaga os arquivos temporários baixados depois de descrever."""
    tmp = []
    try:
        # figurinha: emoji + nome do pack ja dizem quase tudo
        st = msg.get("sticker")
        if st:
            emoji = st.get("emoji") or ""
            pack = st.get("set_name") or ""
            ctx = f"a pessoa mandou uma figurinha {emoji} do pack {pack or 'sem nome'}"
            return (f"[figurinha {emoji}]", ctx)
        # GIF (animation) ou video: frame ou thumb -> visao
        for key, nome in (("animation", "GIF"), ("video", "vídeo")):
            m = msg.get(key)
            if not m:
                continue
            dur = m.get("duration") or 0
            path = None
            frame = None
            fid = m.get("file_id")
            if fid:
                path = download_file(fid)
                if path:
                    tmp.append(path)
                    frame = extract_frame(path)
                    if frame and frame != path:
                        tmp.append(frame)
            if not frame and msg.get("thumb"):
                frame = download_file(msg["thumb"].get("file_id"))
                if frame:
                    tmp.append(frame)
            desc = ai.describe_image(frame) if frame else None
            if desc:
                ctx = f"a pessoa mandou um {nome} de {dur}s: {desc}"
            else:
                ctx = f"a pessoa mandou um {nome} de {dur}s e eu não consegui ver o conteúdo, reage no escuro pedindo pra ver"
            return (f"[{nome} {dur}s]", ctx)
        # foto: maior tamanho -> visao
        photos = msg.get("photo")
        if photos:
            biggest = photos[-1]
            path = download_file(biggest.get("file_id"))
            if path:
                tmp.append(path)
            desc = ai.describe_image(path) if path else None
            if desc:
                return ("[foto]", f"a pessoa mandou uma foto: {desc}")
            return ("[foto]", "a pessoa mandou uma foto e eu não consegui ver o conteúdo, reage pedindo pra ver")
        return None
    finally:
        for p in tmp:
            try:
                if p and os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def _trim_history(hist, keep=20):
    """Mantém só as últimas `keep` entradas (10 turnos) — a memória do chat
    não cresce sem limite durante a run."""
    if len(hist) > keep:
        del hist[:-keep]


def handle_message(msg):
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    chat_type = chat.get("type", "private")
    text = (msg.get("text") or msg.get("caption") or "").strip()
    if not chat_id:
        return
    sender = (msg.get("from") or {}).get("first_name", "mano")
    bot_name = "minhasafadezasbot"

    # em grupo, só fala quando marcam ele ou respondem ele
    if chat_type in ("group", "supergroup"):
        reply_to = msg.get("reply_to_message") or {}
        reply_from = (reply_to.get("from") or {}).get("username", "")
        mentioned = f"@{bot_name}" in text
        if not mentioned and reply_from != bot_name:
            return
        text = text.replace(f"@{bot_name}", "").strip() or text

    if text.lower() in ("/start", "/start@minhasafadezasbot"):
        send(chat_id,
             "🛡️ e aí, eu sou a IA de segurança defensiva do @minhasafadezasbot. "
             "eu ensino hacking ético e como se proteger: phishing, prompt injection, jailbreak, "
             "engenharia social, senha, golpe — e ajudo a testar a segurança dos TEUS próprios bots e modelos.\n\n"
             "manda tua dúvida aí. e lembra: eu não gero jailbreak nem ajudo a burlar filtro de ninguém — eu protejo, não ataco.",
             reply_to=msg.get("message_id"))
        return
    if text.lower().startswith("/help"):
        send(chat_id,
             "sou uma IA especialista em segurança defensiva 🛡️ o que eu faço: explico como ataques funcionam "
             "(phishing, prompt injection, jailbreak, engenharia social), ensino a se defender e ajudo a testar "
             "a segurança dos teus próprios bots e modelos.\n\n"
             "o que eu NÃO faço: não gero jailbreak, não crio IA sem censura e não ajudo a burlar filtro ou sistema de ninguém.\n\n"
             "/search <pergunta> busca na web, /imagem <descrição> gera uma foto, "
             "/esquecer apaga o que eu lembro de você. também sei clima, cotação do dólar e hora certa. "
             "em grupo me marca com @minhasafadezasbot",
             reply_to=msg.get("message_id"))
        return
    if text.lower() in ("/esquecer", "/esquecer@minhasafadezasbot"):
        memory.pop(chat_id, None)
        history.pop(chat_id, None)
        send(chat_id, "pronto, esqueci tudo que sabia de você 🤝 manda de novo que a gente começa do zero",
             reply_to=msg.get("message_id"))
        return
    if text.lower().startswith(("/imagem", "/imagem@minhasafadezasbot")):
        prompt = re.sub(r"^/imagem(@minhasafadezasbot)?\s*", "", text, flags=re.I).strip()
        if not prompt:
            send(chat_id, "manda /imagem + o que tu quer ver, tipo: /imagem um gato na praia ao pôr do sol",
                 reply_to=msg.get("message_id"))
            return
        url = ai.image_url(prompt)
        if not url:
            send(chat_id, "não consegui gerar essa imagem, tenta de novo aí",
                 reply_to=msg.get("message_id"))
            return
        tg("sendChatAction", {"chat_id": chat_id, "action": "upload_photo"})
        r = tg("sendPhoto", {"chat_id": chat_id, "photo": url,
                              "caption": prompt[:200]}, timeout=60)
        if not r.get("ok"):
            send(chat_id, "a imagem não saiu dessa vez, tenta de novo aí",
                 reply_to=msg.get("message_id"))
        return

    # midia sem texto: figurinha, GIF, video, foto
    media = None
    if not text:
        media = media_context(msg)
        if not media:
            return
        label, text = media
    else:
        label = None

    hist = history.setdefault(chat_id, [])
    if not media:
        learn_facts(chat_id, text)
    tg("sendChatAction", {"chat_id": chat_id, "action": "typing"})
    reply = ""
    try:
        reply = ai.generate_chat(text, history=tuple(hist[-10:]),
                                 memory=memory_line(chat_id),
                                 persona=aie.TELEGRAM_CHAT_SYSTEM)
    except Exception as e:
        print("  [ia erro]", e)
    if not reply:
        reply = "minha IA bugou aqui, manda de novo aí que eu tento de novo"
    hist.append((sender, label or text))
    # se a resposta foi o dodge de fallback, nao entra no historico:
    # senao a recusa envenena o proximo turno e o modelo recusa de novo
    if not reply.startswith("não consegui responder agora"):
        hist.append(("Segurança", reply))
    _trim_history(hist)
    print(f"  [chat {chat_id}] {sender}: {text[:80]} -> {reply[:80]}")
    send(chat_id, reply, reply_to=msg.get("message_id"))


def main():
    deadline = time.time() + RUN_MINUTES * 60
    offset = None
    me = tg("getMe")
    print("[ok] bot:", (me.get("result") or {}).get("username"))
    while time.time() < deadline:
        r = tg("getUpdates", {"offset": offset, "timeout": 30, "allowed_updates": ["message"]}, timeout=35)
        if not r.get("ok"):
            time.sleep(5)
            continue
        for upd in r.get("result", []):
            offset = upd["update_id"] + 1
            msg = upd.get("message")
            if msg:
                try:
                    handle_message(msg)
                except Exception as e:
                    print("  [erro msg]", e)
    print("[i] fim da run do Telegram.")


if __name__ == "__main__":
    main()
