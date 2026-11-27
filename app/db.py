from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal: sessionmaker | None = None


def configurar(url: str | None = None) -> None:
    """Cria engine e sessão. Os testes chamam com uma URL SQLite."""
    global _engine, _SessionLocal
    url = url or get_settings().database_url
    kwargs = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {"pool_pre_ping": True}
    _engine = create_engine(url, **kwargs)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)


def engine():
    if _engine is None:
        configurar()
    return _engine


def nova_sessao() -> Session:
    if _SessionLocal is None:
        configurar()
    return _SessionLocal()


def get_db() -> Iterator[Session]:
    db = nova_sessao()
    try:
        yield db
    finally:
        db.close()


def criar_tabelas() -> None:
    from app import models  # noqa: F401  (registra os modelos)

    Base.metadata.create_all(engine())
