import io
import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="insta-testes-"))
os.environ.update(
    {
        "DATABASE_URL": f"sqlite:///{_TMP / 'teste.db'}",
        "MEDIA_DIR": str(_TMP / "media"),
        "MUSICA_DIR": str(_TMP / "musica"),
        "API_TOKEN": "token-teste",
        "BASE_URL": "http://localhost:8090",
        "IG_ACCESS_TOKEN": "",
        "IG_USER_ID": "",
        "IG_FLUXO": "instagram",
        "FUSO": "America/Sao_Paulo",
        "IG_BASE_URL": "",
        "EVOLUTION_URL": "",
        "EVOLUTION_API_KEY": "",
        "EVOLUTION_INSTANCE": "",
        "WHATSAPP_ADMIN": "5511988887777",
        "OLLAMA_URL": "http://ollama.teste:11434",
        "STORAGE": "local",
        "PAINEL_SENHA": "",
        "HANDLE": "@teste",
    }
)

import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from app import db as db_mod  # noqa: E402
from app.config import get_settings  # noqa: E402


@pytest.fixture(autouse=True)
def banco_limpo():
    get_settings.cache_clear()
    db_mod.configurar(os.environ["DATABASE_URL"])
    from app import models  # noqa: F401

    db_mod.Base.metadata.drop_all(db_mod.engine())
    db_mod.Base.metadata.create_all(db_mod.engine())
    get_settings().media_dir.mkdir(parents=True, exist_ok=True)
    yield


@pytest.fixture
def db():
    sessao = db_mod.nova_sessao()
    yield sessao
    sessao.close()


def png_falso(largura=108, altura=135, cor=(120, 60, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (largura, altura), cor).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def render_falso(monkeypatch):
    """Troca Chromium e FFmpeg por arquivos falsos, para testar o fluxo sem dependências pesadas."""
    from app.render import imagens, video

    monkeypatch.setattr(imagens, "renderizar", lambda htmls: [png_falso() for _ in htmls])
    monkeypatch.setattr(video, "montar_reels", lambda pngs, duracoes, fundo=None, musica=None: b"MP4FALSO")


RASCUNHO_OK = {
    "titulo": "3 atalhos do *VS Code*",
    "slides": [
        {"titulo": "3 atalhos do *VS Code*", "texto": "que você vai usar todo dia", "codigo": "", "linguagem": ""},
        {"titulo": "Multi-cursor", "texto": "Alt+Clique", "codigo": "", "linguagem": ""},
        {"titulo": "Ir para arquivo", "texto": "Ctrl+P", "codigo": "", "linguagem": ""},
        {"titulo": "Paleta", "texto": "Ctrl+Shift+P", "codigo": "print('oi')", "linguagem": "python"},
    ],
    "legenda": "Esses atalhos economizam horas por semana. Qual você mais usa?",
    "hashtags": ["programacao", "#vscode", "dev", "#VSCode"],
}


@pytest.fixture
def ia_falsa(monkeypatch):
    from app import ia

    def falso(voz, formato, nicho, tema, material="", cliente=None):
        dados = dict(RASCUNHO_OK)
        if formato == "imagem":
            dados["slides"] = dados["slides"][:1]
        return ia.Rascunho.model_validate(dados)

    monkeypatch.setattr(ia, "gerar_rascunho", falso)
    monkeypatch.setattr(ia, "nova_legenda", lambda voz, titulo, slides, cliente=None: "Legenda nova gerada. E aí?")
