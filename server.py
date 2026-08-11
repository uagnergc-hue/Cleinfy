from __future__ import annotations

import gzip
import hashlib
import hmac
import html as htmlmod
import json
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get("PORT", "8080"))
HOST = "0.0.0.0"
DATA_DIR = Path(os.environ.get("DATA_DIR", str(ROOT / "data"))).resolve()
DB_FILE = DATA_DIR / "cleinfy-db.json"
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SEARXNG_URL = os.environ.get("SEARXNG_URL", os.environ.get("SEARCHING_URL", "")).strip().rstrip("/")
STORAGE_KIND = "postgres" if DATABASE_URL else "arquivo-local"
SESSION_DAYS = 14
MAX_BODY = 2 * 1024 * 1024
BUILD = "14.8"
DATA_DIR.mkdir(parents=True, exist_ok=True)

OWNER_LOGIN = os.environ.get("CLEINFY_ADMIN_LOGIN", "uagner").strip().lower() or "uagner"
OWNER_NAME = os.environ.get("CLEINFY_ADMIN_NAME", "Uagner").strip() or "Uagner"
OWNER_PASSWORD = os.environ.get("CLEINFY_ADMIN_PASSWORD", "")
OWNER_BOOTSTRAP_VERSION = 14

DB_LOCK = threading.RLock()
RATE_LOCK = threading.Lock()
RATE: dict[str, list[float]] = {}
SEARCH_WAKE_LOCK = threading.Lock()
SEARCH_WAKE_OK_UNTIL = 0.0
SEARCH_WAKE_BAD_UNTIL = 0.0
SEARCH_CACHE_LOCK = threading.Lock()
SEARCH_RESULT_CACHE: dict[tuple, tuple[float, tuple]] = {}
DIRECT_SEARCH_ENABLED = os.environ.get("DIRECT_SEARCH_FALLBACK", "1").strip().lower() not in {"0", "false", "no", "off"}
DIRECT_SEARCH_PROVIDERS = tuple(x.strip().lower() for x in os.environ.get("DIRECT_SEARCH_PROVIDERS", "bingrss,duckduckgo,bing,google").split(",") if x.strip())

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def clean_text(value, max_len=200) -> str:
    return str(value or "").strip()[:max_len]


def clean_login(value) -> str:
    return clean_text(value, 40).lower()


def valid_login(value: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9._-]{3,40}", value or ""))


def make_id(prefix: str) -> str:
    return f"{prefix}_{int(time.time() * 1000):x}_{secrets.token_hex(4)}"


def public_id(prefix="pub") -> str:
    return f"{prefix}_{secrets.token_hex(16)}"


def default_db() -> dict:
    return {
        "version": 14,
        "settings": {
            "registrationOpen": True,
            "trialCredits": 10,
            "ownerBootstrapVersion": 0,
            "contactName": "Uagner",
            "contactPhone": "5521975956842",
            "contactDisplay": "21 97595-6842",
            "packages": [
                {"id": "c20", "credits": 20, "price": 19.90, "label": "Inicial"},
                {"id": "c60", "credits": 60, "price": 49.90, "label": "Crescimento"},
                {"id": "c150", "credits": 150, "price": 99.90, "label": "Profissional"},
                {"id": "c400", "credits": 400, "price": 199.90, "label": "Empresa"},
            ],
        },
        "users": [],
        "sessions": [],
        "orders": [],
        "ledger": [],
        "transfers": [],
        "audit": [],
        "metrics": {"radarSearches": 0, "searchesByNetwork": {"facebook": 0, "whatsapp": 0, "telegram": 0}},
        "userData": {},
    }


def normalize_db(raw) -> dict:
    base = default_db()
    if not isinstance(raw, dict):
        return base
    out = dict(base)
    out.update(raw)
    settings = dict(base["settings"])
    if isinstance(raw.get("settings"), dict):
        settings.update(raw["settings"])
    out["settings"] = settings
    for key in ("users", "sessions", "orders", "ledger", "transfers", "audit"):
        out[key] = raw.get(key) if isinstance(raw.get(key), list) else []
    out["userData"] = raw.get("userData") if isinstance(raw.get("userData"), dict) else {}
    metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
    out["metrics"] = {"radarSearches": int(metrics.get("radarSearches") or 0), "searchesByNetwork": {**base["metrics"]["searchesByNetwork"], **(metrics.get("searchesByNetwork") if isinstance(metrics.get("searchesByNetwork"), dict) else {})}}

    # Migração transparente de contas antigas que usavam e-mail ou login inválido.
    used: set[str] = set()
    for idx, user in enumerate(out["users"]):
        if not isinstance(user, dict):
            continue
        candidate = clean_login(user.get("login"))
        if not valid_login(candidate):
            source = str(user.get("email") or "").split("@", 1)[0] or str(user.get("name") or f"usuario{idx+1}")
            candidate = re.sub(r"[^a-z0-9._-]+", "", source.lower())[:32] or f"usuario{idx+1}"
            if len(candidate) < 3:
                candidate = (candidate + "user")[:8]
        base_candidate = candidate
        suffix = 2
        while candidate in used:
            tail = str(suffix)
            candidate = f"{base_candidate[:40-len(tail)]}{tail}"
            suffix += 1
        user["login"] = candidate
        role = str(user.get("role") or "user").lower()
        if role not in {"admin", "moderator", "user"}:
            role = "user"
        user["role"] = role
        user.setdefault("status", "active")
        user["credits"] = max(0, int(user.get("credits") or 0))
        user.setdefault("createdBy", None)
        used.add(candidate)
    out["version"] = 14
    return out


def migrate_legacy_local_db() -> None:
    if DATABASE_URL or DB_FILE.exists() or os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RENDER"):
        return
    candidates = []
    try:
        for candidate in ROOT.parent.glob("Cleinfy*/data/cleinfy-db.json"):
            if candidate.exists() and candidate.resolve() != DB_FILE:
                candidates.append(candidate)
    except Exception:
        pass
    if candidates:
        try:
            newest = max(candidates, key=lambda x: x.stat().st_mtime)
            shutil.copy2(newest, DB_FILE)
            print(f"Dados anteriores importados de: {newest}")
        except Exception as exc:
            print("Não foi possível importar banco anterior:", exc)


migrate_legacy_local_db()


def _postgres_connect():
    try:
        import psycopg2
    except ImportError as exc:
        raise RuntimeError("DATABASE_URL configurada, mas psycopg2-binary não está instalado.") from exc
    return psycopg2.connect(DATABASE_URL, connect_timeout=10)


def _ensure_postgres_table() -> None:
    with _postgres_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS cleinfy_state (
                    id SMALLINT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        conn.commit()


def load_db() -> dict:
    if DATABASE_URL:
        _ensure_postgres_table()
        with _postgres_connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT payload FROM cleinfy_state WHERE id = 1")
                row = cur.fetchone()
                if not row:
                    initial = default_db()
                    cur.execute("INSERT INTO cleinfy_state (id, payload) VALUES (1, %s::jsonb)", (json.dumps(initial, ensure_ascii=False),))
                    conn.commit()
                    return initial
                return normalize_db(row[0])
    if not DB_FILE.exists():
        return default_db()
    try:
        return normalize_db(json.loads(DB_FILE.read_text(encoding="utf-8")))
    except Exception as exc:
        print("Falha ao ler banco local:", exc)
        return default_db()


db = load_db()


def persist() -> None:
    with DB_LOCK:
        payload = json.dumps(db, ensure_ascii=False, separators=(",", ":"))
        if DATABASE_URL:
            with _postgres_connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO cleinfy_state (id, payload, updated_at)
                        VALUES (1, %s::jsonb, NOW())
                        ON CONFLICT (id) DO UPDATE
                        SET payload = EXCLUDED.payload, updated_at = NOW()
                        """,
                        (payload,),
                    )
                conn.commit()
            return
        tmp = DB_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, DB_FILE)


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.scrypt(str(password).encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=64)
    return salt.hex(), digest.hex()


def verify_password(password: str, user: dict) -> bool:
    try:
        _, incoming = hash_password(password, user["passwordSalt"])
        return hmac.compare_digest(incoming, user["passwordHash"])
    except Exception:
        return False


def make_temporary_password(length: int = 16) -> str:
    """Gera senha temporária forte, exibida somente na resposta de redefinição."""
    length = max(12, min(32, int(length or 16)))
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%"
    # Garante ao menos uma letra maiúscula, minúscula, número e símbolo.
    parts = [
        secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ"),
        secrets.choice("abcdefghijkmnopqrstuvwxyz"),
        secrets.choice("23456789"),
        secrets.choice("!@#$%"),
    ]
    parts.extend(secrets.choice(alphabet) for _ in range(length - len(parts)))
    secrets.SystemRandom().shuffle(parts)
    return "".join(parts)


def public_user(user: dict | None):
    if not user:
        return None
    return {
        "id": user.get("id"),
        "name": user.get("name"),
        "login": user.get("login"),
        "role": user.get("role"),
        "status": user.get("status"),
        "credits": int(user.get("credits") or 0),
        "createdAt": user.get("createdAt"),
        "lastLoginAt": user.get("lastLoginAt"),
        "isOwner": clean_login(user.get("login")) == OWNER_LOGIN,
        "createdBy": user.get("createdBy"),
    }


def ledger(user_id, amount, entry_type, description, actor_user_id=None):
    db["ledger"].insert(
        0,
        {
            "id": make_id("led"),
            "userId": user_id,
            "amount": int(amount),
            "type": entry_type,
            "description": clean_text(description, 220),
            "actorUserId": actor_user_id,
            "createdAt": now_iso(),
        },
    )
    del db["ledger"][5000:]


def audit(actor_user_id, action, target_user_id=None, details=""):
    db["audit"].insert(
        0,
        {
            "id": make_id("aud"),
            "actorUserId": actor_user_id,
            "targetUserId": target_user_id,
            "action": clean_text(action, 80),
            "details": clean_text(details, 260),
            "createdAt": now_iso(),
        },
    )
    del db["audit"][5000:]


def is_owner_user(user: dict | None) -> bool:
    return bool(user and clean_login(user.get("login")) == OWNER_LOGIN and user.get("role") == "admin")


def role_label(role: str) -> str:
    return {"admin": "Administrador", "moderator": "Moderador / Revendedor", "user": "Cliente"}.get(str(role), "Cliente")


def ensure_owner_admin() -> None:
    with DB_LOCK:
        owner = next((u for u in db["users"] if clean_login(u.get("login")) == OWNER_LOGIN), None)
        changed = False
        if owner is None:
            if not OWNER_PASSWORD:
                print("AVISO: defina CLEINFY_ADMIN_PASSWORD no Render para criar a conta proprietária.")
                return
            salt, pw_hash = hash_password(OWNER_PASSWORD)
            owner = {
                "id": make_id("usr"),
                "name": OWNER_NAME,
                "login": OWNER_LOGIN,
                "passwordHash": pw_hash,
                "passwordSalt": salt,
                "role": "admin",
                "status": "active",
                "credits": 0,
                "createdAt": now_iso(),
                "lastLoginAt": None,
                "createdBy": None,
            }
            db["users"].insert(0, owner)
            changed = True
        else:
            if owner.get("role") != "admin":
                owner["role"] = "admin"
                changed = True
            if owner.get("status") != "active":
                owner["status"] = "active"
                changed = True
            if not owner.get("name"):
                owner["name"] = OWNER_NAME
                changed = True
        if int(db["settings"].get("ownerBootstrapVersion") or 0) < OWNER_BOOTSTRAP_VERSION:
            db["settings"]["ownerBootstrapVersion"] = OWNER_BOOTSTRAP_VERSION
            changed = True
        if changed:
            db["version"] = 13
            persist()


def owner_ready() -> bool:
    return any(is_owner_user(u) and u.get("status") == "active" for u in db["users"])


ensure_owner_admin()


def cleanup_sessions() -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=SESSION_DAYS)
    kept = []
    for session in db.get("sessions", []):
        try:
            created = datetime.fromisoformat(str(session.get("createdAt", "")).replace("Z", "+00:00"))
        except Exception:
            continue
        if created >= cutoff:
            kept.append(session)
    if len(kept) != len(db.get("sessions", [])):
        db["sessions"] = kept
        persist()


def user_data_stats(data) -> dict:
    d = data if isinstance(data, dict) else {}
    return {
        "leads": len(d.get("leads") or []),
        "clients": len(d.get("clients") or []),
        "proposals": len(d.get("proposals") or []),
        "tasks": len(d.get("tasks") or []),
        "appointments": len(d.get("appointments") or []),
    }


def find_public(kind: str, token: str):
    collection = {"proposal": "proposals"}.get(kind)
    if not collection:
        return None
    for user_id, data in db["userData"].items():
        if not isinstance(data, dict):
            continue
        for item in data.get(collection, []) or []:
            if isinstance(item, dict) and secrets.compare_digest(str(item.get("publicToken") or ""), str(token or "")):
                return user_id, data, item
    return None


def br_money(value) -> str:
    try:
        n = float(value or 0)
    except Exception:
        n = 0.0
    s = f"{n:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s


def public_page(title: str, content: str) -> str:
    return f"""<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>{htmlmod.escape(title)} · Cleinfy</title><style>
    body{{margin:0;background:#06111f;color:#eef6ff;font-family:Arial,sans-serif}}.wrap{{max-width:900px;margin:auto;padding:28px 18px}}.brand{{color:#d8b35b;font-weight:900;font-size:22px}}.card{{background:#0c1b2e;border:1px solid #203653;border-radius:20px;padding:22px;margin-top:20px}}.pill{{display:inline-block;background:#172b44;color:#d8b35b;padding:7px 10px;border-radius:99px;font-size:12px;font-weight:800}}.gold{{color:#e4c06b}}.small{{color:#91a5bd;font-size:13px}}.row{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}@media(max-width:650px){{.row{{grid-template-columns:1fr}}}}a{{color:#e4c06b}}
    </style></head><body><div class='wrap'><div class='brand'>Cleinfy</div>{content}<div class='small' style='margin-top:22px'>Criado por Uagner · 21 97595-6842</div></div></body></html>"""


def normalize_group_network(value: str) -> str:
    raw = clean_text(value, 30).lower()
    aliases = {
        "facebook": "facebook", "fb": "facebook",
        "whatsapp": "whatsapp", "wpp": "whatsapp", "zap": "whatsapp",
        "telegram": "telegram", "tg": "telegram",
    }
    return aliases.get(raw, "facebook")


def group_network_label(network: str) -> str:
    return {"facebook": "Facebook", "whatsapp": "WhatsApp", "telegram": "Telegram"}.get(normalize_group_network(network), "Facebook")


def is_facebook_group_url(raw_url: str) -> tuple[bool, str]:
    """Aceita exclusivamente a raiz de grupos Facebook; rejeita posts/permalinks/vídeos."""
    try:
        parsed = urllib.parse.urlsplit(str(raw_url or "").strip())
    except Exception:
        return False, ""
    host = (parsed.hostname or "").lower().strip(".")
    if host not in {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com"}:
        return False, ""
    path = re.sub(r"/+", "/", parsed.path or "/")
    match = re.fullmatch(r"/groups/([^/]+)/?", path, flags=re.I)
    if not match:
        return False, ""
    group_key = urllib.parse.unquote(match.group(1)).strip()
    if not group_key or group_key.lower() in {"feed", "discover", "create"}:
        return False, ""
    canonical = f"https://www.facebook.com/groups/{urllib.parse.quote(group_key, safe='._-')}/"
    return True, canonical


def is_whatsapp_group_url(raw_url: str) -> tuple[bool, str]:
    """Aceita apenas links públicos de convite do WhatsApp (chat.whatsapp.com/CODIGO)."""
    try:
        parsed = urllib.parse.urlsplit(str(raw_url or "").strip())
    except Exception:
        return False, ""
    host = (parsed.hostname or "").lower().strip(".")
    if host not in {"chat.whatsapp.com", "www.chat.whatsapp.com"}:
        return False, ""
    path = re.sub(r"/+", "/", parsed.path or "/").strip("/")
    if path.lower().startswith("invite/"):
        path = path.split("/", 1)[1]
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,120}", path or ""):
        return False, ""
    return True, f"https://chat.whatsapp.com/{path}"


def is_telegram_group_url(raw_url: str) -> tuple[bool, str]:
    """Aceita a raiz de links t.me/telegram.me e convites; rejeita links diretos de posts."""
    try:
        parsed = urllib.parse.urlsplit(str(raw_url or "").strip())
    except Exception:
        return False, ""
    host = (parsed.hostname or "").lower().strip(".")
    if host not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}:
        return False, ""
    path = re.sub(r"/+", "/", parsed.path or "/").strip("/")
    if not path:
        return False, ""
    lowered = path.lower()
    blocked = {"share", "addstickers", "proxy", "login", "iv", "s", "blog", "faq", "apps", "setlanguage"}
    parts = path.split("/")
    if parts[0].lower() in blocked:
        return False, ""
    if len(parts) == 2 and parts[0].lower() == "joinchat" and re.fullmatch(r"[A-Za-z0-9_-]{8,160}", parts[1]):
        return True, f"https://t.me/joinchat/{parts[1]}"
    if len(parts) != 1:
        return False, ""
    token = parts[0]
    if token.startswith("+"):
        code = token[1:]
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,160}", code):
            return False, ""
        return True, f"https://t.me/+{code}"
    if not re.fullmatch(r"[A-Za-z0-9_]{5,64}", token):
        return False, ""
    return True, f"https://t.me/{token}"


def canonical_group_url(network: str, raw_url: str) -> tuple[bool, str]:
    network = normalize_group_network(network)
    if network == "whatsapp":
        return is_whatsapp_group_url(raw_url)
    if network == "telegram":
        return is_telegram_group_url(raw_url)
    return is_facebook_group_url(raw_url)


def _group_search_queries(network: str, niche: str, city: str) -> list[str]:
    """Variações simples focadas no domínio correto. O filtro final aceita somente URLs reais da rede escolhida."""
    network = normalize_group_network(network)
    n = clean_text(niche, 100)
    c = clean_text(city, 100)
    loose = " ".join(x for x in (n, c) if x).strip()
    quoted = " ".join(f'"{x}"' for x in (n, c) if x).strip()
    if network == "whatsapp":
        return [
            f'site:chat.whatsapp.com {loose}',
            f'"chat.whatsapp.com" {quoted}',
            f'grupo whatsapp {loose} convite',
            f'"chat.whatsapp.com" carros compra venda {loose}',
        ]
    if network == "telegram":
        return [
            f'site:t.me {loose} grupo',
            f'"t.me/" {quoted} grupo',
            f'grupo telegram {loose}',
            f'site:wgrupos.com/telegram {loose}',
        ]
    return [
        f'site:facebook.com/groups {loose}',
        f'"facebook.com/groups" {quoted}',
        f'grupo facebook {loose}',
        f'facebook groups compra venda {loose}',
    ]

def _decode_searx_response(resp, max_bytes: int = 3_000_000) -> dict:
    raw = resp.read(max_bytes).decode("utf-8", "replace")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Resposta inválida do motor de busca.")
    return payload


def _ensure_search_service_awake() -> None:
    """Valida rapidamente o SearXNG quando ele existir.

    A partir da V14.7 o SearXNG deixa de ser ponto único de falha: se estiver
    dormindo, quebrado ou mal configurado, o Radar segue para provedores web
    de reserva em vez de encerrar a pesquisa.
    """
    global SEARCH_WAKE_OK_UNTIL, SEARCH_WAKE_BAD_UNTIL
    if not SEARXNG_URL:
        raise RuntimeError("SearXNG não configurado.")
    now = time.time()
    if SEARCH_WAKE_OK_UNTIL > now:
        return
    if SEARCH_WAKE_BAD_UNTIL > now:
        raise RuntimeError("SearXNG temporariamente ignorado após falha recente.")
    with SEARCH_WAKE_LOCK:
        now = time.time()
        if SEARCH_WAKE_OK_UNTIL > now:
            return
        last_error = None
        probe_params = urllib.parse.urlencode({
            "q": "cleinfy readiness",
            "format": "json",
            "safesearch": "1",
            "categories": "general",
        })
        url = f"{SEARXNG_URL}/search?{probe_params}"
        for attempt, timeout_s in enumerate((5, 4)):
            if attempt:
                time.sleep(1.0)
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Cleinfy/14.8",
                    "Accept": "application/json",
                    "Cache-Control": "no-cache",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                    _decode_searx_response(resp)
                SEARCH_WAKE_OK_UNTIL = time.time() + 10 * 60
                SEARCH_WAKE_BAD_UNTIL = 0.0
                return
            except Exception as exc:
                last_error = exc
        SEARCH_WAKE_BAD_UNTIL = time.time() + 5 * 60
        raise RuntimeError("SearXNG indisponível.") from last_error


def _searx_group_page(query_text: str, pageno: int) -> list[dict]:
    params = urllib.parse.urlencode({
        "q": query_text,
        "format": "json",
        "safesearch": "1",
        "categories": "general",
        "pageno": max(1, int(pageno)),
    })
    url = f"{SEARXNG_URL}/search?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Cleinfy/14.8",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        payload = _decode_searx_response(resp)
    return payload.get("results", [])


def _unwrap_search_href(raw_href: str) -> str:
    """Extrai a URL destino de links diretos ou redirects comuns de buscadores."""
    href = htmlmod.unescape(str(raw_href or "")).strip()
    if not href or href.startswith(("javascript:", "mailto:", "#")):
        return ""
    if href.startswith("//"):
        href = "https:" + href
    candidate = href
    if href.startswith("/"):
        parsed = urllib.parse.urlsplit("https://search.local" + href)
    else:
        try:
            parsed = urllib.parse.urlsplit(href)
        except Exception:
            return ""
    params = urllib.parse.parse_qs(parsed.query)
    for key in ("uddg", "q", "url", "target"):
        value = (params.get(key) or [""])[0]
        value = urllib.parse.unquote(value)
        if value.startswith(("http://", "https://")):
            candidate = value
            break
    if candidate.startswith(("http://", "https://")):
        return candidate
    return ""


def _decode_search_text(raw_text: str) -> str:
    """Normaliza HTML/JSON/URLs codificadas sem depender do layout do buscador."""
    text = htmlmod.unescape(str(raw_text or ""))
    text = text.replace(r"\/", "/").replace(r"\u002F", "/").replace(r"\u002f", "/")
    text = text.replace(r"\u003A", ":").replace(r"\u003a", ":")
    # Alguns motores deixam a URL inteira percent-encoded no HTML/JSON.
    for _ in range(2):
        decoded = urllib.parse.unquote(text)
        if decoded == text:
            break
        text = decoded
    return text


def _plain_search_context(text: str, start: int, end: int, radius: int = 260) -> str:
    chunk = text[max(0, start-radius):min(len(text), end+radius)]
    chunk = re.sub(r"<script\b.*?</script>", " ", chunk, flags=re.I | re.S)
    chunk = re.sub(r"<style\b.*?</style>", " ", chunk, flags=re.I | re.S)
    chunk = re.sub(r"<[^>]+>", " ", chunk)
    return clean_text(htmlmod.unescape(chunk), 320)


def _extract_embedded_group_urls(raw_text: str) -> list[dict]:
    """Extrai links de grupos que aparecem no snippet/HTML, não só no href do resultado.

    Esse caso é essencial para WhatsApp e diretórios públicos: o buscador costuma apontar
    para um fórum/diretório, enquanto o convite chat.whatsapp.com aparece no texto.
    """
    text = _decode_search_text(raw_text)
    patterns = (
        r'https?://(?:www\.|m\.|web\.)?facebook\.com/groups/[A-Za-z0-9._-]{2,120}/?',
        r'https?://(?:www\.)?chat\.whatsapp\.com/(?:invite/)?[A-Za-z0-9_-]{10,120}',
        r'https?://(?:www\.)?(?:t\.me|telegram\.me)/(?:joinchat/[A-Za-z0-9_-]{8,160}|\+[A-Za-z0-9_-]{8,160}|[A-Za-z0-9_]{5,64})',
    )
    out, seen = [], set()
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.I):
            url = match.group(0).rstrip(".,;:!?)]}>'\"")
            if url in seen:
                continue
            seen.add(url)
            context = _plain_search_context(text, match.start(), match.end())
            title = context[:180] if context else "Grupo público encontrado"
            out.append({"url": url, "title": title, "content": context})
    return out


def _extract_search_anchors(raw_html: str) -> list[dict]:
    """Parser tolerante: hrefs + links de grupo embutidos nos snippets."""
    source = str(raw_html or "")
    out = []
    seen = set()
    for match in re.finditer(r'<a\b[^>]*?href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>', source, flags=re.I | re.S):
        href = _unwrap_search_href(match.group(1))
        if not href or href in seen:
            continue
        seen.add(href)
        title_html = match.group(2)
        title = re.sub(r"<[^>]+>", " ", title_html)
        title = clean_text(htmlmod.unescape(title), 180) or "Resultado público"
        out.append({"url": href, "title": title, "content": _plain_search_context(_decode_search_text(source), match.start(), match.end())})
    for item in _extract_embedded_group_urls(source):
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        out.append(item)
    return out


def _direct_search_url(provider: str, query_text: str, pageno: int) -> str:
    pageno = max(1, int(pageno or 1))
    if provider == "duckduckgo":
        params = urllib.parse.urlencode({"q": query_text, "s": (pageno - 1) * 30})
        return f"https://html.duckduckgo.com/html/?{params}"
    if provider == "bingrss":
        params = urllib.parse.urlencode({"q": query_text, "format": "rss", "first": (pageno - 1) * 10 + 1})
        return f"https://www.bing.com/search?{params}"
    if provider == "bing":
        params = urllib.parse.urlencode({"q": query_text, "first": (pageno - 1) * 10 + 1, "count": 20})
        return f"https://www.bing.com/search?{params}"
    if provider == "google":
        params = urllib.parse.urlencode({"q": query_text, "start": (pageno - 1) * 10, "num": 20, "filter": 0})
        return f"https://www.google.com/search?{params}"
    raise ValueError("Provedor de busca inválido.")



def _rss_child_text(item, local_name: str) -> str:
    """Lê tags RSS mesmo quando o XML vier com namespace."""
    local_name = local_name.lower()
    for child in list(item):
        tag = str(child.tag or '').split('}')[-1].lower()
        if tag == local_name:
            return ''.join(child.itertext()).strip()
    return ''


def _extract_bing_rss(raw_xml: str) -> list[dict]:
    """Converte o RSS real do Bing em linhas iguais às dos outros buscadores.

    V14.7 tinha um bug aqui: o endpoint `format=rss` devolve XML com <item><link>,
    mas o código tentava achar <a href=...>. O request contava como sucesso e
    retornava zero linhas. Este parser lê link/título/descrição e também captura
    convites de grupo presentes dentro da descrição (muito comum no WhatsApp).
    """
    text = _decode_search_text(raw_xml)
    rows: list[dict] = []
    seen: set[str] = set()
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        # Alguns proxies devolvem conteúdo parcial; ainda tenta extrair URLs explícitas.
        return _extract_embedded_group_urls(text)

    for item in root.iter():
        if str(item.tag or '').split('}')[-1].lower() != 'item':
            continue
        title = clean_text(_rss_child_text(item, 'title') or 'Resultado público', 180)
        link = htmlmod.unescape(_rss_child_text(item, 'link')).strip()
        desc = _rss_child_text(item, 'description')
        content = clean_text(re.sub(r'<[^>]+>', ' ', htmlmod.unescape(desc)), 500)
        if link.startswith(('http://','https://')) and link not in seen:
            seen.add(link)
            rows.append({'url': link, 'title': title, 'content': content})
        # O convite pode estar no snippet, mesmo quando o resultado aponta para fórum/diretório.
        for embedded in _extract_embedded_group_urls(f'{title}\n{desc}'):
            url = embedded.get('url') or ''
            if url and url not in seen:
                seen.add(url)
                if not embedded.get('title') or embedded.get('title') == 'Grupo público encontrado':
                    embedded['title'] = title
                rows.append(embedded)
    return rows


def _safe_result_page_url(raw_url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(raw_url or '').strip())
    except Exception:
        return False
    if parsed.scheme not in {'http','https'}:
        return False
    host = (parsed.hostname or '').lower().strip('.')
    if not host or host in {'localhost','127.0.0.1','::1'}:
        return False
    blocked_hosts = ('bing.com','google.com','duckduckgo.com','facebook.com','whatsapp.com','t.me','telegram.me')
    return not any(host == h or host.endswith('.'+h) for h in blocked_hosts)


def _crawl_result_page_for_group_links(raw_url: str) -> list[dict]:
    """Abre páginas públicas encontradas pelo buscador e extrai convites citados nelas.

    Isso resolve o caso comum do WhatsApp: o buscador indexa um fórum/diretório,
    e o link chat.whatsapp.com está dentro da página em vez de ser o URL do resultado.
    """
    if not _safe_result_page_url(raw_url):
        return []
    req = urllib.request.Request(
        raw_url,
        headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.4',
            'Accept-Language': 'pt-BR,pt;q=0.9,en;q=0.5',
        },
    )
    with urllib.request.urlopen(req, timeout=7) as resp:
        ctype = str(resp.headers.get('Content-Type','')).lower()
        if ctype and not any(x in ctype for x in ('text/','html','xml','json')):
            return []
        raw = resp.read(900_000).decode('utf-8','replace')
    return _extract_embedded_group_urls(raw)

def _direct_search_page(provider: str, query_text: str, pageno: int) -> list[dict]:
    url = _direct_search_url(provider, query_text, pageno)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
            "Accept": "application/rss+xml,application/xml,text/html,application/xhtml+xml;q=0.9,*/*;q=0.8" if provider == "bingrss" else "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.6",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        raw = resp.read(2_500_000).decode("utf-8", "replace")
    if provider == "bingrss":
        return _extract_bing_rss(raw)
    return _extract_search_anchors(raw)


def _direct_group_page(query_text: str, pageno: int) -> tuple[list[dict], int, list[str]]:
    if not DIRECT_SEARCH_ENABLED or not DIRECT_SEARCH_PROVIDERS:
        return [], 0, []
    rows: list[dict] = []
    successes = 0
    errors: list[str] = []
    # Provedores independentes em paralelo: se um bloquear o Render, os outros continuam.
    with ThreadPoolExecutor(max_workers=min(4, len(DIRECT_SEARCH_PROVIDERS))) as pool:
        future_map = {pool.submit(_direct_search_page, provider, query_text, pageno): provider for provider in DIRECT_SEARCH_PROVIDERS}
        for future in as_completed(future_map):
            provider = future_map[future]
            try:
                result = future.result()
                successes += 1
                rows.extend(result)
            except urllib.error.HTTPError as exc:
                errors.append(f"{provider}:HTTP{exc.code}")
            except Exception as exc:
                errors.append(f"{provider}:{type(exc).__name__}")
    # Deduplica links antes do filtro específico da rede.
    unique = []
    seen = set()
    for item in rows:
        url = str(item.get("url") or "") if isinstance(item, dict) else ""
        if not url or url in seen:
            continue
        seen.add(url)
        unique.append(item)

    # Segunda camada: abre poucas páginas públicas de resultado e procura links de
    # Facebook/WhatsApp/Telegram dentro do conteúdo. Essencial para convites do WhatsApp.
    crawl_targets = []
    for item in unique:
        url = str(item.get('url') or '')
        if _safe_result_page_url(url):
            crawl_targets.append(url)
        if len(crawl_targets) >= 8:
            break
    if crawl_targets:
        with ThreadPoolExecutor(max_workers=min(4, len(crawl_targets))) as pool:
            fmap = {pool.submit(_crawl_result_page_for_group_links, u): u for u in crawl_targets}
            for future in as_completed(fmap):
                try:
                    embedded_rows = future.result()
                    for item in embedded_rows:
                        url = str(item.get('url') or '')
                        if url and url not in seen:
                            seen.add(url)
                            unique.append(item)
                except urllib.error.HTTPError as exc:
                    errors.append(f"crawl:HTTP{exc.code}")
                except Exception as exc:
                    errors.append(f"crawl:{type(exc).__name__}")
    return unique, successes, errors


def search_public_groups(network: str, niche: str, city: str, start_page: int = 1,
                         pages_per_query: int = 4, limit: int = 10,
                         exclude_urls=None) -> tuple[list[dict], int, bool, int]:
    """Retorna até 10 grupos NOVOS por lote, sem depender de um único buscador.

    Ordem: tenta SearXNG quando configurado; se ele estiver fora do ar ou não gerar
    grupos suficientes, consulta provedores web de reserva. O filtro final continua
    aceitando somente URLs canônicas de grupos da rede escolhida.
    """
    network = normalize_group_network(network)
    start_page = max(1, min(200, int(start_page or 1)))
    page_rounds = max(1, min(5, int(pages_per_query or 1)))
    limit = max(1, min(10, int(limit or 10)))
    excluded = set()
    for raw in (exclude_urls or []):
        ok, canonical = canonical_group_url(network, str(raw or ""))
        if ok:
            excluded.add(canonical)

    cache_key = (network, clean_text(niche, 100).lower(), clean_text(city, 100).lower(), start_page, page_rounds, limit)
    use_cache = not excluded
    now = time.time()
    if use_cache:
        with SEARCH_CACHE_LOCK:
            cached = SEARCH_RESULT_CACHE.get(cache_key)
            if cached and cached[0] > now:
                return cached[1]

    queries = _group_search_queries(network, niche, city)
    label = group_network_label(network)
    out: list[dict] = []
    seen: set[str] = set(excluded)
    raw_count = 0
    successful_calls = 0
    errors: list[str] = []
    last_page = start_page - 1
    max_calls = min(12, max(6, page_rounds * len(queries)))
    calls = 0

    # V14.7: a busca reserva é o primeiro caminho. Assim uma SEARXNG_URL antiga
    # ou quebrada não segura o botão de busca. O SearXNG entra como reforço quando
    # os provedores diretos não entregam grupos naquela variação.
    searx_ready = None  # None= ainda não testado; True=pronto; False=indisponível

    if not DIRECT_SEARCH_ENABLED and not SEARXNG_URL:
        raise RuntimeError("Nenhum motor de busca está disponível. Ative o fallback ou configure o SearXNG.")


    def consume_rows(rows):
        nonlocal raw_count
        raw_count += len(rows)
        added = 0
        for item in rows:
            if not isinstance(item, dict):
                continue
            raw_url = str(item.get("url") or "")
            ok, canonical = canonical_group_url(network, raw_url)
            if not ok or canonical in seen:
                continue
            title = clean_text(item.get("title") or item.get("name") or f"Grupo do {label}", 180)
            content = clean_text(item.get("content") or item.get("description") or "", 300)
            combined = f"{title} {content}".lower()
            if network == "facebook" and any(mark in combined for mark in ("/posts/", " permalink ", "publicação de ", "post de ", "vídeo de ")):
                continue
            if network == "telegram":
                # URL t.me sozinha não distingue canal de grupo. Usa o próprio snippet
                # para barrar canais/posts quando o buscador expõe esse contexto.
                if re.search(r"\b(post|publicação|channel|canal|subscribers?|assinantes?|inscritos?)\b", combined, flags=re.I):
                    continue
                path = urllib.parse.urlsplit(canonical).path.strip("/")
                is_invite = path.startswith("+") or path.lower().startswith("joinchat/")
                group_hint = bool(re.search(r"\b(grupo|group|supergrupo|supergroup|membros?|members?|online|convite|invite)\b", combined, flags=re.I))
                if not is_invite and not group_hint:
                    continue
            seen.add(canonical)
            clean_title = re.sub(r"\s*[|·-]\s*(Facebook|WhatsApp|Telegram)\s*$", "", title, flags=re.I).strip() or f"Grupo do {label}"
            out.append({
                "name": clean_title,
                "network": label,
                "niche": niche,
                "city": city,
                "url": canonical,
                "description": content,
            })
            added += 1
            if len(out) >= limit:
                break
        return added

    for page in range(start_page, min(201, start_page + page_rounds)):
        last_page = page
        for query_text in queries:
            if calls >= max_calls or len(out) >= limit:
                break
            calls += 1
            added_this_call = 0

            # 1) Provedores de reserva primeiro: não deixam SearXNG quebrado travar a tela.
            if len(out) < limit and DIRECT_SEARCH_ENABLED:
                rows, provider_successes, provider_errors = _direct_group_page(query_text, page)
                errors.extend(provider_errors)
                if provider_successes:
                    successful_calls += 1
                    added_this_call += consume_rows(rows)

            # 2) SearXNG funciona como reforço. Só é testado quando a busca direta
            # não adicionou grupo nesta variação ou quando o fallback está desligado.
            if len(out) < limit and SEARXNG_URL and (added_this_call == 0 or not DIRECT_SEARCH_ENABLED):
                try:
                    if searx_ready is None:
                        _ensure_search_service_awake()
                        searx_ready = True
                    if searx_ready:
                        rows = _searx_group_page(query_text, page)
                        successful_calls += 1
                        added_this_call += consume_rows(rows)
                except Exception as exc:
                    errors.append(f"searx:{type(exc).__name__}")
                    searx_ready = False
                    global SEARCH_WAKE_OK_UNTIL, SEARCH_WAKE_BAD_UNTIL
                    SEARCH_WAKE_OK_UNTIL = 0.0
                    SEARCH_WAKE_BAD_UNTIL = time.time() + 5 * 60

            if len(out) >= limit:
                break
        if calls >= max_calls or len(out) >= limit:
            break

    if successful_calls == 0:
        detail = ", ".join(errors[-6:]) if errors else "sem resposta"
        raise RuntimeError(f"Os motores de busca não responderam ({detail}).")

    next_page = min(201, max(start_page + 1, last_page + 1))
    has_more = next_page <= 200
    result = (out, next_page, has_more, raw_count)
    if use_cache:
        with SEARCH_CACHE_LOCK:
            SEARCH_RESULT_CACHE[cache_key] = (time.time() + 3 * 60, result)
    return result


@lru_cache(maxsize=32)
def cached_static(path_str: str):
    path = Path(path_str)
    raw = path.read_bytes()
    etag = '"' + hashlib.sha256(raw).hexdigest()[:20] + '"'
    gz = gzip.compress(raw, compresslevel=6) if path.suffix.lower() in (".html", ".css", ".js", ".svg") and len(raw) > 700 else None
    return raw, gz, etag


class Handler(BaseHTTPRequestHandler):
    server_version = "Cleinfy/14.8"

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {self.client_address[0]} {fmt % args}")

    def security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")

    def send_bytes(self, status: int, data: bytes, content_type: str, cache="no-store", extra_headers=None, gzip_data=None, etag=None):
        self.send_response(status)
        self.security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", cache)
        if etag:
            self.send_header("ETag", etag)
        body = gzip_data if gzip_data is not None and "gzip" in self.headers.get("Accept-Encoding", "") else data
        if body is gzip_data and gzip_data is not None:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        if extra_headers:
            for key, value in extra_headers:
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status: int, payload: dict, extra_headers=None):
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_bytes(status, raw, "application/json; charset=utf-8", extra_headers=extra_headers)

    def send_text(self, status: int, text: str, content_type="text/plain; charset=utf-8", extra_headers=None):
        self.send_bytes(status, text.encode("utf-8"), content_type, extra_headers=extra_headers)

    def parse_json_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except Exception:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return {}
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def client_ip(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return forwarded or self.client_address[0]

    def limited(self, bucket: str, max_hits: int, window: int) -> bool:
        now = time.time()
        key = f"{bucket}:{self.client_ip()}"
        with RATE_LOCK:
            hits = [x for x in RATE.get(key, []) if now - x < window]
            if len(hits) >= max_hits:
                RATE[key] = hits
                return True
            hits.append(now)
            RATE[key] = hits
            return False

    def same_origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host", "")
        scheme = self.headers.get("X-Forwarded-Proto", "http")
        expected = f"{scheme}://{host}"
        return origin == expected

    def cookies(self) -> SimpleCookie:
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            pass
        return c

    def session_token(self) -> str:
        morsel = self.cookies().get("cleinfy_session")
        return morsel.value if morsel else ""

    def session_user(self):
        token = self.session_token()
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        session = next((s for s in db["sessions"] if hmac.compare_digest(str(s.get("tokenHash") or ""), token_hash)), None)
        if not session:
            return None
        user = next((u for u in db["users"] if u.get("id") == session.get("userId")), None)
        if not user or user.get("status") != "active":
            return None
        return user

    def require_user(self):
        user = self.session_user()
        if not user:
            self.send_json(401, {"ok": False, "error": "Faça login para continuar."})
            return None
        return user

    def require_admin(self):
        user = self.require_user()
        if not user:
            return None
        if user.get("role") != "admin":
            self.send_json(403, {"ok": False, "error": "Acesso restrito ao administrador."})
            return None
        return user

    def require_staff(self):
        user = self.require_user()
        if not user:
            return None
        if user.get("role") not in {"admin", "moderator"}:
            self.send_json(403, {"ok": False, "error": "Acesso restrito à equipe autorizada."})
            return None
        return user

    def require_moderator(self):
        user = self.require_user()
        if not user:
            return None
        if user.get("role") != "moderator":
            self.send_json(403, {"ok": False, "error": "Acesso restrito ao moderador/revendedor."})
            return None
        return user

    def create_session(self, user: dict):
        token = secrets.token_urlsafe(32)
        db["sessions"] = [s for s in db["sessions"] if s.get("userId") != user["id"]][-2000:]
        db["sessions"].append({"id": make_id("ses"), "userId": user["id"], "tokenHash": hashlib.sha256(token.encode()).hexdigest(), "createdAt": now_iso()})
        persist()
        secure = self.headers.get("X-Forwarded-Proto", "http") == "https"
        cookie = f"cleinfy_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_DAYS*86400}"
        if secure:
            cookie += "; Secure"
        return ("Set-Cookie", cookie)

    def clear_session(self):
        token = self.session_token()
        if token:
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            with DB_LOCK:
                db["sessions"] = [s for s in db["sessions"] if not hmac.compare_digest(str(s.get("tokenHash") or ""), token_hash)]
                persist()
        secure = self.headers.get("X-Forwarded-Proto", "http") == "https"
        cookie = "cleinfy_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        if secure:
            cookie += "; Secure"
        return ("Set-Cookie", cookie)

    def target_user(self, actor, requested_id):
        if not requested_id or requested_id == actor.get("id"):
            return actor
        if actor.get("role") != "admin":
            return None
        return next((u for u in db["users"] if u.get("id") == requested_id), None)

    def consume_credit(self, user, amount: int, description: str):
        if user.get("role") == "admin":
            return True, None
        amount = max(1, int(amount))
        balance = int(user.get("credits") or 0)
        if balance < amount:
            return False, balance
        user["credits"] = balance - amount
        ledger(user["id"], -amount, "usage", description, user["id"])
        persist()
        return True, user["credits"]

    def do_HEAD(self):
        self.route()

    def do_GET(self):
        self.route()

    def do_POST(self):
        self.route()

    def do_PUT(self):
        self.route()

    def do_PATCH(self):
        self.route()

    def do_DELETE(self):
        self.route()

    def route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        method = self.command

        if method not in {"GET", "HEAD"} and not self.same_origin_ok():
            return self.send_json(403, {"ok": False, "error": "Origem da solicitação inválida."})

        if path == "/health":
            return self.send_json(200, {"ok": True, "build": BUILD, "storage": STORAGE_KIND, "ownerReady": owner_ready(), "facebookGroupsOnly": True, "groupNetworks": ["Facebook", "WhatsApp", "Telegram"], "strictGroupLinks": True, "searchConfigured": bool(SEARXNG_URL) or DIRECT_SEARCH_ENABLED, "searchFallback": DIRECT_SEARCH_ENABLED, "searchProviders": list(DIRECT_SEARCH_PROVIDERS), "commercialReady": True, "opportunityCenter": True, "savedSearches": True, "collections": True, "linkCheck": True, "searchReliability": "14.8", "searchCache": True})

        if path.startswith("/api/"):
            return self.route_api(path, query, method)

        if path.startswith("/proposta/"):
            return self.serve_proposal(path)

        return self.serve_static(path)

    def route_api(self, p, query, method):
        if p == "/api/bootstrap" and method == "GET":
            user = self.session_user()
            include_data = (query.get("includeData") or [""])[0] == "1"
            result = {
                "ok": True,
                "authenticated": bool(user),
                "user": public_user(user),
                "setup": {"needsSetup": not owner_ready(), "adminCount": sum(1 for u in db["users"] if u.get("role") == "admin"), "moderatorCount": sum(1 for u in db["users"] if u.get("role") == "moderator"), "userCount": len(db["users"])},
            }
            if user and include_data:
                result["data"] = db["userData"].get(user["id"])
                result["target"] = public_user(user)
            return self.send_json(200, result)

        if p == "/api/setup/status" and method == "GET":
            return self.send_json(200, {"ok": True, "needsSetup": not owner_ready(), "adminCount": sum(1 for u in db["users"] if u.get("role") == "admin"), "moderatorCount": sum(1 for u in db["users"] if u.get("role") == "moderator"), "userCount": len(db["users"]), "ownerReady": owner_ready()})

        if p == "/api/auth/register" and method == "POST":
            body = self.parse_json_body()
            name = clean_text(body.get("name"), 80)
            login = clean_login(body.get("login"))
            password = str(body.get("password") or "")
            # Evita que tentativas em um login bloqueiem todos os outros usuários do mesmo IP.
            if self.limited(f"register-login:{login or 'invalid'}", 8, 900) or self.limited("register-ip", 30, 900):
                return self.send_json(429, {"ok": False, "error": "Muitas tentativas. Tente novamente mais tarde."})
            with DB_LOCK:
                if not db["settings"].get("registrationOpen", True):
                    return self.send_json(403, {"ok": False, "error": "Novos cadastros estão temporariamente fechados."})
                if len(name) < 2:
                    return self.send_json(400, {"ok": False, "error": "Informe seu nome ou empresa."})
                if not valid_login(login):
                    return self.send_json(400, {"ok": False, "error": "Login deve ter 3 a 40 caracteres: letras, números, ponto, traço ou _."})
                if len(password) < 8:
                    return self.send_json(400, {"ok": False, "error": "A senha precisa ter pelo menos 8 caracteres."})
                if any(clean_login(u.get("login")) == login for u in db["users"]):
                    base = re.sub(r"[^a-z0-9._-]+", ".", login).strip("._-") or "usuario"
                    suggestions = []
                    for suffix in (".adm", ".mod", ".2", ".novo"):
                        candidate = clean_login((base + suffix)[:40])
                        if valid_login(candidate) and not any(clean_login(u.get("login")) == candidate for u in db["users"]):
                            suggestions.append(candidate)
                    return self.send_json(409, {"ok": False, "code": "LOGIN_TAKEN", "error": "Esse login já existe. Escolha outro login único.", "suggestions": suggestions[:3]})
                salt, pw_hash = hash_password(password)
                credits = max(0, int(db["settings"].get("trialCredits") or 0))
                user = {"id": make_id("usr"), "name": name, "login": login, "passwordHash": pw_hash, "passwordSalt": salt, "role": "user", "status": "active", "credits": credits, "createdAt": now_iso(), "lastLoginAt": None, "createdBy": None}
                db["users"].append(user)
                if credits:
                    ledger(user["id"], credits, "trial", "Créditos iniciais", user["id"])
                audit(user["id"], "account_registered", user["id"], f"Nova conta @{login}")
                # Regra obrigatória: cadastro NUNCA cria sessão/loga automaticamente.
                persist()
            return self.send_json(201, {"ok": True, "user": public_user(user)}, extra_headers=[self.clear_session()])

        if p == "/api/auth/login" and method == "POST":
            body = self.parse_json_body()
            login = clean_login(body.get("login"))
            password = str(body.get("password") or "")
            # Rate limit por login + um teto amplo por IP. Um usuário não trava os demais.
            if self.limited(f"login-user:{login or 'invalid'}", 20, 900) or self.limited("login-ip", 100, 900):
                return self.send_json(429, {"ok": False, "error": "Muitas tentativas. Aguarde alguns minutos."})
            with DB_LOCK:
                user = next((u for u in db["users"] if clean_login(u.get("login")) == login), None)
                if not user or not verify_password(password, user):
                    return self.send_json(401, {"ok": False, "error": "Login ou senha incorretos."})
                if user.get("status") != "active":
                    return self.send_json(403, {"ok": False, "error": "Sua conta está bloqueada. Fale com o suporte."})
                user["lastLoginAt"] = now_iso()
                cookie = self.create_session(user)
            return self.send_json(200, {"ok": True, "user": public_user(user)}, extra_headers=[cookie])

        if p == "/api/auth/logout" and method == "POST":
            return self.send_json(200, {"ok": True}, extra_headers=[self.clear_session()])

        if p == "/api/me" and method == "GET":
            user = self.session_user()
            s = db["settings"]
            return self.send_json(200, {"ok": True, "authenticated": bool(user), "user": public_user(user), "settings": {"contactName": s.get("contactName"), "contactPhone": s.get("contactPhone"), "contactDisplay": s.get("contactDisplay")}})

        if p == "/api/account/profile" and method == "PATCH":
            user = self.require_user()
            if not user:
                return
            body = self.parse_json_body()
            name = clean_text(body.get("name"), 80)
            login = clean_login(body.get("login"))
            with DB_LOCK:
                if len(name) < 2 or not valid_login(login):
                    return self.send_json(400, {"ok": False, "error": "Nome ou login inválido."})
                if any(u.get("id") != user["id"] and clean_login(u.get("login")) == login for u in db["users"]):
                    return self.send_json(409, {"ok": False, "error": "Esse login já está em uso."})
                if clean_login(user.get("login")) == OWNER_LOGIN and login != OWNER_LOGIN:
                    return self.send_json(400, {"ok": False, "error": "O login da conta proprietária não pode ser alterado aqui."})
                user["name"] = name
                user["login"] = login
                persist()
            return self.send_json(200, {"ok": True, "user": public_user(user)})

        if p == "/api/account/password" and method == "POST":
            user = self.require_user()
            if not user:
                return
            body = self.parse_json_body()
            current = str(body.get("currentPassword") or "")
            new = str(body.get("newPassword") or "")
            if len(new) < 8:
                return self.send_json(400, {"ok": False, "error": "A nova senha precisa ter pelo menos 8 caracteres."})
            with DB_LOCK:
                if not verify_password(current, user):
                    return self.send_json(401, {"ok": False, "error": "Senha atual incorreta."})
                salt, pw_hash = hash_password(new)
                user["passwordSalt"] = salt
                user["passwordHash"] = pw_hash
                db["sessions"] = [s for s in db["sessions"] if s.get("userId") != user["id"]]
                persist()
            return self.send_json(200, {"ok": True}, extra_headers=[self.clear_session()])

        if p == "/api/data" and method == "GET":
            user = self.require_user()
            if not user:
                return
            requested = (query.get("userId") or [None])[0]
            with DB_LOCK:
                target = self.target_user(user, requested)
                if not target:
                    return self.send_json(403, {"ok": False, "error": "Sem permissão para estes dados."})
                return self.send_json(200, {"ok": True, "data": db["userData"].get(target["id"]), "target": public_user(target)})

        if p == "/api/data" and method == "PUT":
            user = self.require_user()
            if not user:
                return
            requested = (query.get("userId") or [None])[0]
            body = self.parse_json_body()
            if not isinstance(body.get("data"), dict):
                return self.send_json(400, {"ok": False, "error": "Dados inválidos."})
            encoded = json.dumps(body["data"], ensure_ascii=False)
            if len(encoded.encode("utf-8")) > 1_500_000:
                return self.send_json(413, {"ok": False, "error": "Dados da conta excederam o limite permitido."})
            with DB_LOCK:
                target = self.target_user(user, requested)
                if not target:
                    return self.send_json(403, {"ok": False, "error": "Sem permissão para estes dados."})
                db["userData"][target["id"]] = body["data"]
                persist()
            return self.send_json(200, {"ok": True, "savedAt": now_iso()})

        if p == "/api/search/groups" and method in {"GET", "POST"}:
            user = self.require_user()
            if not user:
                return
            if self.limited(f"radar-{user['id']}", 60, 300):
                return self.send_json(429, {"ok": False, "error": "Muitas buscas seguidas. Aguarde um pouco."})
            body = self.parse_json_body() if method == "POST" else {}
            niche = clean_text(body.get("niche") if method == "POST" else (query.get("niche") or [""])[0], 100)
            city = clean_text(body.get("city") if method == "POST" else (query.get("city") or [""])[0], 100)
            network = normalize_group_network(body.get("network") if method == "POST" else (query.get("network") or ["facebook"])[0])
            try:
                start_page = max(1, min(200, int(body.get("page") if method == "POST" else (query.get("page") or ["1"])[0])))
            except Exception:
                start_page = 1
            seen_urls = body.get("seenUrls") if isinstance(body.get("seenUrls"), list) else []
            seen_urls = [str(x)[:500] for x in seen_urls[:250]]
            if len(niche) < 2:
                return self.send_json(400, {"ok": False, "error": "Digite o nicho ou assunto."})
            if user.get("role") != "admin" and int(user.get("credits") or 0) < 1:
                return self.send_json(402, {"ok": False, "code": "NO_CREDITS", "error": "Créditos insuficientes.", "credits": int(user.get("credits") or 0)})
            try:
                results, next_page, has_more, scanned = search_public_groups(
                    network, niche, city, start_page=start_page,
                    pages_per_query=4, limit=10, exclude_urls=seen_urls
                )
            except RuntimeError as exc:
                return self.send_json(503, {"ok": False, "error": str(exc), "retryable": True})
            with DB_LOCK:
                ok, balance = self.consume_credit(user, 1, f"Radar {group_network_label(network)}: {niche} · lote {start_page}")
                if not ok:
                    return self.send_json(402, {"ok": False, "code": "NO_CREDITS", "error": "Créditos insuficientes.", "credits": balance})
                metrics = db.setdefault("metrics", {"radarSearches": 0, "searchesByNetwork": {"facebook": 0, "whatsapp": 0, "telegram": 0}})
                metrics["radarSearches"] = int(metrics.get("radarSearches") or 0) + 1
                by_network = metrics.setdefault("searchesByNetwork", {})
                by_network[network] = int(by_network.get(network) or 0) + 1
                persist()
            return self.send_json(200, {
                "ok": True,
                "network": group_network_label(network),
                "groupsOnly": True,
                "batchSize": 10,
                "results": results,
                "nextPage": next_page,
                "hasMore": has_more,
                "scanned": scanned,
                "excluded": len(seen_urls),
                "credits": None if user.get("role") == "admin" else int(user.get("credits") or 0),
            })

        if p == "/api/credits/history" and method == "GET":
            user = self.require_user()
            if not user:
                return
            rows = [dict(x) for x in db["ledger"] if x.get("userId") == user.get("id")]
            rows.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
            return self.send_json(200, {"ok": True, "ledger": rows[:80]})

        if p == "/api/groups/check" and method == "POST":
            user = self.require_user()
            if not user:
                return
            body = self.parse_json_body()
            network = normalize_group_network(body.get("network"))
            ok, canonical = canonical_group_url(network, body.get("url"))
            if not ok:
                return self.send_json(400, {"ok": False, "error": "Link de grupo inválido."})
            status = "Não verificado"
            http_status = None
            try:
                req = urllib.request.Request(canonical, headers={"User-Agent": "Mozilla/5.0 Cleinfy-LinkCheck/14.8", "Accept": "text/html,*/*"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    http_status = int(getattr(resp, "status", 200) or 200)
                status = "Ativo" if 200 <= http_status < 400 else "Protegido"
            except urllib.error.HTTPError as exc:
                http_status = exc.code
                if exc.code in {404, 410}:
                    status = "Quebrado"
                elif exc.code in {401, 403, 429}:
                    status = "Protegido"
                else:
                    status = "Instável"
            except Exception:
                status = "Instável"
            return self.send_json(200, {"ok": True, "status": status, "httpStatus": http_status, "url": canonical})

        if p == "/api/credits/packages" and method == "GET":
            user = self.require_user()
            if not user:
                return
            return self.send_json(200, {"ok": True, "credits": None if user.get("role") == "admin" else int(user.get("credits") or 0), "unlimited": user.get("role") == "admin", "packages": db["settings"]["packages"]})

        if p == "/api/credits/use" and method == "POST":
            user = self.require_user()
            if not user:
                return
            body = self.parse_json_body()
            try:
                amount = max(1, min(1000, int(float(body.get("amount") or 1))))
            except Exception:
                amount = 1
            description = clean_text(body.get("description") or "Uso de recurso", 180)
            with DB_LOCK:
                ok, balance = self.consume_credit(user, amount, description)
            if not ok:
                return self.send_json(402, {"ok": False, "code": "NO_CREDITS", "error": "Créditos insuficientes.", "credits": balance})
            return self.send_json(200, {"ok": True, "unlimited": user.get("role") == "admin", "credits": balance})

        if p == "/api/credits/order" and method == "POST":
            user = self.require_user()
            if not user:
                return
            body = self.parse_json_body()
            pack = next((x for x in db["settings"]["packages"] if x.get("id") == body.get("packageId")), None)
            if not pack:
                return self.send_json(404, {"ok": False, "error": "Pacote não encontrado."})
            order = {"id": make_id("ord"), "userId": user["id"], "packageId": pack["id"], "credits": int(pack["credits"]), "price": float(pack["price"]), "label": pack["label"], "status": "pending", "createdAt": now_iso(), "reviewedAt": None, "reviewedBy": None}
            with DB_LOCK:
                db["orders"].insert(0, order)
                audit(user["id"], "credit_order_created", user["id"], f"{pack['credits']} créditos · R$ {pack['price']:.2f}")
                persist()
            text = urllib.parse.quote(f"Olá {db['settings']['contactName']}, solicitei {pack['credits']} créditos na Cleinfy. Pedido: {order['id']}")
            wa = f"https://wa.me/{db['settings']['contactPhone']}?text={text}"
            return self.send_json(201, {"ok": True, "order": order, "whatsapp": wa})

        if p == "/api/orders/me" and method == "GET":
            user = self.require_user()
            if not user:
                return
            return self.send_json(200, {"ok": True, "orders": [o for o in db["orders"] if o.get("userId") == user["id"]][:30], "ledger": [l for l in db["ledger"] if l.get("userId") == user["id"]][:50]})

        # Painel do moderador/revendedor: usa apenas a própria carteira e nunca cria créditos.
        if p == "/api/reseller/summary" and method == "GET":
            moderator = self.require_moderator()
            if not moderator:
                return
            transfers = [t for t in db["transfers"] if t.get("moderatorId") == moderator["id"]]
            today = datetime.now(timezone.utc).date().isoformat()
            return self.send_json(200, {"ok": True, "summary": {
                "credits": int(moderator.get("credits") or 0),
                "clients": sum(1 for u in db["users"] if u.get("role") == "user" and u.get("status") == "active"),
                "transfers": len(transfers),
                "transferredCredits": sum(int(t.get("credits") or 0) for t in transfers),
                "todayTransferred": sum(int(t.get("credits") or 0) for t in transfers if str(t.get("createdAt") or "").startswith(today)),
            }})

        if p == "/api/reseller/users" and method == "GET":
            moderator = self.require_moderator()
            if not moderator:
                return
            users = [public_user(u) for u in db["users"] if u.get("role") == "user"]
            return self.send_json(200, {"ok": True, "users": users})

        if p == "/api/reseller/transfers" and method == "GET":
            moderator = self.require_moderator()
            if not moderator:
                return
            items = []
            for transfer in [t for t in db["transfers"] if t.get("moderatorId") == moderator["id"]][:200]:
                x = dict(transfer)
                x["user"] = public_user(next((u for u in db["users"] if u.get("id") == transfer.get("userId")), None))
                items.append(x)
            return self.send_json(200, {"ok": True, "transfers": items})

        if p == "/api/reseller/transfer" and method == "POST":
            moderator = self.require_moderator()
            if not moderator:
                return
            if self.limited(f"reseller-transfer-{moderator['id']}", 60, 300):
                return self.send_json(429, {"ok": False, "error": "Muitas transferências seguidas. Aguarde um pouco."})
            body = self.parse_json_body()
            target_id = clean_text(body.get("userId"), 100)
            try:
                amount = int(float(body.get("credits") or 0))
            except Exception:
                amount = 0
            if amount < 1 or amount > 100_000:
                return self.send_json(400, {"ok": False, "error": "Informe de 1 a 100.000 créditos."})
            with DB_LOCK:
                target = next((u for u in db["users"] if u.get("id") == target_id), None)
                if not target or target.get("role") != "user":
                    return self.send_json(404, {"ok": False, "error": "Cliente não encontrado."})
                if target.get("status") != "active":
                    return self.send_json(409, {"ok": False, "error": "A conta do cliente está bloqueada."})
                balance = int(moderator.get("credits") or 0)
                if balance < amount:
                    return self.send_json(402, {"ok": False, "code": "NO_CREDITS", "error": "Sua carteira de revenda não tem créditos suficientes.", "credits": balance})
                moderator["credits"] = balance - amount
                target["credits"] = int(target.get("credits") or 0) + amount
                transfer = {
                    "id": make_id("trf"), "moderatorId": moderator["id"], "userId": target["id"],
                    "credits": amount, "createdAt": now_iso(),
                }
                db["transfers"].insert(0, transfer)
                del db["transfers"][5000:]
                ledger(moderator["id"], -amount, "reseller_transfer_out", f"Repasse para {target.get('login')}", moderator["id"])
                ledger(target["id"], amount, "reseller_transfer_in", f"Créditos recebidos de {moderator.get('login')}", moderator["id"])
                audit(moderator["id"], "reseller_transfer", target["id"], f"Repasse de {amount} créditos")
                persist()
            return self.send_json(200, {"ok": True, "transfer": transfer, "credits": int(moderator.get("credits") or 0), "target": public_user(target)})

        if p == "/api/admin/summary" and method == "GET":
            admin = self.require_admin()
            if not admin:
                return
            clients = [u for u in db["users"] if u.get("role") == "user"]
            moderators = [u for u in db["users"] if u.get("role") == "moderator"]
            admins = [u for u in db["users"] if u.get("role") == "admin"]
            pending = [o for o in db["orders"] if o.get("status") == "pending"]
            approved = [o for o in db["orders"] if o.get("status") == "approved"]
            total_records = sum(sum(user_data_stats(d).values()) for d in db["userData"].values())
            return self.send_json(200, {"ok": True, "summary": {
                "users": len(db["users"]),
                "clients": len(clients),
                "activeUsers": sum(1 for u in clients if u.get("status") == "active"),
                "admins": len(admins),
                "moderators": len(moderators),
                "pendingOrders": len(pending),
                "pendingValue": round(sum(float(o.get("price") or 0) for o in pending), 2),
                "approvedRevenue": round(sum(float(o.get("price") or 0) for o in approved), 2),
                "totalCredits": sum(int(u.get("credits") or 0) for u in db["users"] if u.get("role") != "admin"),
                "clientCredits": sum(int(u.get("credits") or 0) for u in clients),
                "moderatorCredits": sum(int(u.get("credits") or 0) for u in moderators),
                "transferredCredits": sum(int(t.get("credits") or 0) for t in db["transfers"]),
                "dataRecords": total_records,
                "radarSearches": int(db.get("metrics", {}).get("radarSearches") or 0),
                "searchesByNetwork": db.get("metrics", {}).get("searchesByNetwork", {}),
                "searchConfigured": bool(SEARXNG_URL) or DIRECT_SEARCH_ENABLED,
                "storage": STORAGE_KIND,
                "build": BUILD,
                "resellerRanking": [
                    {"id": u.get("id"), "name": u.get("name"), "login": u.get("login"), "credits": sum(int(t.get("credits") or 0) for t in db["transfers"] if t.get("moderatorId") == u.get("id"))}
                    for u in sorted(moderators, key=lambda m: sum(int(t.get("credits") or 0) for t in db["transfers"] if t.get("moderatorId") == m.get("id")), reverse=True)
                ][:10],
            }})

        if p == "/api/admin/users" and method == "GET":
            admin = self.require_admin()
            if not admin:
                return
            users = [dict(public_user(u), stats=user_data_stats(db["userData"].get(u["id"]))) for u in db["users"]]
            return self.send_json(200, {"ok": True, "users": users})

        if p == "/api/admin/staff" and method == "GET":
            admin = self.require_admin()
            if not admin:
                return
            staff = [public_user(u) for u in db["users"] if u.get("role") in {"admin", "moderator"}]
            return self.send_json(200, {"ok": True, "staff": staff, "canCreateAdmin": is_owner_user(admin)})

        if p == "/api/admin/staff/check-login" and method == "GET":
            admin = self.require_admin()
            if not admin:
                return
            login = clean_login((query.get("login") or [""])[0])
            if not valid_login(login):
                return self.send_json(200, {"ok": True, "available": False, "valid": False})
            exists = any(clean_login(u.get("login")) == login for u in db["users"])
            return self.send_json(200, {"ok": True, "available": not exists, "valid": True})

        if p == "/api/admin/staff" and method == "POST":
            admin = self.require_admin()
            if not admin:
                return
            body = self.parse_json_body()
            role = str(body.get("role") or "moderator").lower()
            if role not in {"admin", "moderator"}:
                return self.send_json(400, {"ok": False, "error": "Tipo de acesso inválido."})
            if role == "admin" and not is_owner_user(admin):
                return self.send_json(403, {"ok": False, "error": "Somente o administrador proprietário pode criar outro ADM."})
            name = clean_text(body.get("name"), 80)
            login = clean_login(body.get("login"))
            password = str(body.get("password") or "")
            try:
                initial_credits = max(0, min(1_000_000, int(float(body.get("initialCredits") or 0)))) if role == "moderator" else 0
            except Exception:
                initial_credits = 0
            if len(name) < 2 or not valid_login(login):
                return self.send_json(400, {"ok": False, "error": "Nome ou login inválido."})
            if len(password) < 8:
                return self.send_json(400, {"ok": False, "error": "A senha precisa ter pelo menos 8 caracteres."})
            with DB_LOCK:
                if any(clean_login(u.get("login")) == login for u in db["users"]):
                    base = re.sub(r"[^a-z0-9._-]+", ".", login).strip("._-") or "usuario"
                    suggestions = []
                    for suffix in (".adm", ".mod", ".2", ".novo"):
                        candidate = clean_login((base + suffix)[:40])
                        if valid_login(candidate) and not any(clean_login(u.get("login")) == candidate for u in db["users"]):
                            suggestions.append(candidate)
                    return self.send_json(409, {"ok": False, "code": "LOGIN_TAKEN", "error": "Esse login já existe. Escolha outro login único.", "suggestions": suggestions[:3]})
                salt, pw_hash = hash_password(password)
                staff = {
                    "id": make_id("usr"), "name": name, "login": login,
                    "passwordHash": pw_hash, "passwordSalt": salt,
                    "role": role, "status": "active", "credits": initial_credits,
                    "createdAt": now_iso(), "lastLoginAt": None, "createdBy": admin["id"],
                }
                db["users"].append(staff)
                if initial_credits:
                    ledger(staff["id"], initial_credits, "admin_staff_credit", "Carteira inicial do moderador", admin["id"])
                audit(admin["id"], "staff_created", staff["id"], f"Criado {role_label(role)} @{login}")
                persist()
            return self.send_json(201, {"ok": True, "user": public_user(staff)})

        m = re.fullmatch(r"/api/admin/users/([^/]+)", p)
        if m and method == "PATCH":
            admin = self.require_admin()
            if not admin:
                return
            body = self.parse_json_body()
            with DB_LOCK:
                target = next((u for u in db["users"] if u.get("id") == m.group(1)), None)
                if not target:
                    return self.send_json(404, {"ok": False, "error": "Conta não encontrada."})
                actor_is_owner = is_owner_user(admin)
                target_is_owner = is_owner_user(target)
                if target_is_owner and target.get("id") != admin.get("id"):
                    return self.send_json(403, {"ok": False, "error": "A conta proprietária é protegida."})
                if target.get("role") == "admin" and not actor_is_owner and target.get("id") != admin.get("id"):
                    return self.send_json(403, {"ok": False, "error": "Somente o proprietário pode alterar outro administrador."})
                changes = []
                if "name" in body:
                    name = clean_text(body.get("name"), 80)
                    if len(name) < 2:
                        return self.send_json(400, {"ok": False, "error": "Nome inválido."})
                    if name != target.get("name"):
                        target["name"] = name
                        changes.append("nome")
                if "login" in body:
                    login = clean_login(body.get("login"))
                    if target_is_owner and login != OWNER_LOGIN:
                        return self.send_json(400, {"ok": False, "error": "O login proprietário não pode ser alterado."})
                    if not valid_login(login) or any(u.get("id") != target["id"] and clean_login(u.get("login")) == login for u in db["users"]):
                        return self.send_json(400, {"ok": False, "error": "Login inválido ou já usado."})
                    if login != clean_login(target.get("login")):
                        target["login"] = login
                        changes.append("login")
                if "role" in body:
                    role = str(body.get("role") or "").lower()
                    if role not in {"admin", "moderator", "user"}:
                        return self.send_json(400, {"ok": False, "error": "Tipo de conta inválido."})
                    if target_is_owner and role != "admin":
                        return self.send_json(400, {"ok": False, "error": "O proprietário precisa continuar como administrador."})
                    if target.get("id") == admin.get("id") and role != "admin":
                        return self.send_json(400, {"ok": False, "error": "Você não pode remover seu próprio acesso administrativo."})
                    if (role == "admin" or target.get("role") == "admin") and not actor_is_owner:
                        return self.send_json(403, {"ok": False, "error": "Somente o proprietário pode promover ou rebaixar administradores."})
                    if role != target.get("role"):
                        old_role = target.get("role")
                        target["role"] = role
                        if role == "admin":
                            old_balance = int(target.get("credits") or 0)
                            target["credits"] = 0
                            if old_balance:
                                ledger(target["id"], -old_balance, "role_change", "Saldo zerado ao virar administrador ilimitado", admin["id"])
                        changes.append(f"tipo {old_role}->{role}")
                if "status" in body:
                    status = str(body.get("status"))
                    if status not in {"active", "blocked"}:
                        return self.send_json(400, {"ok": False, "error": "Status inválido."})
                    if target_is_owner and status != "active":
                        return self.send_json(400, {"ok": False, "error": "A conta proprietária não pode ser bloqueada."})
                    if target.get("id") == admin.get("id") and status != "active":
                        return self.send_json(400, {"ok": False, "error": "Você não pode bloquear sua própria conta."})
                    if status != target.get("status"):
                        target["status"] = status
                        changes.append("status")
                    if status == "blocked":
                        db["sessions"] = [sess for sess in db["sessions"] if sess.get("userId") != target["id"]]
                if "creditsDelta" in body:
                    if target.get("role") == "admin":
                        return self.send_json(400, {"ok": False, "error": "Administradores usam o sistema sem limite e não possuem carteira."})
                    try:
                        delta = int(float(body.get("creditsDelta") or 0))
                    except Exception:
                        delta = 0
                    delta = max(-1_000_000, min(1_000_000, delta))
                    old = int(target.get("credits") or 0)
                    new_value = max(0, old + delta)
                    actual_delta = new_value - old
                    target["credits"] = new_value
                    if actual_delta:
                        ledger(target["id"], actual_delta, "admin_adjust", "Ajuste manual de créditos pelo ADM", admin["id"])
                        changes.append(f"créditos {actual_delta:+d}")
                if "setCredits" in body:
                    if target.get("role") == "admin":
                        return self.send_json(400, {"ok": False, "error": "Administradores usam o sistema sem limite e não possuem carteira."})
                    try:
                        new_value = max(0, min(1_000_000, int(float(body.get("setCredits") or 0))))
                    except Exception:
                        return self.send_json(400, {"ok": False, "error": "Saldo inválido."})
                    old = int(target.get("credits") or 0)
                    actual_delta = new_value - old
                    target["credits"] = new_value
                    if actual_delta:
                        ledger(target["id"], actual_delta, "admin_set", "Saldo definido pelo administrador", admin["id"])
                        changes.append(f"saldo {old}->{new_value}")
                if body.get("password"):
                    password = str(body.get("password"))
                    if len(password) < 8:
                        return self.send_json(400, {"ok": False, "error": "Senha precisa ter pelo menos 8 caracteres."})
                    salt, pw_hash = hash_password(password)
                    target["passwordSalt"] = salt
                    target["passwordHash"] = pw_hash
                    db["sessions"] = [sess for sess in db["sessions"] if sess.get("userId") != target["id"]]
                    changes.append("senha redefinida")
                if changes:
                    audit(admin["id"], "user_updated", target["id"], ", ".join(changes))
                persist()
            return self.send_json(200, {"ok": True, "user": public_user(target)})

        m = re.fullmatch(r"/api/admin/users/([^/]+)/reset-password", p)
        if m and method == "POST":
            admin = self.require_admin()
            if not admin:
                return
            with DB_LOCK:
                target = next((u for u in db["users"] if u.get("id") == m.group(1)), None)
                if not target:
                    return self.send_json(404, {"ok": False, "error": "Conta não encontrada."})
                if is_owner_user(target) and target.get("id") != admin.get("id"):
                    return self.send_json(403, {"ok": False, "error": "A senha da conta proprietária só pode ser alterada pelo próprio proprietário."})
                if target.get("role") == "admin" and not is_owner_user(admin) and target.get("id") != admin.get("id"):
                    return self.send_json(403, {"ok": False, "error": "Somente o proprietário pode redefinir a senha de outro administrador."})
                temporary_password = make_temporary_password()
                salt, pw_hash = hash_password(temporary_password)
                target["passwordSalt"] = salt
                target["passwordHash"] = pw_hash
                db["sessions"] = [sess for sess in db["sessions"] if sess.get("userId") != target["id"]]
                audit(admin["id"], "password_reset", target["id"], "Senha temporária gerada; sessões antigas encerradas")
                persist()
            # A senha não é salva em texto e só é devolvida nesta resposta.
            return self.send_json(200, {"ok": True, "temporaryPassword": temporary_password, "user": public_user(target)})

        m = re.fullmatch(r"/api/admin/users/([^/]+)", p)
        if m and method == "DELETE":
            admin = self.require_admin()
            if not admin:
                return
            with DB_LOCK:
                target = next((u for u in db["users"] if u.get("id") == m.group(1)), None)
                if not target:
                    return self.send_json(404, {"ok": False, "error": "Conta não encontrada."})
                if is_owner_user(target):
                    return self.send_json(400, {"ok": False, "error": "A conta proprietária não pode ser excluída."})
                if target.get("id") == admin.get("id"):
                    return self.send_json(400, {"ok": False, "error": "Você não pode excluir sua própria conta."})
                if target.get("role") == "admin" and not is_owner_user(admin):
                    return self.send_json(403, {"ok": False, "error": "Somente o proprietário pode excluir outro administrador."})
                snapshot = {"id": target.get("id"), "name": target.get("name"), "login": target.get("login"), "role": target.get("role")}
                balance = int(target.get("credits") or 0)
                if balance:
                    ledger(target["id"], -balance, "account_deleted", "Saldo encerrado na exclusão da conta", admin["id"])
                db["sessions"] = [sess for sess in db["sessions"] if sess.get("userId") != target["id"]]
                db["userData"].pop(target["id"], None)
                # Pedidos ainda pendentes não devem permanecer aprováveis após a conta deixar de existir.
                for order in db["orders"]:
                    if order.get("userId") == target["id"] and order.get("status") == "pending":
                        order["status"] = "rejected"
                        order["reviewedAt"] = now_iso()
                        order["reviewedBy"] = admin["id"]
                        order["reviewReason"] = "Conta excluída"
                db["users"] = [u for u in db["users"] if u.get("id") != target["id"]]
                audit(admin["id"], "account_deleted", target["id"], f"Conta @{snapshot['login']} excluída")
                persist()
            return self.send_json(200, {"ok": True, "deleted": snapshot})

        if p == "/api/admin/orders" and method == "GET":
            admin = self.require_admin()
            if not admin:
                return
            # Sempre global: pedidos de clientes e moderadores, independentemente da conta que está aberta no painel.
            pending = [o for o in db["orders"] if o.get("status") == "pending"]
            done = [o for o in db["orders"] if o.get("status") != "pending"]
            ordered = sorted(pending, key=lambda o: str(o.get("createdAt") or ""), reverse=True) + sorted(done, key=lambda o: str(o.get("createdAt") or ""), reverse=True)
            orders = []
            for o in ordered[:300]:
                x = dict(o)
                x["user"] = public_user(next((u for u in db["users"] if u.get("id") == o.get("userId")), None))
                x["reviewer"] = public_user(next((u for u in db["users"] if u.get("id") == o.get("reviewedBy")), None))
                orders.append(x)
            return self.send_json(200, {"ok": True, "orders": orders, "pendingCount": len(pending)})

        m = re.fullmatch(r"/api/admin/orders/([^/]+)/(approve|reject)", p)
        if m and method == "POST":
            admin = self.require_admin()
            if not admin:
                return
            with DB_LOCK:
                order = next((o for o in db["orders"] if o.get("id") == m.group(1)), None)
                if not order:
                    return self.send_json(404, {"ok": False, "error": "Pedido não encontrado."})
                if order.get("status") != "pending":
                    return self.send_json(409, {"ok": False, "error": "Pedido já foi analisado."})
                target = next((u for u in db["users"] if u.get("id") == order.get("userId")), None)
                if not target:
                    return self.send_json(409, {"ok": False, "error": "A conta deste pedido não existe mais."})
                action = m.group(2)
                order["status"] = "approved" if action == "approve" else "rejected"
                order["reviewedAt"] = now_iso()
                order["reviewedBy"] = admin["id"]
                if action == "approve" and target.get("role") != "admin":
                    amount = int(order.get("credits") or 0)
                    target["credits"] = int(target.get("credits") or 0) + amount
                    ledger(target["id"], amount, "purchase", f"Pedido {order['id']} aprovado", admin["id"])
                audit(admin["id"], f"credit_order_{action}", target["id"], f"Pedido {order['id']} · {order.get('credits')} créditos")
                persist()
            return self.send_json(200, {"ok": True, "order": order, "target": public_user(target)})

        if p == "/api/admin/ledger" and method == "GET":
            admin = self.require_admin()
            if not admin:
                return
            items = []
            for item in db["ledger"][:500]:
                x = dict(item)
                x["user"] = public_user(next((u for u in db["users"] if u.get("id") == item.get("userId")), None))
                x["actor"] = public_user(next((u for u in db["users"] if u.get("id") == item.get("actorUserId")), None))
                items.append(x)
            return self.send_json(200, {"ok": True, "ledger": items})

        if p == "/api/admin/audit" and method == "GET":
            admin = self.require_admin()
            if not admin:
                return
            items = []
            for item in db["audit"][:500]:
                x = dict(item)
                x["actor"] = public_user(next((u for u in db["users"] if u.get("id") == item.get("actorUserId")), None))
                x["target"] = public_user(next((u for u in db["users"] if u.get("id") == item.get("targetUserId")), None))
                items.append(x)
            return self.send_json(200, {"ok": True, "audit": items})

        if p == "/api/admin/settings" and method == "GET":
            admin = self.require_admin()
            if not admin:
                return
            return self.send_json(200, {"ok": True, "settings": db["settings"]})

        if p == "/api/admin/settings" and method == "PUT":
            admin = self.require_admin()
            if not admin:
                return
            body = self.parse_json_body()
            changed = []
            with DB_LOCK:
                if isinstance(body.get("registrationOpen"), bool):
                    db["settings"]["registrationOpen"] = body["registrationOpen"]
                    changed.append("cadastros")
                if "trialCredits" in body:
                    try:
                        db["settings"]["trialCredits"] = max(0, min(100000, int(float(body.get("trialCredits") or 0))))
                        changed.append("créditos iniciais")
                    except Exception:
                        pass
                if "contactName" in body:
                    db["settings"]["contactName"] = clean_text(body.get("contactName"), 80) or "Uagner"
                    changed.append("contato")
                if "contactPhone" in body:
                    db["settings"]["contactPhone"] = re.sub(r"\D", "", clean_text(body.get("contactPhone"), 30)) or "5521975956842"
                    changed.append("telefone")
                if "contactDisplay" in body:
                    db["settings"]["contactDisplay"] = clean_text(body.get("contactDisplay"), 30) or "21 97595-6842"
                    changed.append("telefone exibido")
                if changed:
                    audit(admin["id"], "settings_updated", None, ", ".join(changed))
                persist()
            return self.send_json(200, {"ok": True, "settings": db["settings"]})

        if p == "/api/admin/packages" and method == "PUT":
            admin = self.require_admin()
            if not admin:
                return
            body = self.parse_json_body()
            packages = body.get("packages")
            if not isinstance(packages, list) or not 1 <= len(packages) <= 10:
                return self.send_json(400, {"ok": False, "error": "Informe de 1 a 10 pacotes."})
            next_packages = []
            ids = set()
            for raw in packages:
                if not isinstance(raw, dict):
                    return self.send_json(400, {"ok": False, "error": "Pacote inválido."})
                pack_id = re.sub(r"[^a-zA-Z0-9_-]", "", clean_text(raw.get("id") or make_id("pack"), 40))
                label = clean_text(raw.get("label"), 50)
                try:
                    credits = int(float(raw.get("credits")))
                    price = float(raw.get("price"))
                except Exception:
                    return self.send_json(400, {"ok": False, "error": "Existe um pacote inválido."})
                if not pack_id or pack_id in ids or not label or not 1 <= credits <= 1_000_000 or not 0 <= price <= 10_000_000:
                    return self.send_json(400, {"ok": False, "error": "Existe um pacote inválido."})
                ids.add(pack_id)
                next_packages.append({"id": pack_id, "label": label, "credits": credits, "price": round(price, 2)})
            with DB_LOCK:
                db["settings"]["packages"] = next_packages
                audit(admin["id"], "packages_updated", None, f"{len(next_packages)} pacotes comerciais")
                persist()
            return self.send_json(200, {"ok": True, "packages": next_packages})

        return self.send_json(404, {"ok": False, "error": "Rota da API não encontrada."})

    def serve_proposal(self, path):
        match = re.fullmatch(r"/proposta/([^/]+)", path)
        if not match:
            return self.send_text(404, "Não encontrado")
        token = match.group(1)
        with DB_LOCK:
            found = find_public("proposal", token)
            if not found:
                return self.send_text(404, public_page("Proposta não encontrada", "<div class='card'><h1>Link inválido</h1><p>Esta proposta não está disponível.</p></div>"), MIME[".html"])
            _, _, item = found
            item["openCount"] = int(item.get("openCount") or 0) + 1
            item["openedAt"] = now_iso()
            persist()
            esc = htmlmod.escape
            body = f"<div class='card'><span class='pill'>PROPOSTA {esc(str(item.get('number') or ''))}</span><h1>{esc(str(item.get('description') or 'Proposta comercial'))}</h1><p>Cliente: <b>{esc(str(item.get('client') or ''))}</b></p><div class='row'><div class='card'><span class='small'>Valor</span><h2 class='gold'>R$ {br_money(item.get('value'))}</h2></div><div class='card'><span class='small'>Validade</span><h2>{esc(str(item.get('validUntil') or '-'))}</h2></div></div><p>Situação: <span class='pill'>{esc(str(item.get('status') or 'Enviado'))}</span></p></div>"
        return self.send_text(200, public_page("Proposta", body), MIME[".html"])

    def serve_static(self, path):
        spa_paths = {"/", "/login", "/cadastro", "/cadastro-concluido", "/painel", "/admin"}
        if path in spa_paths:
            file_path = ROOT / "index.html"
        else:
            requested = urllib.parse.unquote(path).lstrip("/")
            file_path = (ROOT / requested).resolve()
            try:
                file_path.relative_to(ROOT)
            except ValueError:
                return self.send_text(403, "Acesso negado")
            if not file_path.is_file():
                return self.send_text(404, "Arquivo não encontrado")
        try:
            raw, gz, etag = cached_static(str(file_path))
        except Exception:
            return self.send_text(500, "Falha ao carregar arquivo")
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.security_headers()
            self.send_header("ETag", etag)
            self.end_headers()
            return
        suffix = file_path.suffix.lower()
        content_type = MIME.get(suffix, mimetypes.guess_type(file_path.name)[0] or "application/octet-stream")
        cache = "public, max-age=31536000, immutable" if suffix in {".css", ".js", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico"} else "no-cache"
        return self.send_bytes(200, raw, content_type, cache=cache, gzip_data=gz, etag=etag)


def main():
    cleanup_sessions()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Cleinfy V{BUILD} em http://{HOST}:{PORT} | storage={STORAGE_KIND} | facebook=grupos-only")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
