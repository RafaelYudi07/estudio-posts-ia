import httpx
import pytest
import respx

from app.instagram import Instagram, InstagramErro

BASE = "https://graph.instagram.com/v23.0"


def ig():
    return Instagram("TOKEN", "999", cliente=httpx.Client(), espera_status=0, max_espera=5)


def test_simulacao_sem_token():
    cli = Instagram("", "")
    assert cli.simulado
    r = cli.publicar_carrossel(["https://x/1.jpg", "https://x/2.jpg"], "legenda")
    assert r.simulado and r.media_id.startswith("sim-")
    assert cli.limite_publicacao()["config"]["quota_total"] == 100


@respx.mock
def test_carrossel_real():
    criados = iter(["c1", "c2", "pai"])
    rota_media = respx.post(f"{BASE}/999/media").mock(side_effect=lambda req: httpx.Response(200, json={"id": next(criados)}))
    respx.get(url__regex=rf"{BASE}/(c1|c2|pai)(\?|$)").mock(return_value=httpx.Response(200, json={"status_code": "FINISHED"}))
    rota_pub = respx.post(f"{BASE}/999/media_publish").mock(return_value=httpx.Response(200, json={"id": "M1"}))
    respx.get(f"{BASE}/M1").mock(return_value=httpx.Response(200, json={"permalink": "https://instagram.com/p/abc"}))

    r = ig().publicar_carrossel(["https://cdn/1.jpg", "https://cdn/2.jpg"], "minha legenda")

    assert (r.media_id, r.permalink, r.simulado) == ("M1", "https://instagram.com/p/abc", False)
    corpos = [c.request.content.decode() for c in rota_media.calls]
    assert "is_carousel_item=true" in corpos[0]
    assert "media_type=CAROUSEL" in corpos[2] and "children=c1%2Cc2" in corpos[2]
    assert "creation_id=pai" in rota_pub.calls[0].request.content.decode()


@respx.mock
def test_reels_espera_processamento():
    respx.post(f"{BASE}/999/media").mock(return_value=httpx.Response(200, json={"id": "R"}))
    status = respx.get(f"{BASE}/R").mock(
        side_effect=[
            httpx.Response(200, json={"status_code": "IN_PROGRESS"}),
            httpx.Response(200, json={"status_code": "FINISHED"}),
        ]
    )
    respx.post(f"{BASE}/999/media_publish").mock(return_value=httpx.Response(200, json={"id": "M2"}))
    respx.get(f"{BASE}/M2").mock(return_value=httpx.Response(200, json={"permalink": "https://instagram.com/reel/x"}))
    r = ig().publicar_reels("https://cdn/v.mp4", "leg", "https://cdn/capa.jpg")
    assert r.media_id == "M2" and status.call_count == 2


@respx.mock
def test_erro_da_api_vira_excecao_legivel():
    respx.post(f"{BASE}/999/media").mock(
        return_value=httpx.Response(400, json={"error": {"message": "Invalid image URL", "code": 9004}})
    )
    with pytest.raises(InstagramErro, match="Invalid image URL"):
        ig().publicar_imagem("http://localhost/x.jpg", "leg")


@respx.mock
def test_container_com_erro():
    respx.post(f"{BASE}/999/media").mock(return_value=httpx.Response(200, json={"id": "E"}))
    respx.get(f"{BASE}/E").mock(return_value=httpx.Response(200, json={"status_code": "ERROR", "status": "formato inválido"}))
    with pytest.raises(InstagramErro, match="ERROR"):
        ig().publicar_reels("https://cdn/v.mp4", "leg")


@respx.mock
def test_metricas_com_fallback_por_metrica():
    def responder(req):
        metric = req.url.params["metric"]
        if "," in metric:
            return httpx.Response(400, json={"error": {"message": "views não suportada"}})
        if metric == "views":
            return httpx.Response(400, json={"error": {"message": "não"}})
        return httpx.Response(200, json={"data": [{"name": metric, "values": [{"value": 10}]}]})

    respx.get(f"{BASE}/M1/insights").mock(side_effect=responder)
    m = ig().metricas("M1")
    assert m == {"alcance": 10, "curtidas": 10, "comentarios": 10, "salvos": 10, "compartilhamentos": 10}


@respx.mock
def test_fluxo_facebook_usa_graph_facebook_e_nao_renova(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "ig_fluxo", "facebook")
    cli = Instagram("SUAT", "17841", cliente=httpx.Client(), espera_status=0)
    assert cli.base == "https://graph.facebook.com/v23.0"
    rota = respx.get("https://graph.facebook.com/v23.0/17841").mock(
        return_value=httpx.Response(200, json={"id": "17841", "username": "dev_yudi.gg"})
    )
    assert cli.perfil()["username"] == "dev_yudi.gg" and rota.called
    assert cli.renovar_token() == ("SUAT", 0)


def test_fluxo_instagram_continua_padrao():
    assert Instagram("T", "1").base == "https://graph.instagram.com/v23.0"
