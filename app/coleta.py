"""Coleta de pauta: RSS e Steam News, com deduplicação e pontuação por palavra-chave."""
import hashlib
import html
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import feedparser
import httpx
from sqlalchemy.orm import Session

from app import ajustes
from app.models import Fonte, Item, agora

log = logging.getLogger(__name__)

STEAM_URL = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"
USER_AGENT = "Mozilla/5.0 (compatible; pauta-bot/1.0)"
TAG_RE = re.compile(r"<[^>]+>|\[/?[a-z0-9=*]+\]", re.I)  # HTML e BBCode da Steam


def limpar(texto: str, limite: int = 1200) -> str:
    texto = html.unescape(TAG_RE.sub(" ", texto or ""))
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto[:limite]


def hash_item(link: str, titulo: str) -> str:
    base = (link.split("?")[0].rstrip("/") or titulo).lower().strip()
    return hashlib.sha256(base.encode()).hexdigest()


def pontuar(titulo: str, resumo: str, publicado_em: datetime | None, pesos: dict[str, float]) -> float:
    texto_titulo = titulo.lower()
    texto_resumo = resumo.lower()
    score = 0.0
    for termo, peso in pesos.items():
        padrao = r"(?<!\w)" + re.escape(termo) + r"(?!\w)"
        if re.search(padrao, texto_titulo):
            score += peso
        elif re.search(padrao, texto_resumo):
            score += peso / 2
    if publicado_em:
        horas = (agora() - publicado_em).total_seconds() / 3600
        if horas <= 24:
            score += 2
        elif horas <= 72:
            score += 1
    return round(score, 2)


def _data_rss(entry) -> datetime | None:
    for campo in ("published_parsed", "updated_parsed"):
        valor = entry.get(campo)
        if valor:
            return datetime(*valor[:6])
    bruto = entry.get("published") or entry.get("updated")
    if bruto:
        try:
            return parsedate_to_datetime(bruto).astimezone(timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError):
            return None
    return None


def buscar_rss(cliente: httpx.Client, url: str) -> list[dict]:
    resp = cliente.get(url)
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)
    saida = []
    for e in feed.entries[:30]:
        titulo = limpar(e.get("title", ""), 500)
        link = e.get("link", "")
        if not titulo or not link:
            continue
        saida.append(
            {
                "titulo": titulo,
                "link": link,
                "resumo": limpar(e.get("summary", "") or e.get("description", "")),
                "publicado_em": _data_rss(e),
            }
        )
    return saida


def buscar_steam(cliente: httpx.Client, appid: str) -> list[dict]:
    resp = cliente.get(STEAM_URL, params={"appid": appid, "count": 15, "maxlength": 1200, "format": "json"})
    resp.raise_for_status()
    saida = []
    for n in resp.json().get("appnews", {}).get("newsitems", []):
        saida.append(
            {
                "titulo": limpar(n.get("title", ""), 500),
                "link": n.get("url", ""),
                "resumo": limpar(n.get("contents", "")),
                "publicado_em": datetime.fromtimestamp(n["date"], timezone.utc).replace(tzinfo=None)
                if n.get("date")
                else None,
            }
        )
    return saida


def coletar(db: Session, cliente: httpx.Client | None = None, max_idade_dias: int = 7) -> dict:
    """Busca todas as fontes ativas e grava os itens novos. Retorna um resumo."""
    pesos = ajustes.palavras_chave(db)
    limite_idade = agora() - timedelta(days=max_idade_dias)
    proprio = cliente is None
    cliente = cliente or httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    resumo = {"fontes": 0, "novos": 0, "erros": []}
    try:
        for fonte in db.query(Fonte).filter(Fonte.ativo.is_(True)).all():
            resumo["fontes"] += 1
            try:
                brutos = buscar_steam(cliente, fonte.alvo) if fonte.tipo == "steam" else buscar_rss(cliente, fonte.alvo)
                fonte.ultimo_erro = None
            except Exception as exc:  # uma fonte fora do ar não para as outras
                log.warning("fonte %s falhou: %s", fonte.nome, exc)
                fonte.ultimo_erro = str(exc)[:500]
                resumo["erros"].append(f"{fonte.nome}: {exc}")
                continue
            vistos: set[str] = set()
            for b in brutos:
                if b["publicado_em"] and b["publicado_em"] < limite_idade:
                    continue
                h = hash_item(b["link"], b["titulo"])
                if h in vistos or db.query(Item.id).filter_by(hash=h).first():
                    continue
                vistos.add(h)
                db.add(
                    Item(
                        fonte_id=fonte.id,
                        titulo=b["titulo"],
                        link=b["link"],
                        resumo=b["resumo"],
                        hash=h,
                        publicado_em=b["publicado_em"],
                        score=pontuar(b["titulo"], b["resumo"], b["publicado_em"], pesos),
                    )
                )
                resumo["novos"] += 1
            db.commit()
    finally:
        if proprio:
            cliente.close()
    return resumo


def melhores_itens(db: Session, quantidade: int, score_minimo: float) -> list[Item]:
    return (
        db.query(Item)
        .filter(Item.usado.is_(False), Item.score >= score_minimo)
        .order_by(Item.score.desc(), Item.publicado_em.desc())
        .limit(quantidade)
        .all()
    )
