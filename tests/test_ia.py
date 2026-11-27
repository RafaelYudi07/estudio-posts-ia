import json

import httpx
import pytest
import respx

from app import ia
from tests.conftest import RASCUNHO_OK

URL = "http://ollama.teste:11434/api/chat"


def resposta(conteudo):
    return httpx.Response(200, json={"message": {"role": "assistant", "content": conteudo}})


@respx.mock
def test_rascunho_valido_e_hashtags_normalizadas():
    rota = respx.post(URL).mock(return_value=resposta(json.dumps(RASCUNHO_OK)))
    r = ia.gerar_rascunho("voz", "carrossel", "dev", "atalhos", cliente=httpx.Client())
    assert r.hashtags == ["#programacao", "#vscode", "#dev"]
    corpo = json.loads(rota.calls[0].request.content)
    assert corpo["format"]["type"] == "object"  # saída estruturada
    assert corpo["messages"][0]["content"] == "voz"


@respx.mock
def test_tenta_de_novo_quando_json_invalido():
    rota = respx.post(URL).mock(side_effect=[resposta("isso não é json"), resposta(json.dumps(RASCUNHO_OK))])
    r = ia.gerar_rascunho("voz", "carrossel", "dev", "x", cliente=httpx.Client())
    assert r.titulo
    assert rota.call_count == 2
    segunda = json.loads(rota.calls[1].request.content)
    assert "inválido" in segunda["messages"][-1]["content"]


@respx.mock
def test_desiste_depois_de_duas_tentativas():
    respx.post(URL).mock(return_value=resposta("{}"))
    with pytest.raises(ia.IAErro):
        ia.gerar_rascunho("voz", "carrossel", "dev", "x", cliente=httpx.Client())


@respx.mock
def test_ollama_fora_do_ar():
    respx.post(URL).mock(side_effect=httpx.ConnectError("recusado"))
    with pytest.raises(ia.IAErro, match="indisponível"):
        ia.gerar_rascunho("voz", "carrossel", "dev", "x", cliente=httpx.Client())


@respx.mock
def test_imagem_corta_para_um_slide():
    respx.post(URL).mock(return_value=resposta(json.dumps(RASCUNHO_OK)))
    r = ia.gerar_rascunho("voz", "imagem", "dev", "x", cliente=httpx.Client())
    assert len(r.slides) == 1


def test_prompt_inclui_material_e_regras_do_formato():
    msgs = ia.montar_prompt("voz", "reels", "games", "patch", material="Valve lançou o patch")
    texto = msgs[1]["content"]
    assert "REELS" in texto and "Valve lançou o patch" in texto and "`codigo` e `linguagem` vazios" in texto


def test_legenda_so_com_hashtags_e_invalida():
    dados = dict(RASCUNHO_OK, legenda="#python #dev #programacao #codigo #vscode #dicas")
    with pytest.raises(Exception):
        ia.Rascunho.model_validate(dados)


def test_legenda_perde_hashtags_soltas():
    dados = dict(RASCUNHO_OK, legenda="Texto bom com várias palavras de verdade aqui dentro. #python #dev")
    assert "#" not in ia.Rascunho.model_validate(dados).legenda


def test_codigo_escrito_no_texto_vai_para_o_campo_certo():
    slide = {"titulo": "List comprehension", "texto": "Um jeito conciso.\ncodigo: [x**2 for x in range(5)]\nlinguagem: python\nEvite loops!"}
    r = ia.Rascunho.model_validate(dict(RASCUNHO_OK, slides=[slide]))
    s = r.slides[0]
    assert s.codigo == "[x**2 for x in range(5)]" and s.linguagem == "python"
    assert s.texto == "Um jeito conciso.\nEvite loops!"


def test_numero_pedido_e_ajuste():
    assert ia.numero_pedido("3 truques de Python") == 3
    assert ia.numero_pedido("Truques de Python") is None
    assert ia.numero_pedido("2026 é o ano do GTA") is None
    slides = [ia.Slide(titulo=f"s{i}") for i in range(7)]  # capa + 5 itens + resumo
    assert [s.titulo for s in ia.ajustar_quantidade(slides, 3)] == ["s0", "s1", "s2", "s3", "s6"]
    assert len(ia.ajustar_quantidade(slides, None)) == 7


def test_prompt_pede_numero_exato():
    texto = ia.montar_prompt("voz", "carrossel", "dev", "3 truques de Python")[1]["content"]
    assert "EXATAMENTE 3" in texto and "Exemplo do formato" in texto


def test_garante_capa_quando_comeca_no_item_1():
    slides = [ia.Slide(titulo="1. Mira"), ia.Slide(titulo="2. Sensibilidade")]
    saida = ia.garantir_capa("3 dicas de mira", slides, "reels")
    assert [s.titulo for s in saida] == ["3 dicas de mira", "1. Mira", "2. Sensibilidade"]
    assert ia.garantir_capa("x", slides, "imagem") == slides
    capa_ok = [ia.Slide(titulo="3 dicas de mira"), ia.Slide(titulo="1. Mira")]
    assert ia.garantir_capa("x", capa_ok, "carrossel") == capa_ok
