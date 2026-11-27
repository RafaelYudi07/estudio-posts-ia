# Arquitetura: automação de postagens no Instagram (dev + geek)

> **Como ficou na implementação (27/11/2026):** a lógica (coleta, IA, render, aprovação, publicação e
> métricas) mora num serviço Python/FastAPI testável; o n8n só dispara os jobs por cron (`/jobs/*`).
> Assim as regras ficam cobertas por testes e o n8n continua sendo o orquestrador. Detalhes no README.

Conta de conteúdo sobre programação e games (EA FC, CS2, GTA VI…). Uma automação
encontra os assuntos, rascunha o post, monta a imagem ou o vídeo e publica, **sempre
depois de uma aprovação humana pelo WhatsApp**. O sistema também entra no portfólio.

## 1. Visão geral

```mermaid
flowchart LR
  subgraph Fontes
    RSS[RSS de notícias de games]
    STEAM[Steam News API - CS2]
    IDEIAS[Banco de ideias manual - dev]
  end

  subgraph n8n
    COLETA[1. Coleta + deduplicação]
    IA[2. Rascunho com IA - Ollama/Gemini]
    RENDER[3. Render de mídia]
    APROV[4. Aprovação no WhatsApp]
    PUB[5. Publicação agendada]
    METRICAS[6. Coleta de métricas]
  end

  PG[(Postgres)]
  R2[(Storage público - Cloudflare R2)]
  WA[Evolution API]
  IG[Instagram Graph API]
  PAINEL[Painel web]

  RSS --> COLETA
  STEAM --> COLETA
  IDEIAS --> COLETA
  COLETA --> PG
  PG --> IA --> RENDER --> R2
  RENDER --> APROV --> WA
  WA -->|aprovar / editar / descartar| APROV
  APROV --> PUB --> IG
  IG --> METRICAS --> PG
  PG --- PAINEL
```

## 2. Pré-requisitos do lado do Instagram

| Item | Detalhe |
|---|---|
| Tipo de conta | **Profissional (Criador de conteúdo)**. Conta pessoal não publica pela API. Criador combina melhor com monetização. |
| App na Meta | Criar um app em developers.facebook.com usando o produto **"Instagram API with Instagram Login"**, que não exige Página do Facebook. |
| Permissões | `instagram_business_basic`, `instagram_business_content_publish` e, para métricas, `instagram_business_manage_insights`. |
| App Review | **Não é necessário** enquanto o app só publica na sua própria conta (você entra como admin/tester do app em modo de desenvolvimento). |
| Token | Token de longa duração (cerca de 60 dias). Um job no n8n renova o token toda semana e salva no Postgres. |
| Limite | A API tem um teto de posts por 24h, consultável em `GET /{ig-user-id}/content_publishing_limit`. Na prática 1 a 3 posts por dia ficam muito abaixo dele. |

> Os limites e requisitos da Meta mudam com frequência. Confira a documentação oficial
> do Content Publishing antes de implementar cada etapa.

## 3. Como a publicação funciona na API

A API **não recebe upload de arquivo**. Ela baixa a mídia de uma **URL pública**, e por isso
o storage público (R2) é obrigatório.

```
1. POST /{ig-user-id}/media           -> cria o "container" e devolve creation_id
     imagem:    image_url (JPEG), caption
     reels:     media_type=REELS, video_url (MP4), caption, share_to_feed=true
     carrossel: um container por item (is_carousel_item=true) e depois
                media_type=CAROUSEL, children=[ids], caption
2. GET  /{creation_id}?fields=status_code   -> repetir até FINISHED (vídeo leva alguns minutos)
3. POST /{ig-user-id}/media_publish   -> creation_id   => post publicado
```

## 4. Componentes

### 4.1 Coleta (n8n, cron a cada 2h)
- **Games:** RSS de sites de notícia de games e Steam News API
  (`ISteamNews/GetNewsForApp`, appid 730 = CS2) para patches e atualizações.
- **Dev:** tabela `ideias` alimentada manualmente (ou por uma mensagem no WhatsApp
  como `/ideia dica de git rebase`).
- Deduplicação por hash do link e do título. Uma pontuação simples decide o que vira rascunho
  (palavras-chave dos seus nichos, data recente).

### 4.2 Rascunho com IA
- Gera: **tipo de post** (carrossel, reels ou imagem), roteiro dos slides ou cenas, legenda,
  CTA e hashtags.
- Modelo: Ollama local (já roda no agente-whatsapp) para economizar, com Gemini como
  alternativa quando precisar de mais qualidade.
- O prompt fica versionado em arquivo, com a "voz" da conta e regras fixas: não inventar
  datas de lançamento, citar a fonte e marcar rumor como rumor (importante com GTA VI).

### 4.3 Render de mídia (serviço Python próprio)
Preferi **templates com a sua identidade visual** em vez de imagem gerada por IA: o resultado
fica consistente, você controla os direitos e o feed ganha cara de marca.

| Formato | Como é gerado |
|---|---|
| Carrossel / imagem | Template HTML+CSS renderizado com Playwright em PNG 1080×1350, convertido para JPEG |
| Reels curtos | FFmpeg: fundo ou gameplay próprio + texto animado + música livre de direitos, 1080×1920, MP4 H.264 |
| Post de código | Snippet com syntax highlight (Pygments/Shiki) dentro do template |

Exposto como uma API pequena (`POST /render`) que o n8n chama. O arquivo pronto vai
para o R2 e a URL volta para o fluxo.

### 4.4 Aprovação (Evolution API, que você já tem)
- O bot manda no seu WhatsApp a prévia (imagem ou vídeo) e a legenda.
- Respostas: `1` aprova e agenda, `2` pede outra versão da legenda, `3` descarta.
  Também dá para responder com um texto novo, que substitui a legenda.
- Sem aprovação, nada é publicado. Isso evita post errado, gafe e problema de direitos.

### 4.5 Publicação agendada
- Fila no Postgres (`status`: rascunho → aprovado → publicando → publicado/erro).
- O cron do n8n pega os aprovados nos horários definidos (ex.: 12h e 19h), executa o passo 3
  com retry e avisa no WhatsApp quando o post sai ou quando dá erro.

### 4.6 Métricas e painel
- Job diário puxa os insights de cada post (alcance, curtidas, salvamentos,
  compartilhamentos, visualizações de reels).
- Painel web (mesma base do painel FastAPI dos outros projetos): fila de posts, calendário,
  ranking dos melhores formatos e assuntos. É a parte que fica bonita no portfólio.

## 5. Modelo de dados (Postgres)

```sql
fontes      (id, tipo, url, ativo)
itens       (id, fonte_id, titulo, link, hash UNIQUE, publicado_em, score)
ideias      (id, texto, nicho, criado_em, usada)
posts       (id, origem_tipo, origem_id, formato, roteiro JSONB, legenda, hashtags,
             midia_urls TEXT[], status, agendado_para, ig_media_id, erro, criado_em)
metricas    (post_id, coletado_em, alcance, curtidas, comentarios, salvos,
             compartilhamentos, views)
config      (chave, valor)   -- token IG, horários, voz da conta
```

## 6. Infra

Tudo no mesmo `docker-compose` que você já usa:

| Serviço | Status |
|---|---|
| n8n, Postgres, Ollama, Evolution API | já existem |
| `render` (Python + Playwright + FFmpeg) | **novo** |
| `painel` | **novo** (ou extensão do painel atual) |
| Cloudflare R2 | **novo**, externo (bucket público, a faixa gratuita sobra para este volume) |

A API do Instagram só precisa alcançar o R2. O seu servidor não precisa ficar exposto
na internet.

## 7. Direitos autorais e monetização (pontos que afetam a arquitetura)

- **Clipes de trailer e música oficial** (Rockstar, EA, Valve) geram bloqueio de áudio e
  derrubam o alcance. Use **gameplay gravado por você**, música da biblioteca livre e
  imagem oficial só como referência pequena, com crédito.
- Os programas de monetização da Meta priorizam **conteúdo original**. Repostar notícia
  pura rende pouco, então o rascunho da IA deve sempre trazer **opinião, dica ou análise**.
- Fontes de receita realistas no começo: afiliados (periféricos, cursos), publi com
  marcas de games/tech e, mais adiante, assinaturas e bônus da plataforma (a elegibilidade
  depende de número de seguidores e muda com o tempo).

## 8. Fases

| Fase | Entrega | Resultado |
|---|---|---|
| **0** | Conta Criador + app Meta + token + 1 post publicado via `curl` | Prova de que a API funciona |
| **1** | Serviço `render` com 2 templates de carrossel + upload no R2 | Mídia gerada automaticamente |
| **2** | Fluxo n8n: ideia manual → IA → render → aprovação no WhatsApp → publicação | MVP completo, já dá para postar todo dia |
| **3** | Coleta automática (RSS + Steam) e deduplicação | Pauta automática de games |
| **4** | Reels com FFmpeg | Formato com mais alcance |
| **5** | Métricas + painel + README com prints | Projeto pronto para o portfólio |
