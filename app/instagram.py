"""Cliente da Instagram API with Instagram Login (graph.instagram.com).

Sem token configurado, roda em SIMULAÇÃO: registra o que faria e devolve ids falsos,
para o fluxo inteiro poder ser testado antes de a conta existir.
"""
import logging
import time
import uuid
from dataclasses import dataclass

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)

METRICAS_FEED = ["reach", "likes", "comments", "saved", "shares", "views"]
CAMPOS_METRICA = {
    "reach": "alcance",
    "likes": "curtidas",
    "comments": "comentarios",
    "saved": "salvos",
    "shares": "compartilhamentos",
    "views": "views",
}


class InstagramErro(RuntimeError):
    pass


@dataclass
class Publicado:
    media_id: str
    permalink: str | None
    simulado: bool


class Instagram:
    def __init__(
        self,
        token: str,
        user_id: str,
        cliente: httpx.Client | None = None,
        espera_status: float = 5.0,
        max_espera: float = 600.0,
    ):
        s = get_settings()
        self.token = token
        self.user_id = user_id
        self.simulado = not (token and user_id)
        self.fluxo = s.ig_fluxo
        self.raiz = s.ig_base
        self.base = f"{self.raiz}/{s.ig_api_version}"
        self.cliente = cliente or httpx.Client(timeout=60)
        self.espera_status = espera_status
        self.max_espera = max_espera

    # ---------- baixo nível ----------
    def _req(self, metodo: str, caminho: str, **params) -> dict:
        params["access_token"] = self.token
        url = caminho if caminho.startswith("http") else f"{self.base}/{caminho.lstrip('/')}"
        if metodo == "GET":
            resp = self.cliente.get(url, params=params)
        else:
            resp = self.cliente.post(url, data=params)
        try:
            corpo = resp.json()
        except ValueError:
            corpo = {"raw": resp.text}
        if resp.status_code >= 400 or "error" in corpo:
            erro = corpo.get("error", corpo)
            msg = erro.get("error_user_msg") or erro.get("message") if isinstance(erro, dict) else str(erro)
            raise InstagramErro(f"{resp.status_code} em {caminho}: {msg}")
        return corpo

    # ---------- conta ----------
    def perfil(self) -> dict:
        if self.simulado:
            return {"username": "simulacao", "user_id": "0", "simulado": True}
        # no login unificado, /me é o usuário do sistema; por isso consulta a conta pelo ID
        return self._req("GET", self.user_id, fields="id,username,followers_count,media_count")

    def limite_publicacao(self) -> dict:
        if self.simulado:
            return {"quota_usage": 0, "config": {"quota_total": 100}, "simulado": True}
        dados = self._req("GET", f"{self.user_id}/content_publishing_limit", fields="quota_usage,config")
        return (dados.get("data") or [{}])[0]

    def renovar_token(self) -> tuple[str, int]:
        """Troca o token de longa duração por outro válido por mais ~60 dias."""
        if self.simulado or self.fluxo == "facebook":
            return self.token, 0  # token de usuário do sistema não expira
        dados = self._req("GET", f"{self.raiz}/refresh_access_token", grant_type="ig_refresh_token")
        return dados["access_token"], int(dados.get("expires_in", 0))

    # ---------- publicação ----------
    def _container(self, **params) -> str:
        if self.simulado:
            cid = f"sim-container-{uuid.uuid4().hex[:8]}"
            log.info("[simulação] POST /%s/media %s -> %s", self.user_id or "me", params, cid)
            return cid
        return self._req("POST", f"{self.user_id}/media", **params)["id"]

    def _aguardar(self, container_id: str) -> None:
        """Vídeos são processados de forma assíncrona; imagem normalmente já sai FINISHED."""
        if self.simulado:
            return
        inicio = time.monotonic()
        while True:
            status = self._req("GET", container_id, fields="status_code,status").get("status_code")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                detalhe = self._req("GET", container_id, fields="status").get("status", "")
                raise InstagramErro(f"container {container_id} terminou com {status}: {detalhe}")
            if time.monotonic() - inicio > self.max_espera:
                raise InstagramErro(f"container {container_id} não ficou pronto em {self.max_espera:.0f}s")
            time.sleep(self.espera_status)

    def _publicar(self, creation_id: str) -> Publicado:
        if self.simulado:
            mid = f"sim-{uuid.uuid4().hex[:10]}"
            log.info("[simulação] POST /media_publish creation_id=%s -> %s", creation_id, mid)
            return Publicado(mid, None, True)
        mid = self._req("POST", f"{self.user_id}/media_publish", creation_id=creation_id)["id"]
        try:
            link = self._req("GET", mid, fields="permalink").get("permalink")
        except InstagramErro:
            link = None
        return Publicado(mid, link, False)

    def publicar_imagem(self, url: str, legenda: str) -> Publicado:
        cid = self._container(image_url=url, caption=legenda)
        self._aguardar(cid)
        return self._publicar(cid)

    def publicar_carrossel(self, urls: list[str], legenda: str) -> Publicado:
        if not 2 <= len(urls) <= 10:
            raise InstagramErro(f"carrossel precisa de 2 a 10 itens (veio {len(urls)})")
        filhos = []
        for url in urls:
            if url.lower().endswith(".mp4"):
                filhos.append(self._container(media_type="VIDEO", video_url=url, is_carousel_item="true"))
            else:
                filhos.append(self._container(image_url=url, is_carousel_item="true"))
        for f in filhos:
            self._aguardar(f)
        cid = self._container(media_type="CAROUSEL", children=",".join(filhos), caption=legenda)
        self._aguardar(cid)
        return self._publicar(cid)

    def publicar_reels(self, url_video: str, legenda: str, url_capa: str | None = None) -> Publicado:
        params = {"media_type": "REELS", "video_url": url_video, "caption": legenda, "share_to_feed": "true"}
        if url_capa:
            params["cover_url"] = url_capa
        cid = self._container(**params)
        self._aguardar(cid)
        return self._publicar(cid)

    # ---------- métricas ----------
    def metricas(self, media_id: str) -> dict[str, int]:
        if self.simulado or media_id.startswith("sim-"):
            return {}
        saida: dict[str, int] = {}
        try:
            dados = self._req("GET", f"{media_id}/insights", metric=",".join(METRICAS_FEED))
            itens = dados.get("data", [])
        except InstagramErro:
            # algumas métricas não existem para todo tipo de mídia: pede uma por uma
            itens = []
            for m in METRICAS_FEED:
                try:
                    itens += self._req("GET", f"{media_id}/insights", metric=m).get("data", [])
                except InstagramErro:
                    continue
        for item in itens:
            nome = CAMPOS_METRICA.get(item.get("name"))
            valores = item.get("values") or [{}]
            if nome:
                saida[nome] = int(valores[0].get("value", 0) or 0)
        return saida


def cliente_padrao(db) -> Instagram:
    from app import ajustes

    return Instagram(ajustes.ig_token(db), get_settings().ig_user_id)
