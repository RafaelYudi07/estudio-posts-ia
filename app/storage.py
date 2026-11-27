"""Guarda a mídia gerada. Sempre mantém cópia local (prévia no painel); no modo "s3" também
envia para o Cloudflare R2, cuja URL pública é a que o Instagram baixa."""
import mimetypes
from pathlib import Path

from app.config import get_settings


def caminho_local(chave: str) -> Path:
    return get_settings().media_dir / chave


def url_local(chave: str) -> str:
    return f"/media/{chave}"


def url_publica(midia: dict) -> str:
    """URL que vai para o Instagram, montada na hora de publicar.

    No modo local, usa o BASE_URL atual (o endereço do túnel muda a cada reinício).
    """
    s = get_settings()
    if s.storage == "s3" or not midia.get("chave"):
        return midia["url"]
    return f"{s.base_url.rstrip('/')}{url_local(midia['chave'])}"


def salvar(chave: str, dados: bytes) -> str:
    """Grava os bytes e devolve a URL pública (a que vai para o Instagram)."""
    s = get_settings()
    destino = caminho_local(chave)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(dados)
    if s.storage == "s3":
        _cliente_s3().put_object(
            Bucket=s.s3_bucket,
            Key=chave,
            Body=dados,
            ContentType=mimetypes.guess_type(chave)[0] or "application/octet-stream",
        )
        return f"{s.s3_public_url.rstrip('/')}/{chave}"
    return f"{s.base_url.rstrip('/')}{url_local(chave)}"


def apagar_prefixo(prefixo: str) -> None:
    """Remove arquivos antigos de um post antes de re-renderizar."""
    s = get_settings()
    pasta = caminho_local(prefixo)
    if pasta.is_dir():
        for arq in pasta.iterdir():
            if arq.is_file() and not arq.name.startswith("fundo"):
                arq.unlink()
    if s.storage == "s3":
        cli = _cliente_s3()
        resp = cli.list_objects_v2(Bucket=s.s3_bucket, Prefix=prefixo.rstrip("/") + "/")
        for obj in resp.get("Contents", []):
            if not obj["Key"].rsplit("/", 1)[-1].startswith("fundo"):
                cli.delete_object(Bucket=s.s3_bucket, Key=obj["Key"])


def publico(s=None) -> bool:
    """O Instagram só consegue baixar mídia de uma URL pública de verdade."""
    s = s or get_settings()
    if s.storage == "s3":
        return bool(s.s3_public_url)
    return not any(h in s.base_url for h in ("localhost", "127.0.0.1", "host.docker.internal"))


def _cliente_s3():
    import boto3

    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint,
        aws_access_key_id=s.s3_access_key,
        aws_secret_access_key=s.s3_secret_key,
        region_name="auto",
    )
