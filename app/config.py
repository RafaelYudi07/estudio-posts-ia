"""Configuração lida do ambiente (.env). Valores editáveis pelo painel ficam na tabela `config`."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

RAIZ = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://insta:insta@db:5432/insta"
    # Token que protege /jobs e /webhook (o n8n manda no header X-Token)
    api_token: str = "troque-este-token"
    # Endereço público do painel/API, usado para montar URLs de mídia no modo local
    base_url: str = "http://localhost:8090"
    fuso: str = "America/Sao_Paulo"
    # Senha do painel (HTTP Basic). Vazio = sem senha, ok enquanto a porta só abre no seu Mac.
    painel_usuario: str = "admin"
    painel_senha: str = ""

    # Identidade da conta
    handle: str = "@seu.perfil"
    nome_conta: str = "Dev & Games"

    # Instagram (vazio = modo simulação)
    ig_access_token: str = ""
    ig_user_id: str = ""
    ig_api_version: str = "v23.0"
    # "instagram" = API com login do Instagram (graph.instagram.com, token de 60 dias)
    # "facebook"  = login unificado / portfólio empresarial (graph.facebook.com, token de usuário do sistema que não expira)
    ig_fluxo: str = "instagram"
    ig_base_url: str = ""

    @property
    def ig_base(self) -> str:
        if self.ig_base_url:
            return self.ig_base_url.rstrip("/")
        return "https://graph.facebook.com" if self.ig_fluxo == "facebook" else "https://graph.instagram.com"

    # IA
    ollama_url: str = "http://host.docker.internal:11434"
    ollama_modelo: str = "qwen2.5:7b"
    ia_timeout: float = 300.0

    # WhatsApp (Evolution API). Vazio = só registra no log.
    evolution_url: str = ""
    evolution_api_key: str = ""
    evolution_instance: str = ""
    whatsapp_admin: str = ""  # seu número, ex.: 5511999999999

    # Armazenamento de mídia: "local" (servido pelo próprio app) ou "s3" (Cloudflare R2)
    storage: str = "local"
    media_dir: Path = RAIZ / "data" / "media"
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_public_url: str = ""

    musica_dir: Path = RAIZ / "assets" / "musica"

    @property
    def ig_simulacao(self) -> bool:
        return not (self.ig_access_token and self.ig_user_id)


@lru_cache
def get_settings() -> Settings:
    return Settings()
