"""Aprovação pelo WhatsApp via Evolution API.

Sem Evolution configurada, as mensagens só vão para o log (o painel continua funcionando).
"""
import base64
import logging
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)


def configurado() -> bool:
    s = get_settings()
    return bool(s.evolution_url and s.evolution_api_key and s.evolution_instance and s.whatsapp_admin)


def _post(caminho: str, corpo: dict, cliente: httpx.Client | None = None) -> None:
    s = get_settings()
    url = f"{s.evolution_url.rstrip('/')}/{caminho}/{s.evolution_instance}"
    proprio = cliente is None
    cliente = cliente or httpx.Client(timeout=60)
    try:
        resp = cliente.post(url, json=corpo, headers={"apikey": s.evolution_api_key})
        resp.raise_for_status()
    finally:
        if proprio:
            cliente.close()


def enviar_texto(texto: str, cliente: httpx.Client | None = None) -> bool:
    if not configurado():
        log.info("[whatsapp desligado] %s", texto)
        return False
    _post("message/sendText", {"number": get_settings().whatsapp_admin, "text": texto}, cliente)
    return True


def enviar_midia(arquivo: Path, legenda: str, cliente: httpx.Client | None = None) -> bool:
    """Manda em base64: a Evolution não precisa alcançar o storage."""
    if not configurado():
        log.info("[whatsapp desligado] mídia %s | %s", arquivo.name, legenda[:80])
        return False
    tipo = mimetypes.guess_type(arquivo.name)[0] or "application/octet-stream"
    _post(
        "message/sendMedia",
        {
            "number": get_settings().whatsapp_admin,
            "mediatype": "video" if tipo.startswith("video") else "image",
            "mimetype": tipo,
            "caption": legenda,
            "fileName": arquivo.name,
            "media": base64.b64encode(arquivo.read_bytes()).decode(),
        },
        cliente,
    )
    return True


# ---------- webhook ----------
@dataclass
class Mensagem:
    numero: str
    texto: str


def extrair_mensagem(payload: dict) -> Mensagem | None:
    """Lê o evento messages.upsert da Evolution. Ignora o que o próprio bot enviou."""
    if payload.get("event", "messages.upsert").lower().replace("_", ".") != "messages.upsert":
        return None
    dados = payload.get("data") or {}
    if isinstance(dados, list):
        dados = dados[0] if dados else {}
    chave = dados.get("key") or {}
    if chave.get("fromMe"):
        return None
    msg = dados.get("message") or {}
    texto = msg.get("conversation") or (msg.get("extendedTextMessage") or {}).get("text") or ""
    # contatos @lid trazem o número real em remoteJidAlt
    jid = chave.get("remoteJidAlt") or chave.get("remoteJid") or ""
    if jid.endswith("@lid") and chave.get("remoteJid", "").endswith("@s.whatsapp.net"):
        jid = chave["remoteJid"]
    numero = re.sub(r"\D", "", jid.split("@")[0])
    if not texto.strip() or not numero:
        return None
    return Mensagem(numero=numero, texto=texto.strip())


def e_admin(numero: str) -> bool:
    admin = re.sub(r"\D", "", get_settings().whatsapp_admin)
    # aceita com ou sem o 9º dígito (números antigos do Brasil)
    return bool(admin) and (numero == admin or numero[-8:] == admin[-8:] and numero[:4] == admin[:4])


@dataclass
class Comando:
    acao: str  # aprovar | nova_legenda | descartar | legenda | ideia | post | status | ajuda
    post_id: int | None = None
    texto: str = ""
    nicho: str = ""
    formato: str = ""


_ACOES = {
    "1": "aprovar", "ok": "aprovar", "aprovar": "aprovar", "aprova": "aprovar", "sim": "aprovar",
    "2": "nova_legenda", "nova": "nova_legenda", "outra": "nova_legenda",
    "3": "descartar", "descartar": "descartar", "descarta": "descartar", "nao": "descartar", "não": "descartar",
}


def interpretar(texto: str) -> Comando:
    t = texto.strip()
    baixo = t.lower()

    m = re.match(r"^/?ideia(?:\s+(dev|games))?\s*[:\-]?\s*(.+)$", t, re.I | re.S)
    if m:
        return Comando("ideia", texto=m.group(2).strip(), nicho=(m.group(1) or "dev").lower())

    m = re.match(r"^/post\s+(dev|games)\s+(carrossel|imagem|reels)\s+(.+)$", t, re.I | re.S)
    if m:
        return Comando("post", nicho=m.group(1).lower(), formato=m.group(2).lower(), texto=m.group(3).strip())

    m = re.match(r"^legenda\s*#?(\d+)?\s*:\s*(.+)$", t, re.I | re.S)
    if m:
        return Comando("legenda", post_id=int(m.group(1)) if m.group(1) else None, texto=m.group(2).strip())

    if baixo in ("status", "/status", "fila"):
        return Comando("status")

    m = re.match(r"^(\S+)(?:\s+#?(\d+))?$", baixo)
    if m and m.group(1) in _ACOES:
        return Comando(_ACOES[m.group(1)], post_id=int(m.group(2)) if m.group(2) else None)

    return Comando("ajuda")


AJUDA = (
    "Comandos:\n"
    "• *1 12* ou *ok 12*: aprova o post #12 e agenda\n"
    "• *2 12*: gera outra legenda\n"
    "• *3 12*: descarta\n"
    "• *legenda 12: texto novo*: troca a legenda\n"
    "• */ideia games texto*: guarda uma ideia\n"
    "• */post dev carrossel tema*: cria um rascunho agora\n"
    "• *status*: resumo da fila\n"
    "Sem o número, vale para o último rascunho."
)
