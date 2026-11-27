"""Render de verdade (Chromium + FFmpeg). Roda dentro do Docker; fora dele é pulado se faltar algo."""
import io
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.render import imagens, video


def chromium_ok() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


precisa_chromium = pytest.mark.skipif(not chromium_ok(), reason="Chromium do Playwright não instalado")
precisa_ffmpeg = pytest.mark.skipif(not video.ffmpeg_disponivel(), reason="ffmpeg não instalado")


def test_telas_adiciona_cta_e_respeita_limite():
    slides = [{"titulo": f"s{i}"} for i in range(12)]
    telas = imagens.telas_do_post("carrossel", slides)
    assert len(telas) == 10 and telas[0].tipo == "capa"
    assert [t.tipo for t in imagens.telas_do_post("carrossel", slides[:3])][-1] == "cta"
    assert len(imagens.telas_do_post("imagem", slides[:1])) == 1


def test_titulo_destaca_e_escapa_html():
    assert str(imagens.titulo_html("Use *Git* <b>")) == 'Use <span class="marca">Git</span> &lt;b&gt;'


def test_codigo_colorido():
    html = imagens.codigo_html("def f():\n    return 1", "python")
    assert "<pre" in html and "def" in html
    assert imagens.codigo_html("", "python") == ""
    assert "x" in imagens.codigo_html("x", "linguagem-que-nao-existe")


def test_comando_ffmpeg_sem_fundo(tmp_path):
    cmd = video.comando_reels([tmp_path / "a.png", tmp_path / "b.png"], [3.0, 4.0], tmp_path / "o.mp4")
    filtro = cmd[cmd.index("-filter_complex") + 1]
    assert "xfade=transition=fade:duration=0.4:offset=2.60" in filtro
    assert "anullsrc" in " ".join(cmd)
    assert cmd[cmd.index("-t", cmd.index("-filter_complex")) + 1] == "6.60"


def test_comando_ffmpeg_com_fundo_e_musica(tmp_path):
    cmd = video.comando_reels(
        [tmp_path / "a.png", tmp_path / "b.png"], [3.0, 3.0], tmp_path / "o.mp4",
        fundo_video=tmp_path / "f.mp4", musica=tmp_path / "m.mp3",
    )
    filtro = cmd[cmd.index("-filter_complex") + 1]
    assert "overlay=0:0" in filtro and "setpts=PTS-STARTPTS+3.00/TB" in filtro
    assert "[3:a]atrim=duration=6.00" in filtro


@precisa_chromium
def test_render_carrossel_real():
    telas = imagens.telas_do_post(
        "carrossel",
        [
            {"titulo": "3 truques de *Python*", "texto": "que ninguém te contou"},
            {"titulo": "Desempacotamento", "texto": "troque valores sem variável extra",
             "codigo": "a, b = 1, 2\na, b = b, a\nprint(a, b)", "linguagem": "python"},
        ],
    )
    htmls = [(imagens.montar_html(t, i + 1, len(telas), "dev", imagens.FEED, "dev"), imagens.FEED, False)
             for i, t in enumerate(telas)]
    pngs = imagens.renderizar(htmls)
    assert len(pngs) == 3
    jpg = imagens.png_para_jpeg(pngs[1])
    img = Image.open(io.BytesIO(jpg))
    assert img.format == "JPEG" and img.size == (1080, 1350)


@precisa_chromium
@precisa_ffmpeg
def test_render_reels_real(tmp_path):
    telas = imagens.telas_do_post("reels", [{"titulo": "Patch novo do *CS2*", "texto": "o que mudou"}])
    htmls = [(imagens.montar_html(t, 1, 1, "games", imagens.VERTICAL, "games", video=True), imagens.VERTICAL, False) for t in telas]
    pngs = imagens.renderizar(htmls)
    mp4 = video.montar_reels(pngs, [3.0, 2.5])
    arq = tmp_path / "r.mp4"
    arq.write_bytes(mp4)
    info = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height:format=duration", "-of", "json", str(arq)],
        capture_output=True, text=True, check=True,
    ).stdout)
    codecs = {s["codec_name"] for s in info["streams"]}
    assert codecs == {"h264", "aac"}
    assert abs(float(info["format"]["duration"]) - 5.1) < 0.3
    largura = next(s["width"] for s in info["streams"] if s["codec_name"] == "h264")
    assert largura == 1080


@precisa_chromium
@precisa_ffmpeg
def test_render_reels_com_video_de_fundo(tmp_path):
    fundo = tmp_path / "fundo.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-shortest", str(fundo)],
        check=True,
    )
    assert video.tem_audio(fundo)
    telas = imagens.telas_do_post("reels", [{"titulo": "Gameplay", "texto": "clutch 1v3"}])
    htmls = [(imagens.montar_html(t, 1, 1, "games", imagens.VERTICAL, "games", transparente=True, video=True), imagens.VERTICAL, True) for t in telas]
    mp4 = video.montar_reels(imagens.renderizar(htmls), [3.0, 2.5], fundo_video=fundo)
    assert len(mp4) > 10_000
