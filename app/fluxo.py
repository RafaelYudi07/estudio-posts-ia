"""Orquestra o ciclo de vida de um post: gerar -> renderizar -> aprovar -> publicar -> medir."""
import logging
import threading
import uuid
from datetime import datetime, timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from app import agenda, ajustes, coleta, ia, storage, whatsapp
from app.config import get_settings
from app.db import nova_sessao
from app.instagram import Instagram, InstagramErro, cliente_padrao
from app.models import FORMATOS, NICHOS, Evento, Ideia, Item, Metrica, Post, Status, agora
from app.render import imagens, video

log = logging.getLogger(__name__)

# Ollama e Chromium pesam: um post gerado por vez
_trava_geracao = threading.Lock()


class FluxoErro(RuntimeError):
    pass


def registrar(db: Session, post: Post | None, tipo: str, mensagem: str = "") -> None:
    db.add(Evento(post_id=post.id if post else None, tipo=tipo, mensagem=mensagem[:2000]))
    db.commit()


# ---------- criação ----------
def criar_post(
    db: Session,
    nicho: str,
    formato: str,
    tema: str,
    origem: str = "manual",
    item: Item | None = None,
    ideia: Ideia | None = None,
) -> Post:
    if nicho not in NICHOS:
        raise FluxoErro(f"nicho inválido: {nicho}")
    if formato not in FORMATOS:
        raise FluxoErro(f"formato inválido: {formato}")
    post = Post(
        nicho=nicho,
        formato=formato,
        tema=tema.strip(),
        origem=origem,
        item_id=item.id if item else None,
        ideia_id=ideia.id if ideia else None,
        fonte_credito=item.fonte.nome if item else "",
        status=Status.GERANDO,
    )
    if item:
        item.usado = True
    if ideia:
        ideia.usada = True
    db.add(post)
    db.commit()
    registrar(db, post, "criado", f"{formato} de {nicho}: {tema[:200]}")
    return post


def gerar(post_id: int, notificar: bool = True) -> None:
    """Roda em segundo plano: IA escreve, render desenha, WhatsApp avisa."""
    with _trava_geracao:
        db = nova_sessao()
        try:
            post = db.get(Post, post_id)
            if post is None:
                return
            post.status = Status.GERANDO
            post.erro = None
            db.commit()
            material = ""
            if post.item:
                material = f"Título: {post.item.titulo}\nLink: {post.item.link}\n{post.item.resumo}"
            try:
                r = ia.gerar_rascunho(ajustes.obter(db, "voz"), post.formato, post.nicho, post.tema, material)
            except ia.IAErro as exc:
                _falhar(db, post, f"IA: {exc}")
                return
            post.titulo = r.titulo
            post.slides = [s.model_dump() for s in r.slides]
            post.legenda = r.legenda
            post.hashtags = r.hashtags
            db.commit()
            registrar(db, post, "rascunho", "texto gerado pela IA")
            if renderizar(db, post) and notificar:
                notificar_rascunho(db, post)
        finally:
            db.close()


def _falhar(db: Session, post: Post, erro: str) -> None:
    log.error("post %s: %s", post.id, erro)
    post.status = Status.ERRO
    post.erro = erro[:2000]
    db.commit()
    registrar(db, post, "erro", erro)


# ---------- render ----------
def _caminho_fundo(post: Post, campo: str):
    chave = getattr(post, campo)
    if not chave:
        return None
    caminho = storage.caminho_local(chave)
    return caminho if caminho.exists() else None


def renderizar(db: Session, post: Post) -> bool:
    """Gera as mídias do post. Em caso de erro, marca o post e devolve False."""
    try:
        post.midias = _renderizar(post)
    except Exception as exc:  # erro de Chromium/FFmpeg não pode derrubar o app
        log.exception("render do post %s falhou", post.id)
        _falhar(db, post, f"Render: {exc}")
        return False
    if post.status in (Status.GERANDO, Status.ERRO):
        post.status = Status.RASCUNHO
    post.erro = None
    db.commit()
    registrar(db, post, "render", f"{len(post.midias)} arquivo(s)")
    return True


def _renderizar(post: Post) -> list[dict]:
    if not post.slides:
        raise FluxoErro("post sem slides")
    telas = imagens.telas_do_post(post.formato, post.slides)
    rotulo = "games" if post.nicho == "games" else "dev"
    if post.item and post.item.fonte:
        rotulo = "notícia" if post.nicho == "games" else rotulo
    credito = f"fonte: {post.fonte_credito}" if post.fonte_credito else ""
    fundo_img = _caminho_fundo(post, "fundo_imagem")
    fundo_uri = imagens.data_uri(fundo_img) if fundo_img else None
    versao = uuid.uuid4().hex[:6]
    prefixo = f"posts/{post.id}"
    storage.apagar_prefixo(prefixo)
    midias: list[dict] = []

    if post.formato in ("carrossel", "imagem"):
        htmls = [
            (
                imagens.montar_html(t, i + 1, len(telas), post.nicho, imagens.FEED, rotulo, credito, fundo_uri),
                imagens.FEED,
                False,
            )
            for i, t in enumerate(telas)
        ]
        for i, png in enumerate(imagens.renderizar(htmls), start=1):
            chave = f"{prefixo}/{versao}-slide-{i:02d}.jpg"
            url = storage.salvar(chave, imagens.png_para_jpeg(png))
            midias.append({"tipo": "imagem", "chave": chave, "url": url})
        return midias

    # reels
    fundo_vid = _caminho_fundo(post, "fundo_video")
    transparente = fundo_vid is not None
    htmls = [
        (
            imagens.montar_html(
                t, i + 1, 1, post.nicho, imagens.VERTICAL, rotulo, credito,
                None if transparente else fundo_uri, transparente=transparente, video=True,
            ),
            imagens.VERTICAL,
            transparente,
        )
        for i, t in enumerate(telas)
    ]
    # capa do reels (opaca, sempre)
    htmls.append(
        (imagens.montar_html(telas[0], 1, 1, post.nicho, imagens.VERTICAL, rotulo, credito, fundo_uri, video=True),
         imagens.VERTICAL, False)
    )
    pngs = imagens.renderizar(htmls)
    capa_png, cenas = pngs[-1], pngs[:-1]
    duracoes = [video.duracao_cena(t.tipo, t.texto, t.titulo) for t in telas]
    musica = None
    if post.musica:
        candidata = get_settings().musica_dir / post.musica
        musica = candidata if candidata.exists() else None
    mp4 = video.montar_reels(cenas, duracoes, fundo_vid, musica)
    chave_video = f"{prefixo}/{versao}-reels.mp4"
    chave_capa = f"{prefixo}/{versao}-capa.jpg"
    midias.append({"tipo": "video", "chave": chave_video, "url": storage.salvar(chave_video, mp4)})
    midias.append({"tipo": "capa", "chave": chave_capa, "url": storage.salvar(chave_capa, imagens.png_para_jpeg(capa_png))})
    return midias


# ---------- aprovação ----------
def notificar_rascunho(db: Session, post: Post) -> None:
    resumo = (
        f"📝 *Post #{post.id}* ({post.formato}, {post.nicho})\n*{post.titulo}*\n\n"
        f"{post.legenda_final[:700]}\n\n"
        f"Responda: *1 {post.id}* aprova · *2 {post.id}* outra legenda · *3 {post.id}* descarta"
    )
    principal = next((m for m in post.midias if m["tipo"] == "video"), post.midias[0] if post.midias else None)
    try:
        if principal:
            whatsapp.enviar_midia(storage.caminho_local(principal["chave"]), resumo)
        else:
            whatsapp.enviar_texto(resumo)
    except Exception as exc:  # WhatsApp fora do ar não impede aprovar pelo painel
        log.warning("não consegui avisar no WhatsApp: %s", exc)
        registrar(db, post, "aviso", f"WhatsApp: {exc}")


def aprovar(db: Session, post: Post, quando: datetime | None = None) -> Post:
    if post.status not in (Status.RASCUNHO, Status.ERRO, Status.APROVADO):
        raise FluxoErro(f"post #{post.id} está '{post.status}' e não pode ser aprovado")
    if not post.midias:
        raise FluxoErro(f"post #{post.id} ainda não tem mídia renderizada")
    post.agendado_para = quando or agenda.proximo_horario_livre(db, ignorar_post=post.id)
    post.status = Status.APROVADO
    post.erro = None
    post.tentativas = 0
    db.commit()
    registrar(db, post, "aprovado", f"agendado para {agenda.formatar(post.agendado_para)}")
    return post


def descartar(db: Session, post: Post) -> Post:
    if post.status in (Status.PUBLICADO, Status.PUBLICANDO):
        raise FluxoErro("post já publicado não pode ser descartado")
    post.status = Status.DESCARTADO
    post.agendado_para = None
    db.commit()
    registrar(db, post, "descartado")
    return post


def voltar_para_rascunho(db: Session, post: Post) -> Post:
    if post.status in (Status.PUBLICADO, Status.PUBLICANDO, Status.GERANDO):
        raise FluxoErro(f"post '{post.status}' não volta para rascunho")
    post.status = Status.RASCUNHO
    post.agendado_para = None
    db.commit()
    registrar(db, post, "rascunho", "voltou para rascunho")
    return post


def trocar_legenda(db: Session, post: Post, legenda: str) -> Post:
    post.legenda = legenda.strip()
    db.commit()
    registrar(db, post, "legenda", "legenda editada")
    return post


def gerar_nova_legenda(db: Session, post: Post) -> Post:
    post.legenda = ia.nova_legenda(ajustes.obter(db, "voz"), post.titulo, post.slides)
    db.commit()
    registrar(db, post, "legenda", "nova legenda gerada pela IA")
    return post


# ---------- publicação ----------
def publicar(db: Session, post: Post, ig: Instagram) -> Post:
    """Publica um post já reservado (status PUBLICANDO)."""
    s = get_settings()
    try:
        if not ig.simulado and not storage.publico(s):
            raise InstagramErro(
                "a mídia está num endereço local que o Instagram não alcança: configure o R2 (STORAGE=s3)"
            )
        legenda = post.legenda_final
        if len(legenda) > 2200:
            raise InstagramErro(f"legenda com {len(legenda)} caracteres (limite 2200)")
        if post.formato == "reels":
            url_video = next(storage.url_publica(m) for m in post.midias if m["tipo"] == "video")
            url_capa = next((storage.url_publica(m) for m in post.midias if m["tipo"] == "capa"), None)
            res = ig.publicar_reels(url_video, legenda, url_capa)
        elif post.formato == "imagem" or len(post.midias) == 1:
            res = ig.publicar_imagem(storage.url_publica(post.midias[0]), legenda)
        else:
            res = ig.publicar_carrossel([storage.url_publica(m) for m in post.midias if m["tipo"] == "imagem"], legenda)
    except (InstagramErro, StopIteration, KeyError, IndexError) as exc:
        post.tentativas += 1
        # até 3 tentativas, 15 min de intervalo; depois fica em erro esperando você
        if post.tentativas < 3:
            post.status = Status.APROVADO
            post.agendado_para = agora() + timedelta(minutes=15)
        else:
            post.status = Status.ERRO
        post.erro = f"Publicação: {exc}"
        db.commit()
        registrar(db, post, "erro", post.erro)
        if post.status == Status.ERRO:
            _avisar(f"❌ Post #{post.id} falhou 3 vezes: {exc}")
        return post

    post.status = Status.PUBLICADO
    post.publicado_em = agora()
    post.ig_media_id = res.media_id
    post.ig_permalink = res.permalink
    post.erro = None
    db.commit()
    registrar(db, post, "publicado", ("[simulação] " if res.simulado else "") + (res.permalink or res.media_id))
    _avisar(f"✅ Post #{post.id} publicado{' (simulação)' if res.simulado else ''}: {res.permalink or res.media_id}")
    return post


def _reservar(db: Session, post_id: int) -> bool:
    """Troca APROVADO -> PUBLICANDO de forma atômica, para dois jobs não publicarem o mesmo post."""
    resultado = db.execute(
        update(Post).where(Post.id == post_id, Post.status == Status.APROVADO).values(status=Status.PUBLICANDO)
    )
    db.commit()
    return resultado.rowcount == 1


def publicar_pendentes(db: Session, ig: Instagram | None = None, maximo: int = 3) -> dict:
    ig = ig or cliente_padrao(db)
    vencidos = (
        db.query(Post)
        .filter(Post.status == Status.APROVADO, Post.agendado_para <= agora())
        .order_by(Post.agendado_para)
        .limit(maximo)
        .all()
    )
    resumo = {"publicados": [], "erros": [], "simulacao": ig.simulado}
    if not vencidos:
        return resumo
    try:
        limite = ig.limite_publicacao()
        usados, total = limite.get("quota_usage", 0), (limite.get("config") or {}).get("quota_total", 100)
        if usados >= total:
            resumo["erros"].append(f"limite diário da API atingido ({usados}/{total})")
            return resumo
    except InstagramErro as exc:
        resumo["erros"].append(f"não consegui ler o limite: {exc}")
        return resumo
    for post in vencidos:
        if not _reservar(db, post.id):
            continue
        db.refresh(post)
        publicar(db, post, ig)
        (resumo["publicados"] if post.status == Status.PUBLICADO else resumo["erros"]).append(post.id)
    return resumo


def publicar_agora(db: Session, post: Post, ig: Instagram | None = None) -> Post:
    if post.status not in (Status.RASCUNHO, Status.APROVADO, Status.ERRO):
        raise FluxoErro(f"post '{post.status}' não pode ser publicado")
    if not post.midias:
        raise FluxoErro("post sem mídia")
    post.status = Status.APROVADO
    post.agendado_para = agora()
    db.commit()
    if not _reservar(db, post.id):
        raise FluxoErro("outro processo já está publicando este post")
    db.refresh(post)
    return publicar(db, post, ig or cliente_padrao(db))


def _avisar(texto: str) -> None:
    try:
        whatsapp.enviar_texto(texto)
    except Exception as exc:
        log.warning("aviso no WhatsApp falhou: %s", exc)


# ---------- jobs ----------
def coletar_e_rascunhar(db: Session) -> dict:
    resumo = coleta.coletar(db)
    qtd = int(ajustes.obter(db, "rascunhos_por_coleta") or 0)
    minimo = float(ajustes.obter(db, "score_minimo") or 0)
    criados = []
    for item in coleta.melhores_itens(db, qtd, minimo):
        nicho = item.fonte.nicho if item.fonte else "games"
        post = criar_post(db, nicho, "carrossel", item.titulo, origem="item", item=item)
        criados.append(post.id)
    resumo["rascunhos"] = criados
    return resumo


def coletar_metricas(db: Session, ig: Instagram | None = None, dias: int = 30) -> dict:
    ig = ig or cliente_padrao(db)
    desde = agora() - timedelta(days=dias)
    posts = db.query(Post).filter(Post.status == Status.PUBLICADO, Post.publicado_em >= desde).all()
    atualizados = 0
    for post in posts:
        if not post.ig_media_id:
            continue
        try:
            valores = ig.metricas(post.ig_media_id)
        except InstagramErro as exc:
            registrar(db, post, "aviso", f"métricas: {exc}")
            continue
        if valores:
            db.add(Metrica(post_id=post.id, **valores))
            atualizados += 1
    db.commit()
    return {"posts": len(posts), "atualizados": atualizados, "simulacao": ig.simulado}


def renovar_token(db: Session, ig: Instagram | None = None) -> dict:
    ig = ig or cliente_padrao(db)
    if ig.simulado:
        return {"renovado": False, "motivo": "sem token (simulação)"}
    if ig.fluxo == "facebook":
        return {"renovado": False, "motivo": "token de usuário do sistema não expira"}
    token, expira = ig.renovar_token()
    ajustes.definir(db, "ig_access_token", token)
    ajustes.definir(db, "ig_token_renovado_em", agora().isoformat(timespec="seconds"))
    return {"renovado": True, "expira_em_dias": round(expira / 86400)}


# ---------- comandos do WhatsApp ----------
def _alvo(db: Session, post_id: int | None) -> Post | None:
    if post_id:
        return db.get(Post, post_id)
    return db.query(Post).filter(Post.status == Status.RASCUNHO).order_by(Post.atualizado_em.desc()).first()


def processar_comando(db: Session, cmd: whatsapp.Comando) -> tuple[str, int | None]:
    """Executa o comando e devolve (resposta, id de post para gerar em segundo plano)."""
    if cmd.acao == "ajuda":
        return whatsapp.AJUDA, None
    if cmd.acao == "status":
        contagem = {s: db.query(Post).filter(Post.status == s).count() for s in Status.TODOS}
        prox = (
            db.query(Post).filter(Post.status == Status.APROVADO).order_by(Post.agendado_para).first()
        )
        linhas = [f"{k}: {v}" for k, v in contagem.items() if v]
        if prox:
            linhas.append(f"próximo: #{prox.id} em {agenda.formatar(prox.agendado_para)}")
        return "📊 " + (" · ".join(linhas) or "fila vazia"), None
    if cmd.acao == "ideia":
        db.add(Ideia(texto=cmd.texto, nicho=cmd.nicho or "dev"))
        db.commit()
        return f"💡 Ideia guardada ({cmd.nicho}).", None
    if cmd.acao == "post":
        post = criar_post(db, cmd.nicho, cmd.formato, cmd.texto)
        return f"⏳ Gerando o post #{post.id}, te mando a prévia quando ficar pronto.", post.id

    post = _alvo(db, cmd.post_id)
    if post is None:
        return "Não achei esse post. Mande *status* para ver a fila.", None
    try:
        if cmd.acao == "aprovar":
            aprovar(db, post)
            return f"✅ #{post.id} agendado para {agenda.formatar(post.agendado_para)}.", None
        if cmd.acao == "descartar":
            descartar(db, post)
            return f"🗑️ #{post.id} descartado.", None
        if cmd.acao == "legenda":
            trocar_legenda(db, post, cmd.texto)
            return f"✏️ Legenda do #{post.id} trocada. Mande *1 {post.id}* para aprovar.", None
        if cmd.acao == "nova_legenda":
            gerar_nova_legenda(db, post)
            return f"✏️ Nova legenda do #{post.id}:\n\n{post.legenda}\n\n*1 {post.id}* aprova · *2 {post.id}* outra", None
    except (FluxoErro, ia.IAErro) as exc:
        return f"⚠️ {exc}", None
    return whatsapp.AJUDA, None
