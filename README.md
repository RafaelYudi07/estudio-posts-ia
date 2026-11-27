# Estúdio de Posts IA: posts de dev e games no piloto automático (com aprovação humana)

Sistema que monta e publica posts no Instagram sobre programação e games (EA FC, CS2, GTA VI…).
Ele **coleta notícias**, uma **IA local escreve** o roteiro e a legenda, um **render próprio desenha**
o carrossel ou o Reels com a identidade visual da conta e, **depois que você aprova** (pelo painel ou pelo
WhatsApp), o post sai no horário agendado pela API oficial do Instagram. As métricas voltam para o painel.

<p align="center">
  <img src="docs/exemplo-capa-games.jpg" width="300" alt="Capa de carrossel de games">
  <img src="docs/exemplo-slide-dev.jpg" width="300" alt="Slide de dev com código">
</p>

![Painel](docs/painel-inicio.png)

## Como funciona

```
 RSS / Steam News ──► coleta + pontuação ──► pauta
 ideia no painel ou no WhatsApp ───────────────┤
                                               ▼
                       Ollama (qwen2.5:7b, local) escreve slides + legenda (JSON validado)
                                               ▼
                       Chromium renderiza os slides (HTML/CSS) · FFmpeg monta o Reels
                                               ▼
                       prévia no WhatsApp / painel ──► você aprova (ou edita, ou descarta)
                                               ▼
                       fila com horários ──► Instagram Graph API ──► métricas diárias
```

| Peça | Tecnologia |
|---|---|
| API, painel e regras | Python 3.12, FastAPI, SQLAlchemy, Jinja |
| Banco | PostgreSQL 16 |
| IA | Ollama + Qwen 2.5 7B, com saída estruturada (JSON schema) e validação Pydantic |
| Imagens | Templates HTML/CSS renderizados com Playwright (Chromium), JPEG 1080×1350 |
| Vídeo | FFmpeg: transições entre cenas ou texto sobre gameplay, H.264/AAC 1080×1920 |
| Agendamento | n8n (cron que chama os endpoints `/jobs/*`) |
| Aprovação | Evolution API (WhatsApp) com comandos `1 12`, `2 12`, `legenda 12: …` |
| Mídia pública | Cloudflare R2 (compatível com S3) |

## Decisões que valem destacar

- **Humano no meio, sempre.** Nada é publicado sem aprovação. Com um modelo de 7B rodando local,
  isso é o que separa "automação" de "conta que posta besteira".
- **Modelo pequeno, saída robusta.** O JSON tem schema, a validação rejeita legenda feita só de hashtags
  e pede outra tentativa, move para o campo certo o código que o modelo escreve no meio do texto, garante
  a capa e respeita o número pedido no tema ("3 truques" vira 3 slides).
- **Template em vez de imagem gerada por IA.** O feed fica consistente, sem problema de direitos, e cada
  nicho tem a sua cor (verde para dev, roxo para games).
- **Modo simulação.** Sem token do Instagram, o fluxo inteiro roda (até a "publicação", que só vai para o
  log). Deu para construir e testar tudo antes de a conta existir.
- **Publicação segura.** A reserva `aprovado → publicando` é atômica (dois jobs não publicam o mesmo post),
  há 3 tentativas com intervalo de 15 min, o limite diário da API é checado antes e posts que ficaram presos
  num reinício voltam para um estado que pede conferência.

## Rodando

Requisitos: Docker e [Ollama](https://ollama.com) com `ollama pull qwen2.5:7b`.

```bash
cp .env.example .env          # troque API_TOKEN e DB_SENHA
docker compose up -d --build
open http://localhost:8090
./n8n/importar.sh             # importa o agendador no n8n local (desativado)
```

Testes (55 rodam em qualquer lugar; os 3 de render real precisam do Chromium e do FFmpeg da imagem Docker):

```bash
docker compose run --rm --no-deps -e DATABASE_URL=sqlite:////tmp/t.db --entrypoint "" app python -m pytest -q
```

## Quando a conta existir (Fase 0)

1. **Conta profissional:** no app do Instagram, Configurações → Tipo de conta → **Criador de conteúdo**.
2. **App na Meta:** em developers.facebook.com crie um app, adicione o produto
   **Instagram → API setup with Instagram login** e, em *Roles*, coloque a nova conta como **Instagram Tester**
   (aceite o convite no app do Instagram). Enquanto o app só publica na sua própria conta, **não precisa de App Review**.
3. **Token:** na mesma tela, gere o token da conta com as permissões `instagram_business_basic`,
   `instagram_business_content_publish` e `instagram_business_manage_insights`. Copie também o **ID da conta**.
   Cole os dois em `IG_ACCESS_TOKEN` e `IG_USER_ID` no `.env`.
4. **Mídia pública:** crie um bucket no Cloudflare R2, ative o acesso público (r2.dev ou domínio próprio), gere uma
   chave de API e preencha `STORAGE=s3` e as variáveis `S3_*`. Sem isso o Instagram não consegue baixar as imagens.
5. `docker compose up -d` e confira em **Ajustes** se o Instagram aparece verde com o @ da conta.
6. Aprove um post e clique em **Publicar agora**. Depois disso, ative o fluxo no n8n.

O token dura ~60 dias e o job semanal `/jobs/renovar-token` o renova sozinho.

## WhatsApp (opcional)

Use uma **instância própria** na Evolution API (não a do agente de recrutadores, que tem outro webhook).
Preencha `EVOLUTION_*` e `WHATSAPP_ADMIN` (seu número) no `.env` e aponte o webhook da instância:

```bash
curl -X POST http://localhost:8080/webhook/set/INSTANCIA -H "apikey: SUA_CHAVE" -H "Content-Type: application/json" \
  -d '{"webhook":{"enabled":true,"url":"http://host.docker.internal:8090/webhook/whatsapp?token=SEU_API_TOKEN","events":["MESSAGES_UPSERT"]}}'
```

Comandos: `1 12` aprova · `2 12` outra legenda · `3 12` descarta · `legenda 12: texto` ·
`/ideia games texto` · `/post dev carrossel tema` · `status`. Só o número em `WHATSAPP_ADMIN` é atendido.

## Direitos autorais

Use **gameplay gravado por você** como fundo dos Reels e música livre de direitos (`assets/musica`).
Trailer e trilha oficial costumam ter o áudio silenciado e tiram o post da distribuição. Notícias
saem sempre com crédito da fonte e com opinião ou análise, nunca como cópia.

## Estrutura

```
app/
  main.py        rotas do painel, jobs e webhook
  fluxo.py       ciclo de vida do post (gerar, renderizar, aprovar, publicar, medir)
  ia.py          prompt, schema e validação do rascunho
  coleta.py      RSS + Steam News, deduplicação e pontuação
  instagram.py   cliente da Graph API (com simulação)
  whatsapp.py    Evolution API e comandos
  render/        template HTML dos slides, Chromium e FFmpeg
n8n/             agendador (cron → /jobs/*)
prompts/voz.md   voz da conta (editável no painel)
tests/           58 testes (pytest + respx)
```
