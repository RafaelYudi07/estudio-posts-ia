"""Monta o Reels com FFmpeg.

Dois modos:
- sem vídeo de fundo: as telas (opacas) se sucedem com transição de fade;
- com vídeo de fundo (ex.: gameplay gravado por você): as telas transparentes entram por cima do vídeo.
Áudio: música de `assets/musica` se houver; senão o áudio do próprio vídeo de fundo; senão silêncio.
"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

LARGURA, ALTURA, FPS = 1080, 1920, 30
TRANSICAO = 0.4


class VideoErro(RuntimeError):
    pass


def duracao_cena(tipo: str, texto: str, titulo: str) -> float:
    if tipo == "cta":
        return 2.5
    palavras = len((titulo + " " + texto).split())
    return round(min(6.0, max(3.0, 1.5 + palavras * 0.28)), 2)


def ffmpeg_disponivel() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def tem_audio(caminho: Path) -> bool:
    saida = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "json", str(caminho)],
        capture_output=True, text=True, check=False,
    )
    try:
        return bool(json.loads(saida.stdout or "{}").get("streams"))
    except json.JSONDecodeError:
        return False


def comando_reels(
    telas: list[Path],
    duracoes: list[float],
    saida: Path,
    fundo_video: Path | None = None,
    musica: Path | None = None,
    audio_do_fundo: bool = False,
) -> list[str]:
    if not telas or len(telas) != len(duracoes):
        raise VideoErro("telas e durações precisam ter o mesmo tamanho")
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    filtros: list[str] = []

    if fundo_video is None:
        for tela, d in zip(telas, duracoes):
            cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{d:.2f}", "-i", str(tela)]
        for i in range(len(telas)):
            filtros.append(f"[{i}:v]scale={LARGURA}:{ALTURA},setsar=1,format=yuv420p[t{i}]")
        atual = "t0"
        acumulado = duracoes[0]
        for i in range(1, len(telas)):
            offset = acumulado - TRANSICAO
            filtros.append(f"[{atual}][t{i}]xfade=transition=fade:duration={TRANSICAO}:offset={offset:.2f}[x{i}]")
            atual = f"x{i}"
            acumulado = offset + duracoes[i]
        total = acumulado
        video_final = atual
        proximo = len(telas)
    else:
        total = sum(duracoes)
        cmd += ["-stream_loop", "-1", "-i", str(fundo_video)]
        filtros.append(
            f"[0:v]scale={LARGURA}:{ALTURA}:force_original_aspect_ratio=increase,"
            f"crop={LARGURA}:{ALTURA},setsar=1,fps={FPS},trim=duration={total:.2f},setpts=PTS-STARTPTS[base]"
        )
        for tela, d in zip(telas, duracoes):
            cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{d:.2f}", "-i", str(tela)]
        atual = "base"
        inicio = 0.0
        for i, d in enumerate(duracoes, start=1):
            fim_fade = max(0.0, d - 0.3)
            filtros.append(
                f"[{i}:v]format=rgba,fade=t=in:st=0:d=0.3:alpha=1,fade=t=out:st={fim_fade:.2f}:d=0.3:alpha=1,"
                f"setpts=PTS-STARTPTS+{inicio:.2f}/TB[o{i}]"
            )
            filtros.append(f"[{atual}][o{i}]overlay=0:0:eof_action=pass[v{i}]")
            atual = f"v{i}"
            inicio += d
        filtros.append(f"[{atual}]format=yuv420p[vf]")
        video_final = "vf"
        proximo = len(telas) + 1

    fade_saida = max(0.0, total - 1.0)
    if musica is not None:
        cmd += ["-stream_loop", "-1", "-i", str(musica)]
        filtros.append(f"[{proximo}:a]atrim=duration={total:.2f},afade=t=out:st={fade_saida:.2f}:d=1,asetpts=PTS-STARTPTS[a]")
    elif fundo_video is not None and audio_do_fundo:
        filtros.append(f"[0:a]atrim=duration={total:.2f},volume=0.7,afade=t=out:st={fade_saida:.2f}:d=1,asetpts=PTS-STARTPTS[a]")
    else:
        cmd += ["-f", "lavfi", "-t", f"{total:.2f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        filtros.append(f"[{proximo}:a]anull[a]")

    cmd += [
        "-filter_complex", ";".join(filtros),
        "-map", f"[{video_final}]", "-map", "[a]",
        "-t", f"{total:.2f}",
        "-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "20", "-r", str(FPS),
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
        "-movflags", "+faststart",
        str(saida),
    ]
    return cmd


def montar_reels(
    pngs: list[bytes],
    duracoes: list[float],
    fundo_video: Path | None = None,
    musica: Path | None = None,
) -> bytes:
    if not ffmpeg_disponivel():
        raise VideoErro("ffmpeg não encontrado (rode pelo Docker, que já vem com ele)")
    with tempfile.TemporaryDirectory() as tmp:
        pasta = Path(tmp)
        telas = []
        for i, png in enumerate(pngs):
            caminho = pasta / f"tela-{i:02d}.png"
            caminho.write_bytes(png)
            telas.append(caminho)
        saida = pasta / "reels.mp4"
        audio_fundo = bool(fundo_video and musica is None and tem_audio(fundo_video))
        cmd = comando_reels(telas, duracoes, saida, fundo_video, musica, audio_fundo)
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not saida.exists():
            raise VideoErro(f"ffmpeg falhou: {proc.stderr.strip()[-800:]}")
        return saida.read_bytes()
