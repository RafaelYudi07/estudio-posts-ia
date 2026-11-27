"""Ajustes editáveis pelo painel (tabela `config`) e dados iniciais."""
from sqlalchemy.orm import Session

from app.config import RAIZ, get_settings
from app.models import ConfigItem, Fonte

PADROES = {
    # horários de publicação no fuso local, separados por vírgula
    "horarios": "12:00,19:00",
    # quantos rascunhos automáticos criar por coleta (0 desliga)
    "rascunhos_por_coleta": "2",
    # pontuação mínima para uma notícia virar rascunho automático
    "score_minimo": "4",
    # palavra-chave:peso, uma por linha
    "palavras_chave": "\n".join(
        [
            "gta vi:5", "gta 6:5", "rockstar:3",
            "counter-strike:4", "cs2:5", "valve:2", "major:3",
            "ea sports fc:5", "fc 26:5", "ultimate team:3",
            "python:3", "javascript:3", "typescript:3", "github:2", "ia:2", "ai:2",
            "lançamento:2", "release:2", "update:2", "patch:2", "trailer:2",
        ]
    ),
    "voz": (RAIZ / "prompts" / "voz.md").read_text(encoding="utf-8")
    if (RAIZ / "prompts" / "voz.md").exists()
    else "",
    # token renovado automaticamente (sobrepõe o do .env)
    "ig_access_token": "",
    "ig_token_renovado_em": "",
}

FONTES_INICIAIS = [
    ("Steam: Counter-Strike 2", "steam", "730", "games"),
    ("Steam: EA SPORTS FC 26", "steam", "3405690", "games"),
    ("IGN Brasil", "rss", "https://br.ign.com/feed.xml", "games"),
    ("GameSpot News", "rss", "https://www.gamespot.com/feeds/game-news/", "games"),
    ("PC Gamer", "rss", "https://www.pcgamer.com/rss/", "games"),
    ("Eurogamer", "rss", "https://www.eurogamer.net/feed", "games"),
    ("dev.to", "rss", "https://dev.to/feed", "dev"),
    ("GitHub Blog", "rss", "https://github.blog/feed/", "dev"),
]


def obter(db: Session, chave: str) -> str:
    item = db.get(ConfigItem, chave)
    if item is not None:
        return item.valor
    return PADROES.get(chave, "")


def definir(db: Session, chave: str, valor: str) -> None:
    item = db.get(ConfigItem, chave)
    if item is None:
        db.add(ConfigItem(chave=chave, valor=valor))
    else:
        item.valor = valor
    db.commit()


def horarios(db: Session) -> list[tuple[int, int]]:
    saida = []
    for parte in obter(db, "horarios").split(","):
        parte = parte.strip()
        if not parte:
            continue
        h, _, m = parte.partition(":")
        h, m = int(h), int(m or 0)
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError(f"horário inválido: {parte}")
        saida.append((h, m))
    return sorted(set(saida)) or [(12, 0)]


def palavras_chave(db: Session) -> dict[str, float]:
    pesos: dict[str, float] = {}
    for linha in obter(db, "palavras_chave").splitlines():
        termo, _, peso = linha.rpartition(":")
        if not termo:
            termo, peso = peso, "1"
        try:
            pesos[termo.strip().lower()] = float(peso)
        except ValueError:
            continue
    return pesos


def ig_token(db: Session) -> str:
    return obter(db, "ig_access_token") or get_settings().ig_access_token


def semear(db: Session) -> None:
    """Cadastra as fontes iniciais na primeira execução."""
    if db.query(Fonte).count() == 0:
        for nome, tipo, alvo, nicho in FONTES_INICIAIS:
            db.add(Fonte(nome=nome, tipo=tipo, alvo=alvo, nicho=nicho))
        db.commit()
