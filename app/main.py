"""App FastAPI: painel web, endpoints dos jobs (chamados pelo n8n) e webhook do WhatsApp."""
import base64
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import agenda, ajustes, fluxo, ia, storage, whatsapp
from app.config import get_settings
from app.db import criar_tabelas, get_db, nova_sessao
from app.instagram import InstagramErro, cliente_padrao
from app.models import FORMATOS, NICHOS, Evento, Fonte, Ideia, Item, Metrica, Post, Status

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

PASTA = Path(__file__).parent
templates = Jinja2Templates(directory=PASTA / "templates")
templates.env.filters["local"] = agenda.formatar
templates.env.globals["Status"] = Status


@asynccontextmanager
async def ciclo(app: FastAPI):
    s = get_settings()
    s.media_dir.mkdir(parents=True, exist_ok=True)
    criar_tabelas()
    with nova_sessao() as db:
        ajustes.semear(db)
        # posts que ficaram presos em "gerando"/"publicando" por um reinício voltam para um estado seguro
        db.query(Post).filter(Post.status == Status.GERANDO).update(
            {"status": Status.ERRO, "erro": "geração interrompida por reinício; use 'Gerar de novo'"}
        )
        db.query(Post).filter(Post.status == Status.PUBLICANDO).update(
            {"status": Status.ERRO, "erro": "publicação interrompida por reinício; confira no Instagram antes de tentar de novo"}
        )
        db.commit()
    yield


app = FastAPI(title="Estúdio de Posts IA", lifespan=ciclo)
app.mount("/static", StaticFiles(directory=PASTA / "static"), name="static")
get_settings().media_dir.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=get_settings().media_dir), name="media")

ROTAS_ABERTAS = ("/jobs/", "/webhook/", "/media/", "/saude")


@app.middleware("http")
async def senha_do_painel(request: Request, call_next):
    s = get_settings()
    if s.painel_senha and not request.url.path.startswith(ROTAS_ABERTAS):
        cabecalho = request.headers.get("authorization", "")
        ok = False
        if cabecalho.startswith("Basic "):
            try:
                usuario, _, senha = base64.b64decode(cabecalho[6:]).decode().partition(":")
                ok = secrets.compare_digest(usuario, s.painel_usuario) and secrets.compare_digest(senha, s.painel_senha)
            except (ValueError, UnicodeDecodeError):
                ok = False
        if not ok:
            return HTMLResponse("Senha necessária", status_code=401, headers={"WWW-Authenticate": 'Basic realm="painel"'})
    return await call_next(request)


def exigir_token(request: Request) -> None:
    enviado = request.headers.get("x-token") or request.query_params.get("token") or ""
    if not secrets.compare_digest(enviado, get_settings().api_token):
        raise HTTPException(401, "token inválido")


def voltar(url: str, msg: str = "", erro: bool = False) -> RedirectResponse:
    if msg:
        url += ("&" if "?" in url else "?") + ("erro=" if erro else "msg=") + quote(msg)
    return RedirectResponse(url, status_code=303)


def post_ou_404(db: Session, post_id: int) -> Post:
    post = db.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "post não encontrado")
    return post


def render(request: Request, nome: str, **ctx) -> HTMLResponse:
    ctx.update(
        request=request,
        s=get_settings(),
        msg=request.query_params.get("msg"),
        erro=request.query_params.get("erro"),
    )
    return templates.TemplateResponse(request, nome, ctx)


# =================== saúde e integrações ===================
def estado_integracoes(db: Session) -> dict:
    s = get_settings()
    estado = {}
    try:
        r = httpx.get(f"{s.ollama_url.rstrip('/')}/api/tags", timeout=3)
        modelos = [m["name"] for m in r.json().get("models", [])]
        estado["ia"] = (s.ollama_modelo in modelos, f"{s.ollama_modelo}" + ("" if s.ollama_modelo in modelos else " não encontrado"))
    except Exception as exc:
        estado["ia"] = (False, f"Ollama fora do ar ({type(exc).__name__})")
    ig = cliente_padrao(db)
    if ig.simulado:
        estado["instagram"] = (None, "simulação (sem token)")
    else:
        try:
            perfil = ig.perfil()
            estado["instagram"] = (True, f"@{perfil.get('username')}")
        except Exception as exc:
            estado["instagram"] = (False, str(exc)[:120])
    estado["whatsapp"] = (True, f"instância {s.evolution_instance}") if whatsapp.configurado() else (None, "desligado (só painel)")
    estado["storage"] = (
        (True, "R2 público") if s.storage == "s3" and storage.publico(s)
        else (None, "local (serve para simulação)") if not storage.publico(s)
        else (True, s.base_url)
    )
    return estado


@app.get("/saude")
def saude():
    return {"ok": True}


# =================== jobs (n8n) ===================
@app.post("/jobs/coletar", dependencies=[Depends(exigir_token)])
def job_coletar(tarefas: BackgroundTasks, db: Session = Depends(get_db)):
    resumo = fluxo.coletar_e_rascunhar(db)
    for pid in resumo["rascunhos"]:
        tarefas.add_task(fluxo.gerar, pid)
    return resumo


@app.post("/jobs/publicar", dependencies=[Depends(exigir_token)])
def job_publicar(db: Session = Depends(get_db)):
    return fluxo.publicar_pendentes(db)


@app.post("/jobs/metricas", dependencies=[Depends(exigir_token)])
def job_metricas(db: Session = Depends(get_db)):
    return fluxo.coletar_metricas(db)


@app.post("/jobs/renovar-token", dependencies=[Depends(exigir_token)])
def job_renovar_token(db: Session = Depends(get_db)):
    try:
        return fluxo.renovar_token(db)
    except InstagramErro as exc:
        return JSONResponse({"renovado": False, "erro": str(exc)}, status_code=502)


# =================== webhook WhatsApp ===================
@app.post("/webhook/whatsapp", dependencies=[Depends(exigir_token)])
async def webhook_whatsapp(request: Request, tarefas: BackgroundTasks, db: Session = Depends(get_db)):
    try:
        payload = await request.json()
    except ValueError:
        return {"ignorado": "corpo inválido"}
    msg = whatsapp.extrair_mensagem(payload)
    if msg is None or not whatsapp.e_admin(msg.numero):
        return {"ignorado": True}
    cmd = whatsapp.interpretar(msg.texto)
    resposta, gerar_id = fluxo.processar_comando(db, cmd)
    if gerar_id:
        tarefas.add_task(fluxo.gerar, gerar_id)
    tarefas.add_task(whatsapp.enviar_texto, resposta)
    return {"acao": cmd.acao, "resposta": resposta}


# =================== painel ===================
@app.get("/", response_class=HTMLResponse)
def inicio(request: Request, db: Session = Depends(get_db)):
    contagem = dict(db.query(Post.status, func.count(Post.id)).group_by(Post.status).all())
    agendados = db.query(Post).filter(Post.status == Status.APROVADO).order_by(Post.agendado_para).limit(8).all()
    rascunhos = (
        db.query(Post).filter(Post.status.in_([Status.RASCUNHO, Status.GERANDO, Status.ERRO]))
        .order_by(Post.atualizado_em.desc()).limit(8).all()
    )
    pauta = db.query(Item).filter(Item.usado.is_(False)).order_by(Item.score.desc()).limit(5).all()
    eventos = db.query(Evento).order_by(Evento.id.desc()).limit(12).all()
    return render(
        request, "inicio.html", contagem=contagem, agendados=agendados, rascunhos=rascunhos,
        pauta=pauta, eventos=eventos, integracoes=estado_integracoes(db),
    )


@app.post("/acoes/{job}")
def acao_manual(job: str, tarefas: BackgroundTasks, db: Session = Depends(get_db)):
    try:
        if job == "coletar":
            r = fluxo.coletar_e_rascunhar(db)
            for pid in r["rascunhos"]:
                tarefas.add_task(fluxo.gerar, pid)
            texto = f"{r['novos']} notícia(s) nova(s) em {r['fontes']} fonte(s); {len(r['rascunhos'])} rascunho(s) sendo gerado(s)."
            if r["erros"]:
                texto += f" {len(r['erros'])} fonte(s) com erro."
            return voltar("/pauta", texto)
        if job == "publicar":
            r = fluxo.publicar_pendentes(db)
            return voltar("/", f"Publicados: {r['publicados'] or 'nenhum'}; erros: {r['erros'] or 'nenhum'}")
        if job == "metricas":
            r = fluxo.coletar_metricas(db)
            return voltar("/metricas", f"Métricas atualizadas em {r['atualizados']} de {r['posts']} post(s).")
        if job == "renovar-token":
            r = fluxo.renovar_token(db)
            return voltar("/ajustes", "Token renovado." if r["renovado"] else r["motivo"])
    except Exception as exc:
        log.exception("ação %s falhou", job)
        return voltar("/", f"{job}: {exc}", erro=True)
    raise HTTPException(404)


# ----- posts -----
@app.get("/posts", response_class=HTMLResponse)
def lista_posts(request: Request, status: str = "", db: Session = Depends(get_db)):
    q = db.query(Post)
    if status:
        q = q.filter(Post.status == status)
    posts = q.order_by(Post.id.desc()).limit(200).all()
    return render(request, "posts.html", posts=posts, filtro=status)


@app.get("/posts/novo", response_class=HTMLResponse)
def novo_post_form(request: Request, tema: str = "", nicho: str = "dev"):
    return render(request, "novo.html", formatos=FORMATOS, nichos=NICHOS, tema=tema, nicho=nicho)


@app.post("/posts/novo")
def novo_post(
    tarefas: BackgroundTasks,
    tema: str = Form(...),
    nicho: str = Form("dev"),
    formato: str = Form("carrossel"),
    db: Session = Depends(get_db),
):
    try:
        post = fluxo.criar_post(db, nicho, formato, tema)
    except fluxo.FluxoErro as exc:
        return voltar("/posts/novo", str(exc), erro=True)
    tarefas.add_task(fluxo.gerar, post.id)
    return voltar(f"/posts/{post.id}", "Gerando… a página atualiza sozinha.")


@app.get("/posts/{post_id}", response_class=HTMLResponse)
def detalhe_post(request: Request, post_id: int, db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    eventos = db.query(Evento).filter(Evento.post_id == post.id).order_by(Evento.id.desc()).limit(30).all()
    musicas = sorted(p.name for p in get_settings().musica_dir.glob("*") if p.suffix.lower() in (".mp3", ".m4a", ".wav"))
    if post.status == Status.APROVADO and post.agendado_para:
        sugestao = agenda.para_local(post.agendado_para)
    else:
        sugestao = agenda.para_local(agenda.proximo_horario_livre(db, ignorar_post=post.id))
    return render(
        request, "post.html", post=post, eventos=eventos, musicas=musicas,
        sugestao=sugestao.strftime("%Y-%m-%dT%H:%M"), url_local=storage.url_local,
    )


@app.get("/posts/{post_id}/status")
def status_post(post_id: int, db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    return {"status": post.status, "atualizado_em": post.atualizado_em.isoformat()}


@app.post("/posts/{post_id}/texto")
def salvar_texto(post_id: int, legenda: str = Form(""), hashtags: str = Form(""), db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    post.legenda = legenda.strip()
    post.hashtags = ia.normalizar_hashtags(hashtags.replace(",", " ").split())
    db.commit()
    fluxo.registrar(db, post, "legenda", "texto editado no painel")
    return voltar(f"/posts/{post_id}", "Texto salvo.")


@app.post("/posts/{post_id}/slides")
async def salvar_slides(post_id: int, request: Request, tarefas: BackgroundTasks, db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    form = await request.form()
    slides = []
    i = 0
    while f"titulo_{i}" in form:
        if not form.get(f"remover_{i}"):
            slides.append(
                {
                    "titulo": str(form.get(f"titulo_{i}", "")).strip(),
                    "texto": str(form.get(f"texto_{i}", "")).strip(),
                    "codigo": str(form.get(f"codigo_{i}", "")).rstrip(),
                    "linguagem": str(form.get(f"linguagem_{i}", "")).strip(),
                }
            )
        i += 1
    if str(form.get("novo_titulo", "")).strip():
        slides.append({"titulo": str(form["novo_titulo"]).strip(), "texto": str(form.get("novo_texto", "")).strip(), "codigo": "", "linguagem": ""})
    if not slides:
        return voltar(f"/posts/{post_id}", "O post precisa de pelo menos um slide.", erro=True)
    post.slides = slides
    post.titulo = slides[0]["titulo"]
    db.commit()
    tarefas.add_task(_renderizar_em_segundo_plano, post.id)
    return voltar(f"/posts/{post_id}", "Slides salvos, renderizando de novo…")


def _renderizar_em_segundo_plano(post_id: int) -> None:
    with fluxo._trava_geracao:
        db = nova_sessao()
        try:
            post = db.get(Post, post_id)
            if post:
                fluxo.renderizar(db, post)
        finally:
            db.close()


@app.post("/posts/{post_id}/renderizar")
def rerender(post_id: int, tarefas: BackgroundTasks, db: Session = Depends(get_db)):
    post_ou_404(db, post_id)
    tarefas.add_task(_renderizar_em_segundo_plano, post_id)
    return voltar(f"/posts/{post_id}", "Renderizando de novo…")


@app.post("/posts/{post_id}/regerar")
def regerar(post_id: int, tarefas: BackgroundTasks, db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    if post.status in (Status.PUBLICADO, Status.PUBLICANDO):
        return voltar(f"/posts/{post_id}", "Post já publicado.", erro=True)
    post.status = Status.GERANDO
    db.commit()
    tarefas.add_task(fluxo.gerar, post_id)
    return voltar(f"/posts/{post_id}", "Gerando de novo…")


@app.post("/posts/{post_id}/nova-legenda")
def nova_legenda(post_id: int, db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    try:
        fluxo.gerar_nova_legenda(db, post)
    except ia.IAErro as exc:
        return voltar(f"/posts/{post_id}", str(exc), erro=True)
    return voltar(f"/posts/{post_id}", "Nova legenda gerada.")


@app.post("/posts/{post_id}/aprovar")
def aprovar(post_id: int, quando: str = Form(""), db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    try:
        data = agenda.de_local(datetime.fromisoformat(quando)) if quando else None
        fluxo.aprovar(db, post, data)
    except (fluxo.FluxoErro, ValueError) as exc:
        return voltar(f"/posts/{post_id}", str(exc), erro=True)
    return voltar(f"/posts/{post_id}", f"Aprovado para {agenda.formatar(post.agendado_para)}.")


@app.post("/posts/{post_id}/publicar-agora")
def publicar_agora(post_id: int, db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    try:
        fluxo.publicar_agora(db, post)
    except fluxo.FluxoErro as exc:
        return voltar(f"/posts/{post_id}", str(exc), erro=True)
    if post.status == Status.PUBLICADO:
        return voltar(f"/posts/{post_id}", "Publicado!")
    return voltar(f"/posts/{post_id}", post.erro or "Falhou.", erro=True)


@app.post("/posts/{post_id}/{acao}")
def mudar_status(post_id: int, acao: str, db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    try:
        if acao == "descartar":
            fluxo.descartar(db, post)
        elif acao == "rascunho":
            fluxo.voltar_para_rascunho(db, post)
        elif acao == "notificar":
            fluxo.notificar_rascunho(db, post)
            return voltar(f"/posts/{post_id}", "Prévia enviada." if whatsapp.configurado() else "WhatsApp desligado: veja o log.")
        else:
            raise HTTPException(404)
    except fluxo.FluxoErro as exc:
        return voltar(f"/posts/{post_id}", str(exc), erro=True)
    return voltar(f"/posts/{post_id}", "Feito.")


@app.post("/posts/{post_id}/midia/fundo")
async def enviar_fundo(
    post_id: int,
    tarefas: BackgroundTasks,
    arquivo: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    post = post_ou_404(db, post_id)
    nome = (arquivo.filename or "").lower()
    ext = Path(nome).suffix
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        campo, chave = "fundo_imagem", f"posts/{post.id}/fundo-imagem{ext}"
    elif ext in (".mp4", ".mov", ".webm"):
        if post.formato != "reels":
            return voltar(f"/posts/{post_id}", "Vídeo de fundo só vale para Reels.", erro=True)
        campo, chave = "fundo_video", f"posts/{post.id}/fundo-video{ext}"
    else:
        return voltar(f"/posts/{post_id}", "Envie JPG/PNG/WEBP (imagem) ou MP4/MOV/WEBM (vídeo).", erro=True)
    destino = storage.caminho_local(chave)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(await arquivo.read())
    setattr(post, campo, chave)
    db.commit()
    tarefas.add_task(_renderizar_em_segundo_plano, post.id)
    return voltar(f"/posts/{post_id}", "Fundo enviado, renderizando…")


@app.post("/posts/{post_id}/midia/remover-fundo")
def remover_fundo(post_id: int, tarefas: BackgroundTasks, db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    for campo in ("fundo_imagem", "fundo_video"):
        chave = getattr(post, campo)
        if chave:
            storage.caminho_local(chave).unlink(missing_ok=True)
            setattr(post, campo, None)
    db.commit()
    tarefas.add_task(_renderizar_em_segundo_plano, post.id)
    return voltar(f"/posts/{post_id}", "Fundo removido, renderizando…")


@app.post("/posts/{post_id}/midia/musica")
def escolher_musica(post_id: int, tarefas: BackgroundTasks, musica: str = Form(""), db: Session = Depends(get_db)):
    post = post_ou_404(db, post_id)
    musica = Path(musica).name  # evita ../
    post.musica = musica or None
    db.commit()
    tarefas.add_task(_renderizar_em_segundo_plano, post.id)
    return voltar(f"/posts/{post_id}", "Música definida, renderizando…")


# ----- pauta, ideias, fontes -----
@app.get("/pauta", response_class=HTMLResponse)
def pauta(request: Request, usados: bool = False, db: Session = Depends(get_db)):
    q = db.query(Item)
    if not usados:
        q = q.filter(Item.usado.is_(False))
    itens = q.order_by(Item.score.desc(), Item.publicado_em.desc()).limit(150).all()
    return render(request, "pauta.html", itens=itens, usados=usados, formatos=FORMATOS)


@app.post("/pauta/{item_id}/post")
def pauta_para_post(item_id: int, tarefas: BackgroundTasks, formato: str = Form("carrossel"), db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    if item is None:
        raise HTTPException(404)
    post = fluxo.criar_post(db, item.fonte.nicho, formato, item.titulo, origem="item", item=item)
    tarefas.add_task(fluxo.gerar, post.id)
    return voltar(f"/posts/{post.id}", "Gerando a partir da notícia…")


@app.post("/pauta/{item_id}/ignorar")
def pauta_ignorar(item_id: int, db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    if item:
        item.usado = True
        db.commit()
    return voltar("/pauta")


@app.get("/ideias", response_class=HTMLResponse)
def ideias(request: Request, db: Session = Depends(get_db)):
    lista = db.query(Ideia).order_by(Ideia.usada, Ideia.id.desc()).limit(200).all()
    return render(request, "ideias.html", ideias=lista, nichos=NICHOS, formatos=FORMATOS)


@app.post("/ideias")
def nova_ideia(texto: str = Form(...), nicho: str = Form("dev"), db: Session = Depends(get_db)):
    if nicho not in NICHOS:
        nicho = "dev"
    db.add(Ideia(texto=texto.strip(), nicho=nicho))
    db.commit()
    return voltar("/ideias", "Ideia guardada.")


@app.post("/ideias/{ideia_id}/post")
def ideia_para_post(ideia_id: int, tarefas: BackgroundTasks, formato: str = Form("carrossel"), db: Session = Depends(get_db)):
    ideia = db.get(Ideia, ideia_id)
    if ideia is None:
        raise HTTPException(404)
    post = fluxo.criar_post(db, ideia.nicho, formato, ideia.texto, origem="ideia", ideia=ideia)
    tarefas.add_task(fluxo.gerar, post.id)
    return voltar(f"/posts/{post.id}", "Gerando a partir da ideia…")


@app.post("/ideias/{ideia_id}/apagar")
def apagar_ideia(ideia_id: int, db: Session = Depends(get_db)):
    ideia = db.get(Ideia, ideia_id)
    if ideia:
        db.delete(ideia)
        db.commit()
    return voltar("/ideias")


@app.get("/fontes", response_class=HTMLResponse)
def fontes(request: Request, db: Session = Depends(get_db)):
    lista = db.query(Fonte).order_by(Fonte.nicho, Fonte.nome).all()
    return render(request, "fontes.html", fontes=lista, nichos=NICHOS)


@app.post("/fontes")
def nova_fonte(
    nome: str = Form(...), tipo: str = Form("rss"), alvo: str = Form(...), nicho: str = Form("games"),
    db: Session = Depends(get_db),
):
    if tipo not in ("rss", "steam"):
        return voltar("/fontes", "Tipo inválido.", erro=True)
    if tipo == "steam" and not alvo.strip().isdigit():
        return voltar("/fontes", "Para a Steam, informe o número do app (ex.: 730 para CS2).", erro=True)
    db.add(Fonte(nome=nome.strip(), tipo=tipo, alvo=alvo.strip(), nicho=nicho if nicho in NICHOS else "games"))
    db.commit()
    return voltar("/fontes", "Fonte adicionada.")


@app.post("/fontes/{fonte_id}/{acao}")
def mudar_fonte(fonte_id: int, acao: str, db: Session = Depends(get_db)):
    fonte = db.get(Fonte, fonte_id)
    if fonte is None:
        raise HTTPException(404)
    if acao == "alternar":
        fonte.ativo = not fonte.ativo
    elif acao == "apagar":
        db.delete(fonte)
    else:
        raise HTTPException(404)
    db.commit()
    return voltar("/fontes")


# ----- métricas -----
@app.get("/metricas", response_class=HTMLResponse)
def metricas(request: Request, db: Session = Depends(get_db)):
    posts = db.query(Post).filter(Post.status == Status.PUBLICADO).order_by(Post.publicado_em.desc()).limit(200).all()
    com_dados = [p for p in posts if p.ultima_metrica]
    ranking = sorted(com_dados, key=lambda p: (p.ultima_metrica.alcance, p.ultima_metrica.engajamento), reverse=True)

    def agrupar(chave):
        grupos: dict[str, list] = {}
        for p in com_dados:
            grupos.setdefault(getattr(p, chave), []).append(p.ultima_metrica)
        return [
            {
                "nome": nome,
                "posts": len(ms),
                "alcance": round(sum(m.alcance for m in ms) / len(ms)),
                "engajamento": round(sum(m.engajamento for m in ms) / len(ms), 2),
                "salvos": round(sum(m.salvos for m in ms) / len(ms), 1),
            }
            for nome, ms in sorted(grupos.items())
        ]

    return render(
        request, "metricas.html", posts=posts, ranking=ranking[:20],
        por_formato=agrupar("formato"), por_nicho=agrupar("nicho"),
        total_metricas=db.query(Metrica).count(),
    )


# ----- ajustes -----
CHAVES_EDITAVEIS = ["horarios", "rascunhos_por_coleta", "score_minimo", "palavras_chave", "voz"]


@app.get("/ajustes", response_class=HTMLResponse)
def ajustes_form(request: Request, db: Session = Depends(get_db)):
    valores = {c: ajustes.obter(db, c) for c in CHAVES_EDITAVEIS}
    ig = cliente_padrao(db)
    try:
        limite = ig.limite_publicacao()
    except InstagramErro as exc:
        limite = {"erro": str(exc)}
    return render(
        request, "ajustes.html", valores=valores, limite=limite, simulado=ig.simulado,
        renovado_em=ajustes.obter(db, "ig_token_renovado_em"), integracoes=estado_integracoes(db),
    )


@app.post("/ajustes")
async def salvar_ajustes(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    for chave in CHAVES_EDITAVEIS:
        if chave in form:
            ajustes.definir(db, chave, str(form[chave]).replace("\r\n", "\n").strip())
    try:
        ajustes.horarios(db)
        int(ajustes.obter(db, "rascunhos_por_coleta"))
        float(ajustes.obter(db, "score_minimo"))
    except ValueError as exc:
        return voltar("/ajustes", f"Valor inválido: {exc}", erro=True)
    return voltar("/ajustes", "Ajustes salvos.")
