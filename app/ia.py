"""Rascunho de post com o Ollama, usando saída estruturada (JSON schema)."""
import json
import logging
import re

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.config import get_settings

log = logging.getLogger(__name__)


def normalizar_hashtags(v: list[str]) -> list[str]:
    saida: list[str] = []
    for h in v:
        h = "#" + h.strip().lstrip("#").replace(" ", "")
        if len(h) > 1 and h.lower() not in {x.lower() for x in saida}:
            saida.append(h)
    return saida[:10]


HASHTAG_RE = re.compile(r"(?<!\w)#\w+")
CODIGO_NO_TEXTO_RE = re.compile(r"\n?\s*c[oó]digo\s*:\s*(?P<codigo>.+?)(?:\n\s*linguagem\s*:\s*(?P<ling>[\w+#.-]+))?\s*(?=\n|$)", re.I | re.S)


class Slide(BaseModel):
    titulo: str = Field(max_length=120, description="Título curto do slide (até 8 palavras)")
    texto: str = Field(default="", max_length=400, description="Texto do slide em frases curtas. Sem código aqui.")
    codigo: str = Field(default="", description="Trecho de código do exemplo, se houver; senão vazio")
    linguagem: str = Field(default="", description="Linguagem do código (python, javascript…) ou vazio")


class Rascunho(BaseModel):
    titulo: str = Field(max_length=120, description="Título do post, igual ao da capa")
    slides: list[Slide] = Field(min_length=1, max_length=8)
    legenda: str = Field(
        min_length=20, max_length=2000,
        description="Texto corrido da legenda, de 2 a 5 parágrafos, terminando com uma pergunta. SEM hashtags.",
    )
    hashtags: list[str] = Field(min_length=3, max_length=15, description="De 5 a 10 hashtags ligadas ao tema")

    @field_validator("hashtags")
    @classmethod
    def _hashtags(cls, v: list[str]) -> list[str]:
        return normalizar_hashtags(v)

    @field_validator("legenda")
    @classmethod
    def _legenda(cls, v: str) -> str:
        """Modelos pequenos às vezes devolvem só hashtags na legenda: isso conta como inválido."""
        sem_tags = HASHTAG_RE.sub("", v).strip()
        if len(sem_tags.split()) < 8:
            raise ValueError("a legenda precisa ser um texto de verdade, não só hashtags")
        return re.sub(r"[ \t]+\n", "\n", sem_tags)

    @field_validator("slides")
    @classmethod
    def _codigo_no_lugar_certo(cls, slides: list[Slide]) -> list[Slide]:
        """Se o modelo escreveu 'codigo: ...' dentro do texto, move para o campo certo."""
        for sl in slides:
            if sl.codigo:
                continue
            m = CODIGO_NO_TEXTO_RE.search(sl.texto)
            if m:
                sl.codigo = m.group("codigo").strip()
                sl.linguagem = sl.linguagem or (m.group("ling") or "").strip().lower()
                sl.texto = (sl.texto[: m.start()] + sl.texto[m.end():]).strip()
        return slides


EXEMPLO = {
    "titulo": "2 jeitos de trocar valores em *Python*",
    "slides": [
        {"titulo": "2 jeitos de trocar valores em *Python*", "texto": "O segundo é o que todo mundo deveria usar.", "codigo": "", "linguagem": ""},
        {"titulo": "1. Com variável auxiliar", "texto": "Funciona, mas ocupa 3 linhas.", "codigo": "tmp = a\na = b\nb = tmp", "linguagem": "python"},
        {"titulo": "2. Desempacotando", "texto": "Uma linha só, e fica claro.", "codigo": "a, b = b, a", "linguagem": "python"},
        {"titulo": "Resumo", "texto": "Prefira o desempacotamento: menos código, menos bug.", "codigo": "", "linguagem": ""},
    ],
    "legenda": "Trocar o valor de duas variáveis é coisa que todo mundo faz.\n\nEm Python dá para fazer em uma linha só, sem variável auxiliar.\n\nVocê já usava esse truque?",
    "hashtags": ["#python", "#programacao", "#dicasdeprogramacao", "#dev", "#codigolimpo"],
}


def numero_pedido(tema: str) -> int | None:
    """'3 truques de Python' -> 3 (o post deve ter exatamente esse número de itens)."""
    m = re.match(r"^\s*(\d{1,2})\s+\w", tema)
    if m and 1 <= int(m.group(1)) <= 8:
        return int(m.group(1))
    return None


ITEM_NUMERADO_RE = re.compile(r"^\s*1\s*[.)\-:]")


def garantir_capa(titulo: str, slides: list[Slide], formato: str) -> list[Slide]:
    """Se o modelo começou direto no item '1.', cria a capa com o título do post."""
    if formato != "imagem" and slides and ITEM_NUMERADO_RE.match(slides[0].titulo):
        return [Slide(titulo=titulo), *slides]
    return slides


def ajustar_quantidade(slides: list[Slide], n: int | None) -> list[Slide]:
    """Mantém capa + n itens + resumo quando o modelo gera itens a mais."""
    if not n or len(slides) <= n + 2:
        return slides
    return [slides[0], *slides[1 : 1 + n], slides[-1]]


SLIDES_POR_FORMATO = {"imagem": (1, 1), "carrossel": (4, 7), "reels": (3, 5)}


class IAErro(RuntimeError):
    pass


def montar_prompt(voz: str, formato: str, nicho: str, tema: str, material: str = "") -> list[dict]:
    minimo, maximo = SLIDES_POR_FORMATO.get(formato, (4, 7))
    if formato == "reels":
        estrutura = (
            f"Formato: REELS curto. Gere de {minimo} a {maximo} cenas em `slides`; cada cena aparece "
            "uns 3 segundos na tela, então o `texto` de cada uma tem no máximo 15 palavras. "
            "A primeira cena é o gancho que segura quem está rolando o feed."
        )
    elif formato == "imagem":
        estrutura = (
            "Formato: IMAGEM única. Gere exatamente 1 item em `slides`, com título forte e "
            "`texto` de no máximo 30 palavras."
        )
    else:
        estrutura = (
            f"Formato: CARROSSEL. Gere de {minimo} a {maximo} slides. O primeiro é a capa (título "
            "que gera curiosidade, `texto` curto); os do meio entregam o conteúdo; o último fecha "
            "com um resumo. Cada `texto` tem no máximo 40 palavras."
        )
    if nicho == "dev":
        estrutura += (
            " Quando ajudar, coloque um exemplo em `codigo` (no máximo 12 linhas) e a linguagem em "
            "`linguagem` (python, javascript, bash…). Nos outros slides deixe `codigo` vazio."
        )
    else:
        estrutura += " Deixe `codigo` e `linguagem` vazios."

    n = numero_pedido(tema)
    if n and formato != "imagem":
        estrutura += (
            f" O tema pede {n} itens: o primeiro slide é a CAPA (título do post, sem número), depois "
            f"EXATAMENTE {n} slides de conteúdo (um por item, numerados) e por último o resumo."
        )
    estrutura += (
        " A `legenda` é texto corrido, sem hashtags; as hashtags vão só no campo `hashtags` "
        "e precisam ter relação direta com o tema."
    )
    usuario = f"Nicho: {nicho}.\nTema do post: {tema}\n\n{estrutura}"
    if material:
        usuario += (
            "\n\nMaterial de referência (use só o que estiver aqui, não invente nada além):\n"
            f"\"\"\"\n{material[:3000]}\n\"\"\""
        )
    usuario += (
        "\n\nExemplo do formato esperado (outro tema, só para mostrar a estrutura):\n"
        + json.dumps(EXEMPLO, ensure_ascii=False)
        + "\n\nResponda apenas com o JSON."
    )
    return [{"role": "system", "content": voz}, {"role": "user", "content": usuario}]


def _chamar(mensagens: list[dict], cliente: httpx.Client) -> str:
    s = get_settings()
    resp = cliente.post(
        f"{s.ollama_url.rstrip('/')}/api/chat",
        json={
            "model": s.ollama_modelo,
            "messages": mensagens,
            "stream": False,
            "format": Rascunho.model_json_schema(),
            "options": {"temperature": 0.7, "num_ctx": 8192},
        },
        timeout=s.ia_timeout,
    )
    resp.raise_for_status()
    return resp.json()["message"]["content"]


def gerar_rascunho(
    voz: str, formato: str, nicho: str, tema: str, material: str = "", cliente: httpx.Client | None = None
) -> Rascunho:
    """Gera e valida o rascunho. Tenta de novo uma vez se o JSON vier inválido."""
    mensagens = montar_prompt(voz, formato, nicho, tema, material)
    proprio = cliente is None
    cliente = cliente or httpx.Client()
    ultimo_erro: Exception | None = None
    try:
        for tentativa in range(2):
            try:
                bruto = _chamar(mensagens, cliente)
            except httpx.HTTPError as exc:
                raise IAErro(f"Ollama indisponível em {get_settings().ollama_url}: {exc}") from exc
            try:
                rascunho = Rascunho.model_validate(json.loads(bruto))
            except (json.JSONDecodeError, ValidationError) as exc:
                log.warning("rascunho inválido (tentativa %s): %s", tentativa + 1, exc)
                ultimo_erro = exc
                mensagens = mensagens + [
                    {"role": "assistant", "content": bruto},
                    {"role": "user", "content": f"O JSON veio inválido ({exc}). Corrija e responda só o JSON."},
                ]
                continue
            minimo, maximo = SLIDES_POR_FORMATO.get(formato, (1, 8))
            limite = 1 if formato == "imagem" else 8
            slides = garantir_capa(rascunho.titulo, rascunho.slides, formato)
            rascunho.slides = ajustar_quantidade(slides, numero_pedido(tema))[:limite]
            return rascunho
    finally:
        if proprio:
            cliente.close()
    raise IAErro(f"A IA não devolveu um rascunho válido: {ultimo_erro}")


def nova_legenda(voz: str, post_titulo: str, slides: list[dict], cliente: httpx.Client | None = None) -> str:
    """Reescreve só a legenda, mantendo os slides."""
    s = get_settings()
    conteudo = "\n".join(f"- {sl.get('titulo', '')}: {sl.get('texto', '')}" for sl in slides)
    mensagens = [
        {"role": "system", "content": voz},
        {
            "role": "user",
            "content": f"Escreva uma legenda NOVA e diferente para este post.\nTítulo: {post_titulo}\n"
            f"Slides:\n{conteudo}\n\nResponda só com o texto da legenda, sem hashtags.",
        },
    ]
    proprio = cliente is None
    cliente = cliente or httpx.Client()
    try:
        resp = cliente.post(
            f"{s.ollama_url.rstrip('/')}/api/chat",
            json={"model": s.ollama_modelo, "messages": mensagens, "stream": False, "options": {"temperature": 0.9}},
            timeout=s.ia_timeout,
        )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise IAErro(f"Ollama indisponível: {exc}") from exc
    finally:
        if proprio:
            cliente.close()
    return resp.json()["message"]["content"].strip()
