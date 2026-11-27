import pytest
from fastapi.testclient import TestClient

from app import fluxo
from app.main import app
from app.models import Fonte, Ideia, Item, Metrica, Post, Status, agora


@pytest.fixture
def cliente(monkeypatch):
    # a página inicial consulta o Ollama; nos testes ele não existe
    monkeypatch.setattr("app.main.estado_integracoes", lambda db: {
        "ia": (True, "teste"), "instagram": (None, "simulação"), "whatsapp": (None, "desligado"), "storage": (None, "local"),
    })
    with TestClient(app) as c:
        yield c


def test_paginas_abrem_vazias(cliente):
    for url in ["/", "/posts", "/posts/novo", "/pauta", "/ideias", "/fontes", "/metricas", "/ajustes"]:
        r = cliente.get(url)
        assert r.status_code == 200, url


def test_fontes_iniciais_semeadas(cliente, db):
    nomes = [f.nome for f in db.query(Fonte)]
    assert "Steam: Counter-Strike 2" in nomes and "IGN Brasil" in nomes


def test_criar_post_pelo_painel_e_aprovar(cliente, db, ia_falsa, render_falso):
    r = cliente.post("/posts/novo", data={"tema": "atalhos", "nicho": "dev", "formato": "carrossel"}, follow_redirects=False)
    assert r.status_code == 303
    post_id = int(r.headers["location"].split("/")[2].split("?")[0])
    # o TestClient roda as BackgroundTasks antes de devolver
    db.expire_all()
    post = db.get(Post, post_id)
    assert post.status == Status.RASCUNHO

    pagina = cliente.get(f"/posts/{post_id}")
    assert pagina.status_code == 200 and "Aprovar e agendar" in pagina.text

    r = cliente.post(f"/posts/{post_id}/texto", data={"legenda": "Legenda editada", "hashtags": "dev, #python"})
    db.expire_all()
    assert db.get(Post, post_id).hashtags == ["#dev", "#python"]

    r = cliente.post(f"/posts/{post_id}/slides", data={
        "titulo_0": "Capa nova", "texto_0": "t", "codigo_0": "", "linguagem_0": "",
        "titulo_1": "Some", "texto_1": "", "codigo_1": "", "linguagem_1": "", "remover_1": "on",
        "novo_titulo": "Extra", "novo_texto": "mais",
    })
    db.expire_all()
    post = db.get(Post, post_id)
    assert [s["titulo"] for s in post.slides] == ["Capa nova", "Extra"] and post.titulo == "Capa nova"

    r = cliente.post(f"/posts/{post_id}/aprovar", data={"quando": "2030-01-10T19:00"}, follow_redirects=False)
    assert "Aprovado" in r.headers["location"] or "Aprovado" in cliente.get(r.headers["location"]).text
    db.expire_all()
    post = db.get(Post, post_id)
    assert post.status == Status.APROVADO and post.agendado_para.hour == 22  # 19h em SP = 22h UTC

    r = cliente.post(f"/posts/{post_id}/publicar-agora")
    db.expire_all()
    assert db.get(Post, post_id).status == Status.PUBLICADO


def test_paginas_com_dados(cliente, db, ia_falsa, render_falso):
    fonte = db.query(Fonte).first()
    db.add(Item(fonte_id=fonte.id, titulo="GTA VI trailer", link="https://x", hash="h1", score=9))
    db.add(Ideia(texto="ideia boa", nicho="games"))
    db.commit()
    post = fluxo.criar_post(db, "dev", "carrossel", "x")
    fluxo.gerar(post.id, notificar=False)
    db.expire_all()
    post = db.get(Post, post.id)
    post.status, post.publicado_em, post.ig_media_id = Status.PUBLICADO, agora(), "M"
    db.add(Metrica(post_id=post.id, alcance=100, curtidas=10))
    db.commit()
    for url in ["/", "/posts", "/posts?status=publicado", f"/posts/{post.id}", "/pauta", "/ideias", "/metricas"]:
        r = cliente.get(url)
        assert r.status_code == 200, url
    assert "GTA VI trailer" in cliente.get("/pauta").text
    assert "100" in cliente.get("/metricas").text


def test_pauta_vira_post(cliente, db, ia_falsa, render_falso):
    fonte = db.query(Fonte).filter_by(tipo="steam").first()
    db.add(Item(fonte_id=fonte.id, titulo="CS2 patch", link="https://y", hash="h2", score=5, resumo="mudanças"))
    db.commit()
    item = db.query(Item).one()
    cliente.post(f"/pauta/{item.id}/post", data={"formato": "carrossel"})
    db.expire_all()
    post = db.query(Post).one()
    assert post.item_id == item.id and post.fonte_credito == fonte.nome and db.get(Item, item.id).usado


def test_jobs_exigem_token(cliente):
    assert cliente.post("/jobs/publicar").status_code == 401
    r = cliente.post("/jobs/publicar", headers={"X-Token": "token-teste"})
    assert r.status_code == 200 and r.json()["simulacao"] is True


def test_webhook_whatsapp(cliente, db, ia_falsa, render_falso):
    evento = {
        "event": "messages.upsert",
        "data": {"key": {"remoteJid": "5511988887777@s.whatsapp.net", "fromMe": False}, "message": {"conversation": "/ideia dev testes com pytest"}},
    }
    assert cliente.post("/webhook/whatsapp", json=evento).status_code == 401
    r = cliente.post("/webhook/whatsapp?token=token-teste", json=evento)
    assert r.json()["acao"] == "ideia" and db.query(Ideia).count() == 1

    estranho = dict(evento, data={**evento["data"], "key": {"remoteJid": "5599999999999@s.whatsapp.net"}})
    assert cliente.post("/webhook/whatsapp?token=token-teste", json=estranho).json() == {"ignorado": True}


def test_ajustes_validam(cliente, db):
    r = cliente.post("/ajustes", data={"horarios": "9:00, 21:30"}, follow_redirects=False)
    assert "msg=" in r.headers["location"]
    r = cliente.post("/ajustes", data={"horarios": "99:00"}, follow_redirects=False)
    assert "erro=" in r.headers["location"]


def test_senha_do_painel(cliente, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "painel_senha", "segredo")
    assert cliente.get("/").status_code == 401
    assert cliente.get("/", auth=("admin", "segredo")).status_code == 200
    assert cliente.get("/saude").status_code == 200
