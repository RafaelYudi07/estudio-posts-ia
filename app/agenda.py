"""Cálculo de horários: próximo horário livre, conversão UTC <-> fuso local."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app import ajustes
from app.config import get_settings
from app.models import Post, Status, agora


def fuso() -> ZoneInfo:
    return ZoneInfo(get_settings().fuso)


def para_local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(fuso())


def de_local(dt: datetime) -> datetime:
    """Recebe data/hora local (sem fuso, como vem de um <input type=datetime-local>) e devolve UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=fuso())
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def proximo_horario_livre(db: Session, depois_de: datetime | None = None, ignorar_post: int | None = None) -> datetime:
    """Primeiro horário configurado (ex.: 12:00 e 19:00) ainda sem post agendado. Devolve UTC."""
    inicio = depois_de or agora()
    ocupados = {
        p.agendado_para.replace(second=0, microsecond=0)
        for p in db.query(Post).filter(
            Post.status.in_([Status.APROVADO, Status.PUBLICANDO]), Post.agendado_para.isnot(None)
        )
        if p.id != ignorar_post
    }
    horarios = ajustes.horarios(db)
    dia = para_local(inicio).date()
    for _ in range(366):
        for h, m in horarios:
            candidato = de_local(datetime(dia.year, dia.month, dia.day, h, m))
            if candidato > inicio + timedelta(minutes=5) and candidato not in ocupados:
                return candidato
        dia += timedelta(days=1)
    raise RuntimeError("não há horário livre no próximo ano")


def formatar(dt: datetime | None) -> str:
    local = para_local(dt)
    return local.strftime("%d/%m %H:%M") if local else "—"
