from datetime import timedelta

import pytest

from app import fluxo, storage, whatsapp
from app.instagram import Instagram, InstagramErro
from app.models import Evento, Ideia, Post, Status, agora


def gerar_post(db, formato="carrossel", nicho="dev"):
    post = fluxo.criar_post(db, nicho, formato, "atalhos do vs code")
    fluxo.gerar(post.id, notificar=False)
    db.expire_all()
    return db.get(Post, post.id)


def test_ciclo_completo_carrossel(db, ia_falsa, render_falso):
    post = gerar_post(db)
    assert post.status == Status.RASCUNHO
    assert len(post.slides) == 4
    # 4 slides + CTA no fim
    assert len(post.midias) == 5 and all(m["url"].startswith("http://localhost:8090/media/posts/") for m in post.midias)
    assert storage.caminho_local(post.midias[0]["chave"]).read_bytes()[:2] == b"\xff\xd8"  # JPEG
    assert "#vscode" in post.legenda_final

    fluxo.aprovar(db, post, agora() - timedelta(minutes=1))
    resumo = fluxo.publicar_pendentes(db, Instagram("", ""))
    db.refresh(post)
    assert resumo["publicados"] == [post.id] and resumo["simulacao"]
    assert post.status == Status.PUBLICADO and post.ig_media_id.startswith("sim-")
    tipos = [e.tipo for e in db.query(Evento).filter_by(post_id=post.id)]
    assert tipos[:3] == ["criado", "rascunho", "render"] and "publicado" in tipos


def test_reels_gera_video_e_capa(db, ia_falsa, render_falso):
    post = gerar_post(db, "reels", "games")
    assert [m["tipo"] for m in post.midias] == ["video", "capa"]


def test_imagem_unica(db, ia_falsa, render_falso):
    post = gerar_post(db, "imagem")
    assert len(post.midias) == 1


def test_erro_na_ia_marca_post(db, monkeypatch, render_falso):
    from app import ia

    def quebra(*a, **k):
        raise ia.IAErro("Ollama fora")

    monkeypatch.setattr(ia, "gerar_rascunho", quebra)
    post = gerar_post(db)
    assert post.status == Status.ERRO and "Ollama fora" in post.erro


def test_erro_no_render_marca_post(db, ia_falsa, monkeypatch):
    from app.render import imagens

    def quebra(htmls):
        raise RuntimeError("chromium morreu")

    monkeypatch.setattr(imagens, "renderizar", quebra)
    post = gerar_post(db)
    assert post.status == Status.ERRO and "chromium" in post.erro


def test_nao_publica_antes_da_hora(db, ia_falsa, render_falso):
    post = gerar_post(db)
    fluxo.aprovar(db, post, agora() + timedelta(hours=2))
    assert fluxo.publicar_pendentes(db, Instagram("", ""))["publicados"] == []


def test_aprovar_sem_midia_falha(db):
    post = Post(status=Status.RASCUNHO, slides=[{"titulo": "x"}], midias=[])
    db.add(post)
    db.commit()
    with pytest.raises(fluxo.FluxoErro):
        fluxo.aprovar(db, post)


class IGQuebrado(Instagram):
    def __init__(self):
        super().__init__("", "")

    def publicar_carrossel(self, urls, legenda):
        raise InstagramErro("API fora")


def test_falha_na_publicacao_reagenda_e_depois_desiste(db, ia_falsa, render_falso):
    post = gerar_post(db)
    for tentativa in range(1, 4):
        post.status = Status.APROVADO
        post.agendado_para = agora() - timedelta(minutes=1)
        db.commit()
        fluxo.publicar_pendentes(db, IGQuebrado())
        db.refresh(post)
        assert post.tentativas == tentativa
    assert post.status == Status.ERRO and "API fora" in post.erro


def test_real_exige_midia_publica(db, ia_falsa, render_falso):
    post = gerar_post(db)
    fluxo.aprovar(db, post, agora() - timedelta(minutes=1))
    real = Instagram("TOKEN", "999")
    real.limite_publicacao = lambda: {"quota_usage": 0, "config": {"quota_total": 100}}
    fluxo.publicar_pendentes(db, real)
    db.refresh(post)
    assert "R2" in post.erro and post.status == Status.APROVADO


def test_reserva_e_atomica(db, ia_falsa, render_falso):
    post = gerar_post(db)
    fluxo.aprovar(db, post)
    assert fluxo._reservar(db, post.id) is True
    assert fluxo._reservar(db, post.id) is False


def test_comandos_do_whatsapp(db, ia_falsa, render_falso):
    post = gerar_post(db)
    resp, _ = fluxo.processar_comando(db, whatsapp.interpretar(f"legenda {post.id}: Nova legenda manual"))
    assert "trocada" in resp and db.get(Post, post.id).legenda == "Nova legenda manual"

    resp, _ = fluxo.processar_comando(db, whatsapp.interpretar(f"2 {post.id}"))
    assert "Legenda nova gerada" in resp

    resp, _ = fluxo.processar_comando(db, whatsapp.interpretar("ok"))  # sem número = último rascunho
    assert f"#{post.id} agendado" in resp and db.get(Post, post.id).status == Status.APROVADO

    resp, _ = fluxo.processar_comando(db, whatsapp.interpretar("/ideia games mapas de CS2"))
    assert db.query(Ideia).one().nicho == "games"

    resp, gerar_id = fluxo.processar_comando(db, whatsapp.interpretar("/post dev reels dicas de git"))
    assert gerar_id and db.get(Post, gerar_id).formato == "reels"

    resp, _ = fluxo.processar_comando(db, whatsapp.interpretar("3 999"))
    assert "Não achei" in resp

    resp, _ = fluxo.processar_comando(db, whatsapp.interpretar("status"))
    assert "aprovado: 1" in resp


def test_metricas_gravadas(db, ia_falsa, render_falso):
    post = gerar_post(db)
    post.status = Status.PUBLICADO
    post.publicado_em = agora()
    post.ig_media_id = "M1"
    db.commit()

    class IGMetricas(Instagram):
        def __init__(self):
            super().__init__("T", "1")

        def metricas(self, media_id):
            return {"alcance": 200, "curtidas": 20, "salvos": 10, "comentarios": 5, "compartilhamentos": 5}

    r = fluxo.coletar_metricas(db, IGMetricas())
    db.refresh(post)
    assert r["atualizados"] == 1 and post.ultima_metrica.engajamento == 20.0


def test_url_publica_usa_base_url_atual(monkeypatch):
    from app.config import get_settings

    m = {"tipo": "imagem", "chave": "posts/1/a.jpg", "url": "http://localhost:8090/media/posts/1/a.jpg"}
    monkeypatch.setattr(get_settings(), "base_url", "https://novo.trycloudflare.com/")
    assert storage.url_publica(m) == "https://novo.trycloudflare.com/media/posts/1/a.jpg"
