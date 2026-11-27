"""Transforma os slides de um post em PNGs usando um template HTML e o Chromium (Playwright)."""
import base64
import io
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape
from PIL import Image
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name
from pygments.util import ClassNotFound

from app.config import get_settings

PASTA = Path(__file__).parent / "templates"
_env = Environment(loader=FileSystemLoader(PASTA), autoescape=select_autoescape(["html"]))

FEED = (1080, 1350)  # 4:5, o maior tamanho vertical aceito no feed
VERTICAL = (1080, 1920)  # 9:16, reels


@dataclass
class Tela:
    tipo: str  # capa | conteudo | cta
    titulo: str = ""
    texto: str = ""
    codigo: str = ""
    linguagem: str = ""


def telas_do_post(formato: str, slides: list[dict]) -> list[Tela]:
    telas = []
    for i, s in enumerate(slides):
        telas.append(
            Tela(
                tipo="capa" if i == 0 else "conteudo",
                titulo=s.get("titulo", ""),
                texto=s.get("texto", ""),
                codigo=s.get("codigo", "") or "",
                linguagem=s.get("linguagem", "") or "",
            )
        )
    if formato in ("carrossel", "reels") and telas:
        telas.append(Tela(tipo="cta"))
    return telas[:10]  # limite do carrossel no Instagram


def titulo_html(titulo: str) -> Markup:
    """*palavra* vira destaque na cor da marca."""
    seguro = str(escape(titulo))
    return Markup(re.sub(r"\*(.+?)\*", r'<span class="marca">\1</span>', seguro))


def codigo_html(codigo: str, linguagem: str) -> str:
    if not codigo.strip():
        return ""
    try:
        lexer = get_lexer_by_name(linguagem or "text")
    except ClassNotFound:
        lexer = TextLexer()
    fmt = HtmlFormatter(noclasses=True, style="monokai", nobackground=True)
    return highlight(codigo.rstrip(), lexer, fmt)


def _tamanhos(tela: Tela) -> dict:
    n = len(tela.titulo.replace("*", ""))
    if tela.tipo == "capa":
        t = 112 if n <= 28 else 94 if n <= 55 else 78
    else:
        t = 74 if n <= 28 else 62 if n <= 55 else 54
    if tela.codigo:
        t = min(t, 60)
    m = len(tela.texto)
    texto = 46 if m <= 110 else 40 if m <= 220 else 34
    linhas = tela.codigo.count("\n") + 1
    codigo = 32 if linhas <= 6 else 28 if linhas <= 10 else 24
    return {"tamanho_titulo": t, "tamanho_texto": texto, "tamanho_codigo": codigo}


def data_uri(caminho: Path) -> str:
    tipo = mimetypes.guess_type(caminho.name)[0] or "image/jpeg"
    return f"data:{tipo};base64,{base64.b64encode(caminho.read_bytes()).decode()}"


def montar_html(
    tela: Tela,
    indice: int,
    total: int,
    tema: str,
    tamanho: tuple[int, int],
    rotulo: str,
    credito: str = "",
    fundo: str | None = None,
    transparente: bool = False,
    video: bool = False,
) -> str:
    s = get_settings()
    largura, altura = tamanho
    return _env.get_template("slide.html").render(
        largura=largura,
        altura=altura,
        margem=80 if altura <= 1350 else 90,
        tema=tema,
        tipo=tela.tipo,
        titulo_html=titulo_html(tela.titulo),
        texto=tela.texto,
        codigo_html=Markup(codigo_html(tela.codigo, tela.linguagem)),
        indice=indice,
        total=total,
        handle=s.handle,
        rotulo=rotulo,
        credito=credito,
        fundo=fundo if tela.tipo == "capa" else None,
        transparente=transparente,
        video=video,
        **_tamanhos(tela),
    )


def renderizar(htmls: list[tuple[str, tuple[int, int], bool]]) -> list[bytes]:
    """Recebe (html, (largura, altura), fundo_transparente) e devolve PNGs."""
    from playwright.sync_api import sync_playwright

    pngs = []
    with sync_playwright() as p:
        navegador = p.chromium.launch(args=["--disable-dev-shm-usage"])
        try:
            pagina = navegador.new_page()
            for html, (largura, altura), transparente in htmls:
                pagina.set_viewport_size({"width": largura, "height": altura})
                pagina.set_content(html, wait_until="load")
                pagina.evaluate("document.fonts.ready")
                pngs.append(pagina.screenshot(type="png", omit_background=transparente, full_page=False))
        finally:
            navegador.close()
    return pngs


def png_para_jpeg(png: bytes, qualidade: int = 92) -> bytes:
    """O Instagram só aceita JPEG na publicação de imagens."""
    img = Image.open(io.BytesIO(png)).convert("RGB")
    saida = io.BytesIO()
    img.save(saida, "JPEG", quality=qualidade, optimize=True, progressive=True)
    return saida.getvalue()
