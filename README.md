# youtube-scheduled-uploader

Sobe vídeos pro YouTube **e já deixa agendados** direto da linha de comando, usando a YouTube Data API v3 — sem abrir o YouTube Studio.

Você aponta um arquivo de vídeo + um JSON de metadados (título, descrição, tags, thumbnail, data de publicação) e a ferramenta:

- sobe o vídeo com **upload resumível** (se a rede cair no meio, retoma do byte certo — não recomeça do zero);
- aplica a **thumbnail**;
- agenda a publicação com `publishAt` (o vídeo sobe como privado e o YouTube publica sozinho no horário marcado).

É um único script Python (`yt_upload.py`), com uma única dependência (`requests`).

> **Escopo mínimo, por desenho:** a ferramenta pede só a permissão `youtube.upload`. Ela **sobe** vídeos e thumbnails — mas **não lê, não edita e não deleta** vídeos do canal. Se o token vazar, o dano possível é alguém subir um vídeo, não apagar o canal.

---

## Pré-requisitos

- **Python 3.10+**
- Uma **conta Google dona de um canal** no YouTube
- Instalar a dependência:

```bash
pip install -r requirements.txt
```

---

## Passo a passo (uma vez só)

### 1. Criar o projeto no Google Cloud

1. Acesse [console.cloud.google.com](https://console.cloud.google.com) logado com a **conta dona do canal**.
2. Crie um projeto novo (nome qualquer, ex.: `meu-uploader`). Não precisa de organização nem de faturamento.

### 2. Ativar a YouTube Data API v3

1. No projeto, vá em **APIs e serviços → Biblioteca**.
2. Procure **YouTube Data API v3** e clique em **Ativar**.

### 3. Configurar a tela de consentimento

1. Vá em **APIs e serviços → Tela de consentimento OAuth** (nas versões novas do console: **Google Auth Platform → Branding/Audience**).
2. Tipo de usuário: **External**.
3. Preencha nome do app (ex.: `Meu Uploader`), seu e-mail de suporte e e-mail de contato do desenvolvedor.

### 4. PUBLICAR o app (In production) — NÃO PULE ESTE PASSO

> ⚠️⚠️⚠️ **ATENÇÃO — A PEGADINHA DOS 7 DIAS** ⚠️⚠️⚠️
>
> Enquanto o app estiver em modo **Testing**, todo refresh token emitido **EXPIRA EM 7 DIAS**. Na prática: a autenticação funciona por uma semana e depois para de funcionar sozinha, e você tem que autenticar de novo.
>
> **Antes de rodar o `auth`, publique o app:** na página da tela de consentimento (Audience), clique em **Publish app** / **Publicar app** até o status virar **In production**.
>
> Não precisa de verificação formal do Google pra isso: a verificação só é exigida pra apps públicos com muitos usuários. Como o app é só seu, pode aparecer um aviso de "app não verificado" na hora de autorizar — é só avançar e consentir.

### 5. Criar a credencial OAuth Desktop

1. Vá em **APIs e serviços → Credenciais → Criar credenciais → ID do cliente OAuth**.
2. Tipo de aplicativo: **App para computador (Desktop app)**.
3. Crie e clique em **Baixar JSON**.
4. Salve o arquivo baixado como:

```
~/.config/youtube-scheduled-uploader/credentials.json
```

> 🔒 Esse arquivo é um **segredo**. Nunca commite ele (o `.gitignore` deste repo já bloqueia `credentials.json`, `client_secret*.json` e `token.json`). O formato esperado é o do arquivo baixado — veja `credentials.example.json` pra referência.

### 6. Autenticar (uma única vez)

```bash
python3 yt_upload.py auth
```

O comando mostra uma URL. Abra no navegador (logado na conta dona do canal), autorize, e **cole de volta a URL inteira** pra onde o navegador tentar te mandar (a página local não vai carregar — é esperado; o que importa é o código na URL). A ferramenta troca o código pelo token e salva em:

```
~/.config/youtube-scheduled-uploader/token.json
```

— fora do repositório, com permissão restrita. Pronto: você não precisa autenticar de novo, salvo se revogar o acesso nas configurações da sua conta Google.

---

## Uso

### Preparar os metadados

Copie `metadata.example.json` e ajuste. Campos:

| Campo | Obrigatório | O que é |
|---|---|---|
| `title` | sim | Título (máx. 100 caracteres) |
| `description` | não | Descrição (máx. 5.000 caracteres) |
| `tags` | não | Lista de tags (máx. 500 caracteres no total) |
| `expected_tags` | não | Guarda opcional: se o nº de tags diferir deste valor, a ferramenta avisa (e recusa no modo `--live`, salvo `--force`) |
| `thumbnail` | não | Caminho da imagem (relativo ao JSON ou absoluto) |
| `publish_at` | não | Data/hora de publicação em ISO 8601 **com fuso**, ex.: `2027-01-15T18:00:00-03:00`. Se presente, o vídeo sobe privado e publica sozinho nesse horário |
| `privacy` | não | `private` (padrão), `unlisted` ou `public` — ignorado se houver `publish_at` (agendado é sempre privado até a hora) |
| `category_id` | não | Categoria do YouTube (padrão: `22`) |
| `language` | não | Idioma do vídeo/áudio, ex.: `pt-BR` |
| `made_for_kids` | não | Padrão: `false` |
| `contains_synthetic_media` | não | Marque `true` se o vídeo tem conteúdo sintético/alterado (narração por TTS, cenas geradas etc.) |

> A API do YouTube **rejeita** os caracteres `<` e `>` em título, descrição e tags (erro `invalidDescription`). A ferramenta remove esses caracteres automaticamente e avisa.

### Conferir antes (dry-run — sem rede)

```bash
python3 yt_upload.py upload video.mp4 --metadata metadata.json
```

Mostra exatamente o que seria enviado: arquivo, tamanho, thumbnail e o corpo completo da requisição. **Sem `--live`, nada sai da sua máquina.**

### Subir de verdade

```bash
python3 yt_upload.py upload video.mp4 --metadata metadata.json --live
```

Saída esperada:

```
[LIVE] Upload OK: https://youtu.be/<id> (privacy=private, publishAt=2027-01-15T18:00:00-03:00)
[LIVE] Thumbnail aplicada.
```

---

## Quota

- Cada upload consome **1 chamada** do bucket dedicado *Video Uploads*: **100 uploads/dia** por projeto.
- A thumbnail consome **50 unidades** do pool compartilhado de **10.000 unidades/dia**.
- Não há custo em dinheiro: a API não tem tier pago. Auditoria do Google só é necessária pra pedir quota **acima** desses limites.

## De onde veio

Esta ferramenta nasceu do pipeline de um canal automatizado, em que cada vídeo fechava com um "pacote de lançamento" em Markdown (roteiro, thumbnail e metadados juntos) que um script convertia pra JSON antes de subir. O formato do pacote não importa: **a CLI só precisa do arquivo de vídeo + o JSON de metadados** — gere o JSON do jeito que fizer sentido no seu fluxo.

## Licença

MIT — veja [LICENSE](LICENSE).

---

## English summary

Command-line tool to upload **and schedule** YouTube videos via the YouTube Data API v3. Input: a video file + a metadata JSON (title, description, tags, thumbnail, `publish_at`). Features: one-time OAuth Desktop auth with PKCE (refresh token stored outside the repo), resumable chunked uploads that survive network drops, thumbnail upload, and scheduling via `publishAt` (video uploads as private and goes public automatically at the scheduled time). Upload-only scope by design: the tool cannot read, edit, or delete videos. **Important:** publish your Google Cloud OAuth app to *In production* before authenticating — in *Testing* mode, refresh tokens expire after 7 days. Dry-run by default; `--live` performs the real upload. MIT license.
