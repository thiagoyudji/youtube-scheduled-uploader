#!/usr/bin/env python3
"""
yt_upload.py — Upload e agendamento de vídeos no YouTube via YouTube Data API v3.

Ferramenta de linha de comando, sem dependências além de `requests`:

  1. `auth`   — autenticação OAuth 2.0 (fluxo Desktop, uma única vez).
                Gera a URL de autorização com PKCE, você autoriza no navegador
                e cola de volta a URL de retorno; o refresh token fica salvo
                FORA do repositório, em ~/.config/youtube-scheduled-uploader/.

  2. `upload` — sobe um vídeo a partir de um arquivo + um JSON de metadados.
                Upload resumível em chunks de 8 MiB (retoma do byte certo após
                queda de rede), thumbnail opcional e agendamento via
                `status.publishAt` (o vídeo sobe privado e o YouTube publica
                sozinho no horário). Dry-run é o padrão: sem `--live`, nenhuma
                chamada de rede é feita.

Exemplos:
  python3 yt_upload.py auth
  python3 yt_upload.py upload video.mp4 --metadata metadata.json
  python3 yt_upload.py upload video.mp4 --metadata metadata.json --live

O escopo pedido é apenas `youtube.upload` (menor privilégio): a ferramenta
sobe vídeos e thumbnails, mas NÃO lê, edita nem deleta vídeos do canal.
"""

import argparse
import base64
import hashlib
import json
import secrets
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

APP_NAME = "youtube-scheduled-uploader"
CONFIG_DIR = Path.home() / ".config" / APP_NAME
DEFAULT_CREDENTIALS = CONFIG_DIR / "credentials.json"
DEFAULT_TOKEN = CONFIG_DIR / "token.json"

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"

CHUNK = 8 * 1024 * 1024  # 8 MiB
# A troca do código OAuth usa timeout LONGO de propósito: com timeout curto,
# uma rede lenta pode queimar o código de uso único antes da resposta chegar.
TOKEN_EXCHANGE_TIMEOUT = 180

DEFAULT_CATEGORY_ID = "22"  # People & Blogs (padrão do YouTube)


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------

def die(msg: str, code: int = 2) -> "SystemExit":
    print(f"ERRO: {msg}", file=sys.stderr)
    raise SystemExit(code)


def warn(msg: str) -> None:
    print(f"[aviso] {msg}", file=sys.stderr)


def sanitize(text: str, field: str) -> str:
    """A API rejeita '<' e '>' em título/descrição/tags (invalidDescription)."""
    if "<" in text or ">" in text:
        warn(f"{field}: caracteres '<'/'>' removidos (a API os rejeita).")
        text = text.replace("<", "").replace(">", "")
    return text


# --------------------------------------------------------------------------
# auth — OAuth 2.0 Desktop com PKCE, uma única vez
# --------------------------------------------------------------------------

def load_client_config(credentials_path: Path) -> dict:
    if not credentials_path.exists():
        die(f"Arquivo de credenciais não encontrado: {credentials_path}\n"
            f"Baixe o JSON da credencial OAuth (tipo Desktop) no Google Cloud "
            f"Console e salve-o nesse caminho. Veja o README, passo 5.")
    raw = json.loads(credentials_path.read_text(encoding="utf-8"))
    cfg = raw.get("installed") or raw.get("web")
    if not cfg or "client_id" not in cfg or "client_secret" not in cfg:
        die("JSON de credenciais inesperado: esperado o formato baixado do "
            "Google Cloud Console (chave 'installed' com client_id/client_secret).")
    return cfg


def cmd_auth(args: argparse.Namespace) -> int:
    import requests

    cfg = load_client_config(args.credentials)
    redirect_uri = (cfg.get("redirect_uris") or ["http://127.0.0.1"])[0]

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)

    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",   # pede refresh token
        "prompt": "consent",        # garante refresh token mesmo em re-auth
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    url = AUTH_URI + "?" + urllib.parse.urlencode(params)

    print("1) Abra esta URL no navegador, logado na conta DONA do canal:\n")
    print("   " + url + "\n")
    print("2) Autorize o acesso (escopo: apenas upload de vídeos).")
    print("   Se aparecer 'app não verificado', é o SEU app — avance e consinta.")
    print("3) O navegador vai tentar abrir uma página local que não carrega")
    print("   (isso é esperado). Copie a URL INTEIRA da barra de endereços")
    print("   e cole aqui. Também aceito só o código (parâmetro 'code=').\n")
    pasted = input("URL de retorno (ou código): ").strip()

    code = pasted
    if pasted.startswith("http") or "code=" in pasted:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query)
        if "error" in qs:
            die(f"O Google retornou um erro na autorização: {qs['error'][0]}")
        got_state = (qs.get("state") or [None])[0]
        if got_state is not None and got_state != state:
            die("O 'state' da URL colada não bate com o desta sessão. "
                "Recomece o comando auth e cole a URL gerada nesta execução.")
        code = (qs.get("code") or [""])[0]
    if not code:
        die("Não encontrei o código de autorização no texto colado.")

    # Troca do código pelo token — timeout longo (ver TOKEN_EXCHANGE_TIMEOUT).
    r = requests.post(cfg.get("token_uri", TOKEN_URI), data={
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "code": code,
        "code_verifier": verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }, timeout=TOKEN_EXCHANGE_TIMEOUT)
    if r.status_code != 200:
        die(f"A troca do código falhou (HTTP {r.status_code}): {r.text[:300]}")
    tok = r.json()
    if "refresh_token" not in tok:
        die("A resposta não trouxe refresh_token. Verifique se a tela de "
            "consentimento do app está PUBLICADA (In production) no Google "
            "Cloud — em modo Testing o token expira em 7 dias e o fluxo pode "
            "não emitir refresh token. Veja o README, passo 4.")

    args.token.parent.mkdir(parents=True, exist_ok=True)
    try:
        args.token.parent.chmod(0o700)
    except OSError:
        pass
    saved = {
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
        "token_uri": cfg.get("token_uri", TOKEN_URI),
        "client_id": cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "scopes": SCOPES,
    }
    args.token.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    try:
        args.token.chmod(0o600)
    except OSError:
        pass
    print(f"\n[OK] Autenticado. Token salvo em {args.token} (fora do repo).")
    print("Você não precisa rodar 'auth' de novo, salvo se revogar o acesso.")
    return 0


# --------------------------------------------------------------------------
# upload — metadados, validações, dry-run e upload resumível
# --------------------------------------------------------------------------

def load_metadata(path: Path) -> dict:
    if not path.exists():
        die(f"Arquivo de metadados não encontrado: {path}")
    meta = json.loads(path.read_text(encoding="utf-8"))
    if not meta.get("title"):
        die("Metadados sem 'title' (obrigatório).")
    return meta


def validate_and_sanitize(meta: dict, live: bool, force: bool = False) -> list:
    """Aplica as guardas e devolve a lista de avisos gerados."""
    notes = []
    meta["title"] = sanitize(str(meta["title"]), "título")
    meta["description"] = sanitize(str(meta.get("description", "")), "descrição")
    meta["tags"] = [sanitize(str(t), "tag") for t in meta.get("tags", [])]

    if len(meta["title"]) > 100:
        notes.append(f"título tem {len(meta['title'])} caracteres (máx. 100 na API).")
    if len(meta["description"]) > 5000:
        notes.append(f"descrição tem {len(meta['description'])} caracteres (máx. 5.000 na API).")
    tags_total = sum(len(t) for t in meta["tags"]) + max(0, len(meta["tags"]) - 1)
    if tags_total > 500:
        notes.append(f"tags somam {tags_total} caracteres (máx. 500 na API).")
    if not meta["tags"]:
        notes.append("nenhuma tag informada.")

    expected = meta.get("expected_tags")
    if expected is not None and len(meta["tags"]) != int(expected):
        msg = (f"quantidade de tags ({len(meta['tags'])}) difere do esperado "
               f"('expected_tags' = {expected}).")
        if live and not force:
            die(msg + " Corrija os metadados ou rode com --force.")
        notes.append(msg)

    publish_at = meta.get("publish_at")
    if publish_at:
        try:
            when = datetime.fromisoformat(publish_at)
        except ValueError:
            die(f"'publish_at' inválido (esperado ISO 8601 com offset): {publish_at}")
        if when.tzinfo is None:
            die("'publish_at' precisa de offset de fuso, ex.: 2027-01-15T18:00:00-03:00")
        if when <= datetime.now(timezone.utc):
            msg = f"'publish_at' está no passado ({publish_at}): o YouTube publicaria o vídeo imediatamente."
            if live:
                die(msg)
            notes.append(msg)
    return notes


def build_insert_body(meta: dict) -> dict:
    publish_at = meta.get("publish_at")
    status = {
        "selfDeclaredMadeForKids": bool(meta.get("made_for_kids", False)),
        "embeddable": True,
        "license": "youtube",
    }
    if "contains_synthetic_media" in meta:
        # Declaração de conteúdo sintético/alterado, quando aplicável.
        status["containsSyntheticMedia"] = bool(meta["contains_synthetic_media"])
    if publish_at:
        # publishAt EXIGE privacyStatus=private e vídeo nunca publicado.
        status["privacyStatus"] = "private"
        status["publishAt"] = publish_at
    else:
        status["privacyStatus"] = meta.get("privacy", "private")
    snippet = {
        "title": meta["title"],
        "description": meta.get("description", ""),
        "tags": meta.get("tags", []),
        "categoryId": str(meta.get("category_id", DEFAULT_CATEGORY_ID)),
    }
    if meta.get("language"):
        snippet["defaultLanguage"] = meta["language"]
        snippet["defaultAudioLanguage"] = meta["language"]
    return {
        "snippet": snippet,
        "status": status,
        # Desde nov/2026, omitir este campo NÃO declara ausência de publi:
        # é preciso mandar false explicitamente.
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }


def refresh_access_token(token_path: Path) -> str:
    import requests

    if not token_path.exists():
        die(f"Token não encontrado: {token_path}\nRode primeiro: "
            f"python3 yt_upload.py auth")
    tok = json.loads(token_path.read_text(encoding="utf-8"))
    r = requests.post(tok.get("token_uri", TOKEN_URI), data={
        "client_id": tok["client_id"],
        "client_secret": tok["client_secret"],
        "refresh_token": tok["refresh_token"],
        "grant_type": "refresh_token",
    }, timeout=60)
    if r.status_code != 200:
        die(f"O refresh do token falhou (HTTP {r.status_code}): {r.text[:300]}\n"
            "Se o erro for 'invalid_grant', rode 'auth' novamente — e confira "
            "se o app está PUBLICADO (In production): em modo Testing o "
            "refresh token expira em 7 dias.")
    return r.json()["access_token"]


def resumable_upload(session, headers: dict, body: dict, video_file: Path) -> str:
    """Sobe o arquivo em chunks de 8 MiB; em falha, consulta o offset
    confirmado pelo servidor e retoma dele (nunca do zero)."""
    total = video_file.stat().st_size
    r = session.post(UPLOAD_URL,
                     params={"uploadType": "resumable",
                             "part": "snippet,status,paidProductPlacementDetails"},
                     headers={**headers,
                              "Content-Type": "application/json; charset=UTF-8",
                              "X-Upload-Content-Type": "video/mp4",
                              "X-Upload-Content-Length": str(total)},
                     json=body, timeout=60)
    r.raise_for_status()
    loc = r.headers["Location"]

    offset = 0
    with video_file.open("rb") as fh:
        while offset < total:
            fh.seek(offset)
            chunk = fh.read(min(CHUNK, total - offset))
            end = offset + len(chunk) - 1
            try:
                r2 = session.put(loc, data=chunk, headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end}/{total}",
                }, timeout=300)
            except Exception:
                r2 = None  # rede caiu: cai pra consulta de offset abaixo
            if r2 is not None and r2.status_code in (200, 201):
                return r2.json()["id"]
            if r2 is not None and r2.status_code == 308:
                rng = r2.headers.get("Range", "")
                offset = int(rng.split("-")[1]) + 1 if rng.startswith("bytes=") else end + 1
                continue
            # Erro ou exceção: pergunta ao servidor onde ele parou.
            rq = session.put(loc, data=b"", headers={
                "Content-Length": "0",
                "Content-Range": f"bytes */{total}",
            }, timeout=120)
            if rq.status_code in (200, 201):
                return rq.json()["id"]
            if rq.status_code == 308 and rq.headers.get("Range", "").startswith("bytes="):
                offset = int(rq.headers["Range"].split("-")[1]) + 1
                continue
            if r2 is not None:
                r2.raise_for_status()
            raise RuntimeError("Upload interrompido sem resposta do servidor.")
    raise RuntimeError("Upload terminou sem retornar o ID do vídeo.")


def cmd_upload(args: argparse.Namespace) -> int:
    video_file = args.video.resolve()
    if not video_file.exists():
        die(f"Arquivo de vídeo não encontrado: {video_file}")
    meta = load_metadata(args.metadata)
    notes = validate_and_sanitize(meta, live=args.live, force=args.force)
    body = build_insert_body(meta)

    thumb = None
    if meta.get("thumbnail"):
        thumb = (args.metadata.parent / meta["thumbnail"]).resolve() \
            if not Path(meta["thumbnail"]).is_absolute() else Path(meta["thumbnail"])
        if not thumb.exists():
            die(f"Thumbnail indicada nos metadados não existe: {thumb}")

    plan = {
        "video_file": str(video_file),
        "video_size_mb": round(video_file.stat().st_size / 1e6, 1),
        "thumbnail": str(thumb) if thumb else None,
        "insert_body": body,
        "quota_estimada": {
            "videos.insert": "1 chamada (bucket Video Uploads: 100 uploads/dia)",
            "thumbnails.set": "50 unidades (pool compartilhado: 10.000/dia)",
        },
    }
    for n in notes:
        warn(n)

    if not args.live:
        print("[DRY-RUN] Nenhuma chamada de rede seria feita. Plano:")
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        print("\nPra subir de verdade, rode o mesmo comando com --live.")
        return 0

    import requests

    access = refresh_access_token(args.token)
    headers = {"Authorization": f"Bearer {access}"}
    session = requests.Session()
    vid = resumable_upload(session, headers, body, video_file)
    status = body["status"]
    print(f"[LIVE] Upload OK: https://youtu.be/{vid} "
          f"(privacy={status['privacyStatus']}"
          + (f", publishAt={status['publishAt']}" if "publishAt" in status else "")
          + ")")
    if thumb is not None:
        r3 = session.post(THUMB_URL, params={"videoId": vid}, headers=headers,
                          data=thumb.read_bytes(), timeout=120)
        r3.raise_for_status()
        print("[LIVE] Thumbnail aplicada.")
    return 0


# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(
        prog="yt_upload.py",
        description="Upload e agendamento de vídeos no YouTube via API v3 "
                    "(OAuth Desktop, upload resumível, publishAt).")
    ap.add_argument("--credentials", type=Path, default=DEFAULT_CREDENTIALS,
                    help=f"JSON da credencial OAuth Desktop (padrão: {DEFAULT_CREDENTIALS})")
    ap.add_argument("--token", type=Path, default=DEFAULT_TOKEN,
                    help=f"Arquivo do token salvo pelo comando auth (padrão: {DEFAULT_TOKEN})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("auth", help="Autentica uma vez (OAuth Desktop com PKCE) "
                                "e salva o refresh token fora do repo.")

    up = sub.add_parser("upload", help="Sobe um vídeo (dry-run por padrão).")
    up.add_argument("video", type=Path, help="Arquivo de vídeo (ex.: video.mp4)")
    up.add_argument("--metadata", type=Path, required=True,
                    help="JSON de metadados (ver metadata.example.json)")
    up.add_argument("--live", action="store_true",
                    help="Sobe de verdade. Sem esta flag, é só dry-run.")
    up.add_argument("--force", action="store_true",
                    help="Ignora a guarda de 'expected_tags' no modo --live.")

    args = ap.parse_args()
    if args.cmd == "auth":
        return cmd_auth(args)
    return cmd_upload(args)


if __name__ == "__main__":
    raise SystemExit(main())
