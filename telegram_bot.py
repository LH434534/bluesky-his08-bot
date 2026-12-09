#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""telegram_bot.py — o bot do Telegram @minhasafadezasbot, PRIVADO e só
do dono (@thiairo), usando ai_engine.py com o Qwen4-35B-A3B-Uncensored
via AIMLAPI (API hospedada, sem arquivo GGUF local).

Como funciona:
  - Long polling na API do Telegram (só stdlib, sem dependência nova):
    getUpdates com timeout 30s, responde, confirma o offset no próximo
    getUpdates — assim nenhuma mensagem se perde nem se repete entre runs.
  - Cada run roda por TG_RUN_MINUTES (padrão 110 min, quase tempo real)
    e morre; o cron do GitHub + o gatilho do Muse disparam de novo, igual ao
    bot do Bluesky. Se a run morrer, o gatilho de 15 min dispara outra.
    Não é 24/7 numa run só — é run curta e repetida.
  - PRIVADO: só o dono fala com o bot. is_owner() confere o username
    (TELEGRAM_OWNER_USERNAME, padrão "thiairo") e, se setado, o ID
    numérico (TELEGRAM_OWNER_ID). Quem não é o dono é ignorado
    silenciosamente — sem resposta, sem histórico, sem gastar provider.
    Se nenhum dos dois estiver setado no env (secret ausente vira string
    vazia no workflow), o gate fica aberto pra não quebrar o bot antes
    do secret chegar; com pelo menos um setado, só o dono passa.
  - A IA é SÓ o Qwen4-35B-A3B-Uncensored via AIMLAPI (OpenAI-compatível),
    sem nenhum fallback: sem a chave, ou com a API fora do ar, o bot
    avisa que o modelo tá indisponível em vez de responder com outro
    modelo. NENHUM arquivo GGUF é baixado: o modelo de 23-60GB não
    caberia no runner (~7GB de RAM).
  - No privado responde tudo. Em grupo só responde quando marcam
    @minhasafadezasbot ou respondem uma mensagem dele — e só pro dono.
  - Também 'vê' figurinha, GIF, vídeo e foto: baixa o arquivo, descreve
    com visão (ai_engine.describe_image) e reage ao conteúdo de verdade.
  - Voz: transcrição de voz (Groq Whisper) está DESLIGADA — o workflow
    não passa mais GROQ_API_KEY, porque o chat agora é só o Qwen4 via
    AIMLAPI. Mensagem de voz recebe um aviso e o dono manda em texto.
  - Menu com botões inline, /modo curto|detalhado por usuário, /perfil,
    /ping, /status, anti-flood (máx 8 msgs/min por usuário, sem banir),
    resposta progressiva (placeholder editado), e persistência leve de
    preferências/memória em telegram_state.json (só modo + fatos
    extraídos — nunca texto de conversa, token ou dado sensível).

Env:
  TELEGRAM_BOT_TOKEN (obrigatório, via secret do GitHub)
  TELEGRAM_OWNER_USERNAME (padrão "thiairo", via secret do GitHub)
  TELEGRAM_OWNER_ID (opcional, via secret do GitHub)
  AI_API_KEY (obrigatório pro chat funcionar, via secret: sem ela o bot
    avisa que o modelo tá indisponível em vez de responder)
  AI_API_URL / AI_MODEL (opcional, via secret; padrão AIMLAPI + Qwen4)
  TG_RUN_MINUTES (padrão 110)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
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

# --- owner gate (bot PRIVADO) ---
# Só o dono (@thiairo) fala com o bot. TELEGRAM_OWNER_USERNAME tem
# padrão "thiairo" quando a variável nem existe no env; quando o
# workflow passa o secret ausente, a variável chega vazia ("") e o
# gate fica aberto (comportamento antigo) pra não quebrar o bot antes
# do secret chegar. Com pelo menos um dos dois setado, só o dono passa.
def _owner_config():
    username = os.environ.get("TELEGRAM_OWNER_USERNAME", "thiairo").strip()
    owner_id = os.environ.get("TELEGRAM_OWNER_ID", "").strip()
    return username, owner_id


def _norm_username(u):
    return (u or "").strip().lstrip("@").lower()


def is_owner(from_id=None, username=None):
    """True só pro dono. Lê o env a cada chamada (pra teste e pra
    secret que muda entre runs). Sem dono configurado, aberto."""
    owner_username, owner_id = _owner_config()
    if not owner_username and not owner_id:
        return True
    if owner_id and str(from_id) == owner_id:
        return True
    if owner_username and _norm_username(username) == _norm_username(owner_username):
        return True
    return False

if not TOKEN:
    print("[!] Sem TELEGRAM_BOT_TOKEN (secret do GitHub).")
    sys.exit(1)

ai = aie.AIEngine()
print("[ia] chat=SÓ Qwen4-35B-A3B-Uncensored via AIMLAPI — "
      + ("chave presente" if os.environ.get("AI_API_KEY", "").strip()
         else "SEM AI_API_KEY (o chat vai responder indisponível)"))

START_TIME = time.time()
updates_processed = 0

# histórico curto por chat (só na memória desta run)
history = {}

# memória simples de longo prazo (só na run): poucos fatos por chat
# (nome, cidade, gostos), extraídos por regex, no máximo 10 por chat.
# /esquecer apaga tudo do chat. Persistida em telegram_state.json.
memory = {}
MEMORY_MAX_FACTS = 10

# preferências por chat: {"curto"|"detalhado"} — padrão "detalhado".
prefs = {}

# última troca por chat, p/ os botões "ver detalhes" / "explicar mais" /
# "resumir": {"user": texto, "reply": resposta completa, "message_id": id}.
last_exchange = {}

# --- persistência leve (telegram_state.json) ---
# Só modo + fatos já extraídos por learn_facts. NUNCA texto de conversa,
# token ou dado sensível. Salvo no fim da run; o workflow commita o
# arquivo de volta p/ o repo se ele mudou.
STATE_PATH = os.path.join(BASE, "telegram_state.json")


def load_state(path=None):
    """Carrega prefs + memória de telegram_state.json, se existir.
    Retorna True se carregou, False se não há arquivo ou está inválido."""
    p = path or STATE_PATH
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    raw_prefs = data.get("prefs") or {}
    raw_mem = data.get("memory") or {}
    if isinstance(raw_prefs, dict):
        prefs.clear()
        for k, v in raw_prefs.items():
            try:
                cid = int(k)
            except (TypeError, ValueError):
                continue
            if v in ("curto", "detalhado"):
                prefs[cid] = v
    if isinstance(raw_mem, dict):
        memory.clear()
        for k, v in raw_mem.items():
            try:
                cid = int(k)
            except (TypeError, ValueError):
                continue
            if isinstance(v, dict):
                clean = {str(fk): fv for fk, fv in v.items()
                         if isinstance(fv, (str, list))}
                if clean:
                    memory[cid] = clean
    return True


def save_state(path=None):
    """Salva prefs + memória em telegram_state.json (atômico, tmp+replace).
    Nunca inclui histórico, texto de conversa, token ou segredo."""
    p = path or STATE_PATH
    data = {"prefs": {str(k): v for k, v in prefs.items()},
            "memory": {str(k): v for k, v in memory.items()}}
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, p)
        return True
    except OSError as e:
        print("  [estado] nao consegui salvar:", e)
        return False


load_state()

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


def get_modo(chat_id):
    return prefs.get(chat_id, "detalhado")


def set_modo(chat_id, modo):
    prefs[chat_id] = modo


# --- anti-flood: token bucket simples por usuário ---
# Máx 8 mensagens/min por usuário. Quando estoura, avisa em PT-BR e
# ignora a mensagem — sem banir ninguém.
FLOOD_MAX_PER_MIN = 8
FLOOD_WINDOW_S = 60
_flood_stamps = {}
_flood_warned_at = {}


def _flood_limited(user_id):
    now = time.monotonic()
    stamps = [t for t in _flood_stamps.get(user_id, [])
              if now - t < FLOOD_WINDOW_S]
    if len(stamps) >= FLOOD_MAX_PER_MIN:
        _flood_stamps[user_id] = stamps
        return True
    stamps.append(now)
    _flood_stamps[user_id] = stamps
    return False


def _flood_warn_due(user_id):
    """Avisa no máx 1x a cada 10s, pra não spammar o aviso."""
    now = time.monotonic()
    last = _flood_warned_at.get(user_id, 0)
    if now - last < 10:
        return False
    _flood_warned_at[user_id] = now
    return True


# --- throttle de envio: ~1 msg/s por chat ---
SEND_MIN_INTERVAL_S = 1.0
_last_send = {}


def _throttle(chat_id):
    if SEND_MIN_INTERVAL_S <= 0:
        return
    now = time.monotonic()
    last = _last_send.get(chat_id, 0)
    wait = SEND_MIN_INTERVAL_S - (now - last)
    if wait > 0:
        time.sleep(wait)
    _last_send[chat_id] = time.monotonic()


def tg(method, payload=None, timeout=35):
    """Chama a API do Telegram. Em HTTP 429 lê retry_after e espera antes
    de retentar 1x. Devolve o JSON; em erro, {"ok": False, "error_code": N}."""
    data = json.dumps(payload or {}).encode() if payload is not None else None
    req = urllib.request.Request(
        API + method, data=data, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "telegram-security-bot"})
    for attempt in (0, 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:500]
            try:
                info = json.loads(body)
            except Exception:
                info = {}
            if e.code == 429 and attempt == 0:
                retry_after = ((info.get("parameters") or {}).get("retry_after")) or 1
                try:
                    retry_after = float(retry_after)
                except (TypeError, ValueError):
                    retry_after = 1
                retry_after = min(max(retry_after, 1), 60)
                print(f"  [tg] 429 em {method}, esperando {retry_after:g}s e retentando")
                time.sleep(retry_after)
                continue
            print(f"  [tg erro] {method} HTTP {e.code}: {body[:200]}")
            return {"ok": False, "error_code": e.code,
                    "description": info.get("description", body[:200])}
        except Exception as e:
            print(f"  [tg erro] {method}: {e}")
            return {"ok": False}
    return {"ok": False}


def send(chat_id, text, reply_to=None, reply_markup=None):
    # Telegram corta em 4096 caracteres
    _throttle(chat_id)
    for i in range(0, len(text), 4000):
        part = text[i:i + 4000]
        payload = {"chat_id": chat_id, "text": part}
        if reply_to and i == 0:
            payload["reply_to_message_id"] = reply_to
        if reply_markup and i == 0:
            payload["reply_markup"] = reply_markup
        r = tg("sendMessage", payload)
        if not r.get("ok"):
            print("  [tg erro] sendMessage falhou")
            return False
    return True


# --- comandos e teclados inline ---
COMMANDS = [
    ("start", "começar — o que eu faço"),
    ("help", "ajuda e comandos"),
    ("menu", "mostrar o menu de botões"),
    ("search", "buscar na web: /search <pergunta>"),
    ("imagem", "gerar imagem: /imagem <descrição>"),
    ("modo", "resposta curta ou detalhada"),
    ("perfil", "o que eu lembro de você"),
    ("esquecer", "apagar o que eu lembro de você"),
    ("ping", "ver se estou online + latência"),
    ("status", "uptime e saúde do bot"),
]

START_TEXT = (
    "🔒 e aí, eu sou o teu bot privado, @thiairo — só tu fala comigo aqui. "
    "aqui é sem censura, sem filtro: pode perguntar, pedir, falar do que tu quiser, manda aí."
)

HELP_TEXT = (
    "🔒 ajuda — bot privado (só o dono, @thiairo)\n"
    "IA: Qwen4 sem censura, zero filtros.\n\n"
    "comandos:\n"
    "/start — começar\n"
    "/help — esta ajuda\n"
    "/menu — menu de botões\n"
    "/search <pergunta> — busca na web\n"
    "/imagem <descrição> — gera uma foto\n"
    "/modo curto|detalhado — tamanho da resposta\n"
    "/perfil — o que eu lembro de você\n"
    "/esquecer — apaga o que eu lembro de você\n"
    "/ping — estou online?\n"
    "/status — uptime e saúde do bot\n\n"
    "também sei clima, cotação do dólar e hora certa. "
    "em grupo me marca com @minhasafadezasbot"
)

MENU_TEXT = "escolhe aí 👇"


def _kb(rows):
    """Monta reply_markup inline a partir de [(texto, callback_data)]."""
    return {"inline_keyboard": [
        [{"text": t, "callback_data": d} for t, d in row] for row in rows]}


def main_keyboard(modo_atual="detalhado"):
    return _kb([
        [("🌤️ clima SP", "tool:clima"), ("💵 dólar", "tool:fx")],
        [("📚 wiki", "tool:wiki"), ("🕐 hora SP", "tool:hora")],
        [("🎨 gerar imagem", "img"), ("🔎 buscar na web", "search")],
        [(f"⚙️ modo: {modo_atual}", "modo"), ("👤 meu perfil", "perfil")],
        [("❓ ajuda", "help")],
    ])


def reply_keyboard(truncated=False):
    rows = []
    if truncated:
        rows.append([("📖 ver detalhes", "detalhes")])
    rows.append([("💬 explicar mais", "mais"), ("✂️ resumir", "resumir")])
    rows.append([("🧹 novo assunto", "novo"), ("⚙️ modo", "modo")])
    return _kb(rows)


def _parse_command(text):
    """('/start@bot args') -> ('start', 'args'). Sem '/' -> (None, '')."""
    if not (text or "").startswith("/"):
        return None, ""
    parts = text.split(None, 1)
    head = parts[0][1:].lower()
    if "@" in head:
        head = head.split("@", 1)[0]
    args = parts[1].strip() if len(parts) > 1 else ""
    return head, args


def _uptime_str():
    s = int(time.time() - START_TIME)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h}h {m}min {s}s" if h else f"{m}min {s}s"


def status_text():
    """NADA de segredo aqui: sem token, sem chave, sem quota. O último
    erro da IA, quando houver, é só tipo/mensagem do erro HTTP — nunca
    contém a chave."""
    owner_username, _ = _owner_config()
    err = getattr(ai, "_last_aimlapi_error", None)
    return (
        "🔒 status do bot (privado)\n"
        f"• dono: @{owner_username or 'não configurado'}\n"
        f"• online há {_uptime_str()}\n"
        f"• updates processados: {updates_processed}\n"
        f"• IA: Qwen4-35B-A3B-Uncensored (AIMLAPI, só)\n"
        + (f"• último erro da IA: {err}\n" if err else "")
        + f"• chats ativos nesta run: {len(history)}"
    )


def perfil_text(chat_id):
    facts = memory.get(chat_id) or {}
    lines = ["👤 o que eu lembro de você:"]
    if facts.get("nome"):
        lines.append(f"• nome: {facts['nome']}")
    if facts.get("cidade"):
        lines.append(f"• mora em: {facts['cidade']}")
    g = facts.get("gosta")
    if g:
        lines.append("• gosta de: " + ", ".join(g if isinstance(g, list) else [g]))
    if len(lines) == 1:
        lines.append("• ainda não sei nada — me conta teu nome ou onde tu mora 🙂")
    lines.append(f"• modo de resposta: {get_modo(chat_id)}")
    return "\n".join(lines)


def _truncate_curto(text, limit=400):
    """Corta p/ ~400 chars sem quebrar palavra. Devolve (texto, cortou?)."""
    if len(text) <= limit:
        return text, False
    cut = text[:limit]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + "…", True


def _shorten(text, limit=300):
    """Versão curta local (sem gastar provider), sem quebrar palavra."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + "…"


# --- resposta progressiva ---
PLACEHOLDER = "🛡️ pensando…"


def _send_placeholder(chat_id):
    """Envia o placeholder e devolve o message_id, ou None se falhou."""
    _throttle(chat_id)
    r = tg("sendMessage", {"chat_id": chat_id, "text": PLACEHOLDER})
    if r.get("ok"):
        return (r.get("result") or {}).get("message_id")
    return None


def _deliver(chat_id, message_id, text, reply_to=None, reply_markup=None):
    """Edita o placeholder com a resposta final; se a edição falhar (ou
    não houver placeholder), manda via send(). Devolve o message_id
    editado ou None."""
    chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
    if message_id:
        if chunks[0] == PLACEHOLDER:
            return message_id
        payload = {"chat_id": chat_id, "message_id": message_id,
                   "text": chunks[0]}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        r = tg("editMessageText", payload)
        if r.get("ok"):
            for extra in chunks[1:]:
                send(chat_id, extra)
            return message_id
        print("  [tg] editMessageText falhou, caindo p/ send")
    for i, part in enumerate(chunks):
        send(chat_id, part, reply_to=reply_to if i == 0 else None)
    return None


def _chat_with_typing(chat_id, fn):
    """Roda fn() (generate_chat, pode levar até 45s) reenviando o
    sendChatAction typing a cada ~4s — a action expira em ~5s."""
    box = {}

    def _run():
        try:
            box["reply"] = fn()
        except Exception as e:
            box["error"] = e

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    while t.is_alive():
        tg("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        t.join(timeout=4)
    if "error" in box:
        raise box["error"]
    return box.get("reply")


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


def _handle_voice(msg, chat_id):
    """Transcreve a mensagem de voz e devolve o texto, ou None se não
    deu pra ouvir (já avisa o usuário). Sem GROQ_API_KEY, explica que
    voz precisa da chave gratuita e que texto funciona."""
    voice = msg.get("voice") or {}
    if not os.environ.get("GROQ_API_KEY", "").strip():
        send(chat_id,
             "transcrição de voz tá desligada agora — o bot só usa o Qwen4 no chat 😅\n"
             "manda em texto que funciona normal.",
             reply_to=msg.get("message_id"))
        return None
    transcribe = getattr(ai, "transcribe_audio", None)
    if transcribe is None:
        send(chat_id, "transcrição de voz indisponível nesta versão — manda em texto 🙂",
             reply_to=msg.get("message_id"))
        return None
    path = download_file(voice.get("file_id"))
    if not path:
        send(chat_id, "não consegui baixar esse áudio, manda de novo aí",
             reply_to=msg.get("message_id"))
        return None
    try:
        text = transcribe(path)
    finally:
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass
    if not (text or "").strip():
        send(chat_id, "não consegui entender esse áudio, manda de novo ou escreve em texto 🙂",
             reply_to=msg.get("message_id"))
        return None
    return text.strip()


def handle_message(msg):
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    chat_type = chat.get("type", "private")
    text = (msg.get("text") or msg.get("caption") or "").strip()
    if not chat_id:
        return
    user_id = (msg.get("from") or {}).get("id") or chat_id
    sender = (msg.get("from") or {}).get("first_name", "mano")
    sender_username = (msg.get("from") or {}).get("username") or ""
    bot_name = "minhasafadezasbot"

    # owner gate (bot PRIVADO): quem não é o dono é ignorado
    # silenciosamente — sem resposta, sem histórico, sem gastar provider.
    # Vale pro privado e pro grupo, antes de qualquer outra coisa.
    if not is_owner(user_id, sender_username):
        return

    # em grupo, só fala quando marcam ele ou respondem ele
    if chat_type in ("group", "supergroup"):
        reply_to = msg.get("reply_to_message") or {}
        reply_from = (reply_to.get("from") or {}).get("username", "")
        mentioned = f"@{bot_name}" in text
        if not mentioned and reply_from != bot_name:
            return
        text = text.replace(f"@{bot_name}", "").strip() or text

    # anti-flood: máx 8 msgs/min por usuário, aviso amigável, sem banir
    if _flood_limited(user_id):
        if _flood_warn_due(user_id):
            send(chat_id,
                 "calma aí 😅 manda no máx 8 mensagens por minuto, senão o Telegram pode me bloquear — "
                 "espera um pouquinho e manda de novo")
        return

    cmd, args = _parse_command(text)

    if cmd == "start":
        send(chat_id, START_TEXT, reply_to=msg.get("message_id"))
        tg("sendMessage", {"chat_id": chat_id, "text": MENU_TEXT,
                           "reply_markup": main_keyboard(get_modo(chat_id))})
        return
    if cmd == "help":
        send(chat_id, HELP_TEXT, reply_to=msg.get("message_id"))
        return
    if cmd == "menu":
        tg("sendMessage", {"chat_id": chat_id, "text": MENU_TEXT,
                           "reply_markup": main_keyboard(get_modo(chat_id))})
        return
    if cmd == "ping":
        t0 = time.time()
        r = tg("getMe")
        ms = int((time.time() - t0) * 1000)
        if r.get("ok"):
            send(chat_id, f"pong 🏓 — API do Telegram em {ms} ms",
                 reply_to=msg.get("message_id"))
        else:
            send(chat_id, "pong 🏓 — mas não consegui medir a latência agora (API não respondeu)",
                 reply_to=msg.get("message_id"))
        return
    if cmd == "status":
        send(chat_id, status_text(), reply_to=msg.get("message_id"))
        return
    if cmd == "modo":
        arg = args.lower()
        if arg in ("curto", "detalhado"):
            set_modo(chat_id, arg)
            detalhe = ("respostas curtas (~400 caracteres) + botão pra ver tudo"
                       if arg == "curto" else "respostas completas, sem corte")
            send(chat_id, f"modo {arg} ativado ✅ {detalhe}",
                 reply_to=msg.get("message_id"),
                 reply_markup=_kb([[("🔄 trocar modo", "modo")]]))
        else:
            send(chat_id,
                 f"modo atual: {get_modo(chat_id)}\n"
                 "usa /modo curto (resposta curta + botão ver detalhes) "
                 "ou /modo detalhado (resposta completa).",
                 reply_to=msg.get("message_id"),
                 reply_markup=_kb([[("🔄 trocar modo", "modo")]]))
        return
    if cmd == "perfil":
        send(chat_id, perfil_text(chat_id), reply_to=msg.get("message_id"))
        return
    if cmd == "esquecer":
        memory.pop(chat_id, None)
        history.pop(chat_id, None)
        last_exchange.pop(chat_id, None)
        send(chat_id, "pronto, esqueci tudo que sabia de você 🤝 manda de novo que a gente começa do zero",
             reply_to=msg.get("message_id"))
        return
    if cmd == "search" and not args:
        send(chat_id, "manda /search + tua pergunta, tipo: /search quem ganhou o jogo ontem?",
             reply_to=msg.get("message_id"))
        return
    if cmd == "imagem":
        prompt = args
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

    # voz: transcreve e alimenta o chat como texto
    if msg.get("voice") and not text:
        text = _handle_voice(msg, chat_id)
        if not text:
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
    placeholder_id = _send_placeholder(chat_id)
    reply = ""
    try:
        reply = _chat_with_typing(
            chat_id,
            lambda: ai.generate_chat(text, history=tuple(hist[-10:]),
                                     memory=memory_line(chat_id),
                                     persona=aie.TELEGRAM_PRIVATE_SYSTEM))
    except Exception as e:
        print("  [ia erro]", e)
    if not reply:
        reply = "minha IA bugou aqui, manda de novo aí que eu tento de novo"
    hist.append((sender, label or text))
    # se a resposta foi a falha honesta (modelo indisponível), nao entra
    # no historico: senao o erro envenena o proximo turno.
    if reply != aie.CHAT_UNAVAILABLE:
        hist.append(("Assistente", reply))
    _trim_history(hist)
    if get_modo(chat_id) == "curto":
        display, truncated = _truncate_curto(reply)
    else:
        display, truncated = reply, False
    final_id = _deliver(chat_id, placeholder_id, display,
                        reply_to=msg.get("message_id"),
                        reply_markup=reply_keyboard(truncated=truncated))
    last_exchange[chat_id] = {"user": text, "reply": reply,
                              "message_id": final_id or placeholder_id}
    print(f"  [chat {chat_id}] {sender}: {text[:80]} -> {reply[:80]}")


def handle_callback_query(cb):
    """Todo callback é respondido com answerCallbackQuery (obrigatório) e
    depois executado. callback_data curto (máx 64 bytes)."""
    cb_id = cb.get("id")
    msg = cb.get("message") or {}
    chat = msg.get("chat", {}) or {}
    chat_id = chat.get("id") or (cb.get("from") or {}).get("id")
    msg_id = msg.get("message_id")
    data = (cb.get("data") or "").strip()
    if not cb_id:
        return
    # owner gate (bot PRIVADO): botão de quem não é o dono é ignorado
    # silenciosamente, sem nem responder o callback.
    cb_from = cb.get("from") or {}
    if not is_owner(cb_from.get("id"), cb_from.get("username")):
        return
    # responde SEMPRE, antes de qualquer trabalho — o Telegram exige.
    tg("answerCallbackQuery", {"callback_query_id": cb_id})
    if not chat_id:
        return
    try:
        if data == "menu":
            tg("sendMessage", {"chat_id": chat_id, "text": MENU_TEXT,
                               "reply_markup": main_keyboard(get_modo(chat_id))})
        elif data == "help":
            send(chat_id, HELP_TEXT)
        elif data == "perfil":
            send(chat_id, perfil_text(chat_id))
        elif data == "modo":
            novo = "curto" if get_modo(chat_id) == "detalhado" else "detalhado"
            set_modo(chat_id, novo)
            send(chat_id, f"modo {novo} ativado ✅ (toca de novo pra trocar)",
                 reply_markup=_kb([[("🔄 trocar modo", "modo")]]))
        elif data in ("modo:curto", "modo:detalhado"):
            novo = data.split(":", 1)[1]
            set_modo(chat_id, novo)
            send(chat_id, f"modo {novo} ativado ✅")
        elif data.startswith("tool:"):
            tool = data.split(":", 1)[1]
            route = getattr(ai, "route_tools", None)
            if tool == "clima":
                out = route("qual o clima em São Paulo?") if route else ""
                send(chat_id, out or "não consegui ver o clima agora, tenta de novo aí")
            elif tool == "fx":
                out = route("quanto tá o dólar?") if route else ""
                send(chat_id, out or "não consegui ver a cotação agora, tenta de novo aí")
            elif tool == "hora":
                out = route("que horas são?") if route else ""
                send(chat_id, out or "não consegui ver a hora agora")
            elif tool == "wiki":
                send(chat_id, "manda /search <assunto> que eu resumo da Wikipedia pra você 📚\n"
                              "exemplo: /search Lil Peep")
            else:
                send(chat_id, "não conheço essa ferramenta — toca em /menu 🙂")
        elif data == "img":
            send(chat_id, "manda /imagem + o que tu quer ver, tipo: /imagem um gato na praia ao pôr do sol")
        elif data == "search":
            send(chat_id, "manda /search + tua pergunta, tipo: /search quem ganhou o jogo ontem?")
        elif data == "detalhes":
            last = last_exchange.get(chat_id)
            if last and last.get("reply"):
                r = tg("editMessageText", {"chat_id": chat_id, "message_id": msg_id,
                                           "text": last["reply"][:4096],
                                           "reply_markup": reply_keyboard(truncated=False)})
                if not r.get("ok"):
                    send(chat_id, last["reply"])
            else:
                send(chat_id, "não tenho a resposta completa guardada — manda a pergunta de novo 🙂")
        elif data == "mais":
            last = last_exchange.get(chat_id)
            if not last:
                send(chat_id, "manda uma pergunta primeiro que eu explico com detalhe 🙂")
                return
            hist = history.setdefault(chat_id, [])
            try:
                detalhada = _chat_with_typing(
                    chat_id,
                    lambda: ai.generate_chat(
                        "explica isso com mais detalhes e exemplos práticos: " + last["user"],
                        history=tuple(hist[-10:]), memory=memory_line(chat_id),
                        persona=aie.TELEGRAM_PRIVATE_SYSTEM))
            except Exception as e:
                print("  [ia erro]", e)
                detalhada = ""
            if not detalhada:
                send(chat_id, "não consegui detalhar agora, tenta de novo aí")
                return
            hist.append(("Assistente", detalhada))
            _trim_history(hist)
            last_exchange[chat_id] = {"user": last["user"], "reply": detalhada,
                                      "message_id": None}
            send(chat_id, detalhada)
        elif data == "resumir":
            last = last_exchange.get(chat_id)
            if not last or not last.get("reply"):
                send(chat_id, "não tenho nada pra resumir — manda uma pergunta primeiro 🙂")
                return
            curto = _shorten(last["reply"])
            r = tg("editMessageText", {"chat_id": chat_id, "message_id": msg_id,
                                       "text": curto,
                                       "reply_markup": reply_keyboard(truncated=True)})
            if not r.get("ok"):
                send(chat_id, curto)
        elif data == "novo":
            history.pop(chat_id, None)
            last_exchange.pop(chat_id, None)
            send(chat_id, "beleza, assunto novo 🧹 pode mandar a próxima")
        else:
            send(chat_id, "não conheço esse botão, toca em /menu 🙂")
    except Exception as e:
        print("  [erro callback]", e)


def main():
    global updates_processed
    deadline = time.time() + RUN_MINUTES * 60
    offset = None
    me = tg("getMe")
    print("[ok] bot:", (me.get("result") or {}).get("username"))
    try:
        tg("setMyCommands", {"commands": [
            {"command": c, "description": d} for c, d in COMMANDS]})
        while time.time() < deadline:
            r = tg("getUpdates", {"offset": offset, "timeout": 30,
                                  "allowed_updates": ["message", "callback_query"]},
                   timeout=35)
            if not r.get("ok"):
                if r.get("error_code") == 409:
                    print("[!] 409 Conflict: outro poller do bot já está ativo. "
                          "Encerrando esta run sem brigar — a outra continua.")
                    break
                time.sleep(5)
                continue
            for upd in r.get("result", []):
                offset = upd["update_id"] + 1
                updates_processed += 1
                try:
                    if upd.get("callback_query"):
                        handle_callback_query(upd["callback_query"])
                    elif upd.get("message"):
                        handle_message(upd["message"])
                except Exception as e:
                    print("  [erro update]", e)
    finally:
        save_state()
    print("[i] fim da run do Telegram.")


if __name__ == "__main__":
    main()
