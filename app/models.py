"""Tabelas. Datas são gravadas em UTC sem fuso (o painel converte para o fuso local)."""
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def agora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Status:
    GERANDO = "gerando"
    RASCUNHO = "rascunho"
    APROVADO = "aprovado"
    PUBLICANDO = "publicando"
    PUBLICADO = "publicado"
    ERRO = "erro"
    DESCARTADO = "descartado"

    TODOS = [GERANDO, RASCUNHO, APROVADO, PUBLICANDO, PUBLICADO, ERRO, DESCARTADO]


FORMATOS = ["carrossel", "imagem", "reels"]
NICHOS = ["dev", "games"]


class Fonte(Base):
    __tablename__ = "fontes"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(120))
    tipo: Mapped[str] = mapped_column(String(20))  # rss | steam
    alvo: Mapped[str] = mapped_column(String(500))  # URL do feed ou appid da Steam
    nicho: Mapped[str] = mapped_column(String(20), default="games")
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    ultimo_erro: Mapped[str | None] = mapped_column(Text, nullable=True)


class Item(Base):
    """Notícia coletada de uma fonte: vira pauta."""

    __tablename__ = "itens"
    id: Mapped[int] = mapped_column(primary_key=True)
    fonte_id: Mapped[int] = mapped_column(ForeignKey("fontes.id", ondelete="CASCADE"))
    titulo: Mapped[str] = mapped_column(String(500))
    link: Mapped[str] = mapped_column(String(1000))
    resumo: Mapped[str] = mapped_column(Text, default="")
    hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    publicado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    score: Mapped[float] = mapped_column(Float, default=0)
    usado: Mapped[bool] = mapped_column(Boolean, default=False)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=agora)

    fonte: Mapped[Fonte] = relationship()


class Ideia(Base):
    __tablename__ = "ideias"
    id: Mapped[int] = mapped_column(primary_key=True)
    texto: Mapped[str] = mapped_column(Text)
    nicho: Mapped[str] = mapped_column(String(20), default="dev")
    usada: Mapped[bool] = mapped_column(Boolean, default=False)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=agora)


class Post(Base):
    __tablename__ = "posts"
    id: Mapped[int] = mapped_column(primary_key=True)
    origem: Mapped[str] = mapped_column(String(20), default="manual")  # manual | item | ideia
    item_id: Mapped[int | None] = mapped_column(ForeignKey("itens.id", ondelete="SET NULL"), nullable=True)
    ideia_id: Mapped[int | None] = mapped_column(ForeignKey("ideias.id", ondelete="SET NULL"), nullable=True)
    nicho: Mapped[str] = mapped_column(String(20), default="dev")
    formato: Mapped[str] = mapped_column(String(20), default="carrossel")
    tema: Mapped[str] = mapped_column(Text, default="")
    titulo: Mapped[str] = mapped_column(String(300), default="")
    # [{"titulo": ..., "texto": ..., "codigo": ..., "linguagem": ...}]
    slides: Mapped[list] = mapped_column(JSON, default=list)
    legenda: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[list] = mapped_column(JSON, default=list)
    fonte_credito: Mapped[str] = mapped_column(String(500), default="")
    # [{"tipo": "imagem"|"video", "chave": "posts/1/slide-1.jpg", "url": "https://..."}]
    midias: Mapped[list] = mapped_column(JSON, default=list)
    fundo_imagem: Mapped[str | None] = mapped_column(String(500), nullable=True)
    fundo_video: Mapped[str | None] = mapped_column(String(500), nullable=True)
    musica: Mapped[str | None] = mapped_column(String(300), nullable=True)

    status: Mapped[str] = mapped_column(String(20), default=Status.GERANDO, index=True)
    agendado_para: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    publicado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ig_media_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    ig_permalink: Mapped[str | None] = mapped_column(String(500), nullable=True)
    erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    tentativas: Mapped[int] = mapped_column(Integer, default=0)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=agora)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=agora, onupdate=agora)

    item: Mapped[Item | None] = relationship()
    metricas: Mapped[list["Metrica"]] = relationship(
        back_populates="post", cascade="all, delete-orphan", order_by="Metrica.coletado_em"
    )

    @property
    def legenda_final(self) -> str:
        partes = [self.legenda.strip()]
        if self.fonte_credito:
            partes.append(f"Fonte: {self.fonte_credito}")
        if self.hashtags:
            partes.append(" ".join(self.hashtags))
        return "\n\n".join(p for p in partes if p)

    @property
    def ultima_metrica(self) -> "Metrica | None":
        return self.metricas[-1] if self.metricas else None


class Metrica(Base):
    __tablename__ = "metricas"
    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"), index=True)
    coletado_em: Mapped[datetime] = mapped_column(DateTime, default=agora)
    alcance: Mapped[int] = mapped_column(Integer, default=0)
    curtidas: Mapped[int] = mapped_column(Integer, default=0)
    comentarios: Mapped[int] = mapped_column(Integer, default=0)
    salvos: Mapped[int] = mapped_column(Integer, default=0)
    compartilhamentos: Mapped[int] = mapped_column(Integer, default=0)
    views: Mapped[int] = mapped_column(Integer, default=0)

    post: Mapped[Post] = relationship(back_populates="metricas")

    @property
    def engajamento(self) -> float:
        """Interações por pessoa alcançada (%)."""
        if not self.alcance:
            return 0.0
        total = self.curtidas + self.comentarios + self.salvos + self.compartilhamentos
        return round(100 * total / self.alcance, 2)


class ConfigItem(Base):
    __tablename__ = "config"
    chave: Mapped[str] = mapped_column(String(80), primary_key=True)
    valor: Mapped[str] = mapped_column(Text, default="")


class Evento(Base):
    """Histórico do que aconteceu com cada post (aparece no painel)."""

    __tablename__ = "eventos"
    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"), nullable=True, index=True)
    tipo: Mapped[str] = mapped_column(String(30))
    mensagem: Mapped[str] = mapped_column(Text, default="")
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=agora)
