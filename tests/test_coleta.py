import time
from datetime import timedelta

import httpx
import respx

from app import ajustes, coleta
from app.models import Fonte, Item, agora

RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>GTA VI ganha novo trailer</title><link>https://site.com/gta?utm=1</link>
<description>&lt;p&gt;A Rockstar mostrou o trailer&lt;/p&gt;</description><pubDate>{agora}</pubDate></item>
<item><title>Receita de bolo</title><link>https://site.com/bolo</link><description>nada a ver</description><pubDate>{agora}</pubDate></item>
<item><title>Notícia velha de CS2</title><link>https://site.com/velha</link><description>x</description><pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate></item>
</channel></rss>"""


def rss():
    return RSS.format(agora=time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime()))


def test_hash_ignora_querystring_e_barra():
    assert coleta.hash_item("https://a.com/x/?utm=1", "t") == coleta.hash_item("https://a.com/x", "outro")


def test_pontuar_titulo_vale_mais_que_resumo():
    pesos = {"gta vi": 5, "cs2": 4}
    no_titulo = coleta.pontuar("GTA VI chegou", "", None, pesos)
    no_resumo = coleta.pontuar("Novidade", "fala de GTA VI", None, pesos)
    assert no_titulo == 5 and no_resumo == 2.5


def test_pontuar_nao_casa_pedaco_de_palavra():
    assert coleta.pontuar("Iahoo", "", None, {"ia": 2}) == 0


def test_pontuar_bonus_recencia():
    assert coleta.pontuar("x", "", agora() - timedelta(hours=2), {}) == 2


def test_limpar_remove_html_e_bbcode():
    assert coleta.limpar("<b>Oi</b> [url=x]link[/url] &amp; tchau") == "Oi link & tchau"


@respx.mock
def test_coletar_grava_deduplica_e_isola_erro(db):
    db.add_all(
        [
            Fonte(nome="Site", tipo="rss", alvo="https://site.com/feed", nicho="games"),
            Fonte(nome="Steam CS2", tipo="steam", alvo="730", nicho="games"),
            Fonte(nome="Quebrada", tipo="rss", alvo="https://quebrada.com/feed", nicho="games"),
        ]
    )
    db.commit()
    respx.get("https://site.com/feed").mock(return_value=httpx.Response(200, text=rss()))
    respx.get(coleta.STEAM_URL).mock(
        return_value=httpx.Response(
            200,
            json={"appnews": {"newsitems": [
                {"title": "Counter-Strike 2 Update", "url": "https://steam/1", "contents": "[list]patch cs2[/list]", "date": int(time.time())}
            ]}},
        )
    )
    respx.get("https://quebrada.com/feed").mock(return_value=httpx.Response(500))

    resumo = coleta.coletar(db, httpx.Client())
    assert resumo["novos"] == 3  # 2 do RSS (a velha fica de fora) + 1 da Steam
    assert len(resumo["erros"]) == 1
    assert db.query(Fonte).filter_by(nome="Quebrada").one().ultimo_erro

    de_novo = coleta.coletar(db, httpx.Client())
    assert de_novo["novos"] == 0
    assert db.query(Item).count() == 3

    melhores = coleta.melhores_itens(db, 5, float(ajustes.obter(db, "score_minimo")))
    titulos = [i.titulo for i in melhores]
    assert "GTA VI ganha novo trailer" in titulos and "Counter-Strike 2 Update" in titulos
    assert "Receita de bolo" not in titulos
