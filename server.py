import os
# RENDER BUILD: 2026-09-08 v2 - cloudscraper enabled
import sys
import json
import hmac
import hashlib
import time
import socket
import ipaddress
import threading
import subprocess
from functools import wraps
from urllib.parse import urlparse, urljoin
import certifi
import urllib3
from flask import Flask, request, jsonify, send_from_directory, make_response
from werkzeug.middleware.proxy_fix import ProxyFix
import db

# Force UTF-8 on Windows to prevent emoji encoding crashes
if sys.platform.startswith('win'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

PENDING_FILE = "pending.json"

def load_env():
    """Load .env file if python-dotenv is installed."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

load_env()

def get_admin_secret() -> str:
    """Return configured ADMIN_SECRET; fail loudly if missing or shorter than 24 characters."""
    secret = os.environ.get("ADMIN_SECRET", "").strip()
    if len(secret) < 24:
        raise RuntimeError("ADMIN_SECRET must be set and at least 24 characters long.")
    return secret

def get_webhook_verify_token() -> str:
    """Return configured WEBHOOK_VERIFY_TOKEN; fail loudly if missing."""
    token = os.environ.get("WEBHOOK_VERIFY_TOKEN", "").strip()
    if not token:
        raise RuntimeError("WEBHOOK_VERIFY_TOKEN must be set.")
    return token

def get_meta_app_secret() -> str:
    """Return configured META_APP_SECRET; fail loudly if missing."""
    secret = os.environ.get("META_APP_SECRET", "").strip()
    if not secret:
        raise RuntimeError("META_APP_SECRET must be set.")
    return secret

def verify_meta_signature(raw_body: bytes, signature_header: str, app_secret: str) -> bool:
    """Verify Meta X-Hub-Signature-256 header against raw request body using hmac.compare_digest."""
    if not app_secret or not signature_header:
        return False
    sig = signature_header.strip()
    if not sig.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        app_secret.encode("utf-8"),
        raw_body or b"",
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(sig.encode("utf-8"), expected.encode("utf-8"))

# Fail loudly at startup if required env vars are missing/invalid (unless explicitly skipped in unit test import)
if os.environ.get("EKAYAN_SKIP_STARTUP_ENV_CHECK", "false").lower() != "true":
    get_admin_secret()
    get_webhook_verify_token()
    get_meta_app_secret()
    db.get_supabase_config()

DEFAULT_ALLOWED_ORIGINS = {
    "https://ekayan-info-portal-pi.vercel.app",
    "https://ekayan-infoportal-2.onrender.com",
}

def get_allowed_origins() -> set:
    raw = os.environ.get("ALLOWED_ORIGINS", "").strip()
    if not raw:
        return DEFAULT_ALLOWED_ORIGINS
    return {o.strip().rstrip("/") for o in raw.split(",") if o.strip()}

_RATE_LOCK = threading.Lock()
_ADMIN_RATE_BUCKET = {}       # ip -> [timestamps] (30 req / 60s)
_AUTH_FAIL_BUCKET = {}        # ip -> [timestamps] (5 failed / 900s)

def _get_client_ip() -> str:
    """Return client IP resolved by ProxyFix(x_for=1), never raw X-Forwarded-For."""
    return request.remote_addr or "unknown"

def _check_rate_limit(bucket: dict, key: str, max_hits: int, window_sec: int, record_hit: bool = True) -> bool:
    now = time.monotonic()
    with _RATE_LOCK:
        hits = [t for t in bucket.get(key, []) if now - t < window_sec]
        if len(hits) >= max_hits:
            bucket[key] = hits
            return False
        if record_hit:
            hits.append(now)
        bucket[key] = hits
        return True

def require_admin_auth(fn):
    """Require Authorization: Bearer <ADMIN_SECRET> using constant-time comparison."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        ip = _get_client_ip()
        if not _check_rate_limit(_AUTH_FAIL_BUCKET, ip, max_hits=5, window_sec=900, record_hit=False):
            return jsonify({"success": False, "error": "Too many failed attempts. Try again later."}), 429
        if not _check_rate_limit(_ADMIN_RATE_BUCKET, ip, max_hits=30, window_sec=60, record_hit=True):
            return jsonify({"success": False, "error": "Rate limit exceeded."}), 429

        try:
            expected = get_admin_secret()
        except RuntimeError:
            return jsonify({"success": False, "error": "Server authentication misconfigured."}), 500

        auth_header = request.headers.get("Authorization", "")
        token = ""
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()

        if not token or not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
            _check_rate_limit(_AUTH_FAIL_BUCKET, ip, max_hits=5, window_sec=900, record_hit=True)
            return jsonify({"success": False, "error": "Unauthorized"}), 401

        with _RATE_LOCK:
            _AUTH_FAIL_BUCKET.pop(ip, None)

        return fn(*args, **kwargs)
    return wrapper

# ─── SSRF Guard (ipaddress + direct-IP connection + redirect re-validation) ───
MAX_SSRF_REDIRECTS = 3
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

def is_safe_ip(ip_str: str) -> bool:
    """Return True only if ip_str is a globally routable public IP (handles IPv6 & IPv4-mapped)."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        mapped = ip.ipv4_mapped
        if (mapped.is_private or mapped.is_loopback or mapped.is_link_local
                or mapped.is_reserved or mapped.is_multicast or mapped.is_unspecified):
            return False

    if (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
        return False

    return True

def resolve_and_validate_url(url: str) -> tuple:
    """Validate http/https URL, resolve hostname, verify all IPs are public, and return (parsed, validated_ip, port)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL is not allowed.")

    hostname = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    # Reject literal IP if unsafe; otherwise resolve hostname
    try:
        literal_ip = ipaddress.ip_address(hostname)
        if not is_safe_ip(str(literal_ip)):
            raise ValueError("URL is not allowed.")
        return parsed, str(literal_ip), port
    except ValueError as ve:
        if str(ve) == "URL is not allowed.":
            raise

    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError("URL is not allowed.")

    validated_ips = []
    for family, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0].split("%")[0]
        if not is_safe_ip(ip_str):
            raise ValueError("URL is not allowed.")
        validated_ips.append(ip_str)

    if not validated_ips:
        raise ValueError("URL is not allowed.")

    return parsed, validated_ips[0], port

def safe_fetch_url(url: str, timeout: float = 10.0, max_bytes: int = MAX_RESPONSE_BYTES) -> tuple:
    """Fetch an external URL safely by connecting directly to the validated IP (prevents DNS rebinding)."""
    current_url = url
    for _ in range(MAX_SSRF_REDIRECTS + 1):
        parsed, validated_ip, port = resolve_and_validate_url(current_url)
        path_qs = parsed.path or "/"
        if parsed.query:
            path_qs += f"?{parsed.query}"

        headers = {
            "Host": parsed.netloc,
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }
        if parsed.scheme == "https":
            pool = urllib3.HTTPSConnectionPool(
                validated_ip,
                port=port,
                server_hostname=parsed.hostname,
                assert_hostname=parsed.hostname,
                cert_reqs="CERT_REQUIRED",
                ca_certs=certifi.where(),
                timeout=timeout,
                retries=False,
            )
        else:
            pool = urllib3.HTTPConnectionPool(
                validated_ip,
                port=port,
                timeout=timeout,
                retries=False,
            )

        try:
            resp = pool.request(
                "GET",
                path_qs,
                headers=headers,
                redirect=False,
                preload_content=False,
            )
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location", "")
                resp.release_conn()
                if not loc:
                    raise ValueError("URL is not allowed.")
                current_url = urljoin(current_url, loc)
                continue

            chunks = []
            total = 0
            for chunk in resp.stream(16384):
                total += len(chunk)
                if total > max_bytes:
                    chunks.append(chunk[: max_bytes - (total - len(chunk))])
                    break
                chunks.append(chunk)
            resp.release_conn()
            body = b"".join(chunks).decode("utf-8", errors="replace")
            return resp.status, body
        finally:
            pool.close()

    raise ValueError("URL is not allowed.")

def load_pending():
    return db.get_pending()

def save_pending(data):
    return db.save_pending(data)

# Initialize Flask app behind 1 trusted reverse proxy hop (Render)
app = Flask(__name__, static_folder='.', static_url_path='')
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

@app.before_request
def handle_cors_preflight():
    """Handle CORS preflight OPTIONS requests cleanly."""
    if request.method == "OPTIONS":
        resp = make_response("", 204)
        return resp

@app.after_request
def add_cors_headers(response):
    """Apply strict CORS allowlist (no wildcard, no Allow-Credentials, Vary: Origin) on all responses."""
    origin = (request.headers.get("Origin") or "").strip().rstrip("/")
    response.headers["Vary"] = "Origin"
    if origin and origin in get_allowed_origins():
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "POST, GET, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
    return response

@app.route('/verify-admin', methods=['POST'])
@require_admin_auth
def verify_admin():
    """Validate admin Bearer secret for admin.html login."""
    return jsonify({"success": True}), 200

@app.route('/')
def serve_portal():
    """Serve the main portal page."""
    return send_from_directory('.', 'portal.html')

@app.route('/version')
def version():
    """Return current build version for debugging."""
    return jsonify({"build": "c40dca9", "cloudscraper": "enabled", "status": "v2"})

@app.route('/admin')
def serve_admin():
    """Serve the admin control panel."""
    return send_from_directory('.', 'admin.html')

@app.route('/webhook', methods=['GET'])
def verify_webhook():
    """Verify webhook with Meta."""
    mode = request.args.get('hub.mode')
    token = request.args.get('hub.verify_token')
    challenge = request.args.get('hub.challenge')
    
    verify_token = os.environ.get("WEBHOOK_VERIFY_TOKEN", "").strip()

    if verify_token and mode == 'subscribe' and token and hmac.compare_digest(token.encode("utf-8"), verify_token.encode("utf-8")):
        print("\n[Server] ✅ Webhook verification SUCCESS!")
        return challenge, 200
    else:
        print("\n[Server] ❌ Webhook verification FAILED! Token mismatch.")
        return "Forbidden", 403

import threading

# Guard against concurrent webhook processing race condition
seen_message_ids_lock = threading.Lock()
in_memory_seen_ids = set()

def safe_handle_message(body):
    global in_memory_seen_ids
    try:
        from whatsapp_notify import handle_incoming_whatsapp_message
        entries = body.get("entry") or []
        for entry in entries:
            changes = (entry or {}).get("changes") or []
            for change in changes:
                value = (change or {}).get("value") or {}
                messages = value.get("messages") or []
                for message in messages:
                    message_id = (message or {}).get("id")
                    if not message_id:
                        continue

                    # Mark in-memory under lock before any Supabase call
                    with seen_message_ids_lock:
                        if message_id in in_memory_seen_ids:
                            print(f"[Server] ⏭ Duplicate message ID {message_id} ignored (in-memory lock).")
                            continue
                        in_memory_seen_ids.add(message_id)
                        if len(in_memory_seen_ids) > 1000:
                            in_memory_seen_ids = set(list(in_memory_seen_ids)[-500:])

                    # Check if already processed in database (persistent backup)
                    state = db.get_bot_state()
                    seen_ids = state.get("seen_message_ids", [])
                    if not isinstance(seen_ids, list):
                        seen_ids = []

                    if message_id in seen_ids:
                        print(f"[Server] ⏭ Duplicate message ID {message_id} ignored (DB check).")
                        continue

                    # Mark this message ID as seen in database
                    seen_ids = ([message_id] + seen_ids)[:100]
                    state["seen_message_ids"] = seen_ids
                    db.save_bot_state(state)

                    single_payload = {"entry": [{"changes": [{"value": {"messages": [message]}}]}]}
                    handle_incoming_whatsapp_message(single_payload)
    except Exception as e:
        print(f"[Server] ⚠ Error in background webhook processing: {e}")

@app.route('/webhook', methods=['POST'])
def receive_webhook():
    """Handle incoming message webhook from Meta after verifying X-Hub-Signature-256."""
    raw_body = request.get_data(cache=True)
    sig_header = request.headers.get("X-Hub-Signature-256", "")
    try:
        app_secret = get_meta_app_secret()
    except RuntimeError:
        return jsonify({"error": "Webhook signature verification misconfigured"}), 500

    if not verify_meta_signature(raw_body, sig_header, app_secret):
        print("[Server] ❌ Webhook POST rejected: missing or invalid X-Hub-Signature-256")
        return jsonify({"error": "Invalid signature"}), 403

    body = request.get_json(force=True, silent=True) or {}

    # Return 200 OK instantly to Meta, process message in background
    thread = threading.Thread(target=safe_handle_message, args=(body,))
    thread.daemon = True
    thread.start()

    return jsonify({"status": "ok"}), 200

@app.route('/run-scraper', methods=['POST'])
@require_admin_auth
def run_scraper():
    """Run the scraper.py script."""
    print("\n[Server] Triggering scraper.py...")
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        scraper_path = os.path.join(script_dir, 'scraper.py')

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"

        result = subprocess.run(
            [sys.executable, scraper_path],
            capture_output=True,
            encoding="utf-8",
            cwd=script_dir,
            env=env
        )

        success = (result.returncode == 0)
        status_code = 200 if success else 500
        response_data = {
            "success": success,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "returncode": result.returncode
        }

        if not success:
            print(f"\n[Server] ❌ Scraper failed (exit {result.returncode})")
            if result.stderr:
                print(f"--- STDERR ---\n{result.stderr}")
            if result.stdout:
                print(f"--- STDOUT ---\n{result.stdout}")

    except Exception as e:
        status_code = 500
        response_data = {"success": False, "error": str(e)}
        print(f"\n[Server] ❌ Exception: {e}")

    return jsonify(response_data), status_code

_ALLOWED_OPP_FIELDS = {
    "id", "category", "title", "organization", "deadline",
    "description", "link", "source_url", "ai_found_on", "status"
}
_VALID_STATUSES = {"pending", "approved", "rejected"}
_MAX_SINGLE_PAYLOAD_BYTES = 64 * 1024
_MAX_SYNC_PAYLOAD_BYTES = 256 * 1024
_MAX_SYNC_ITEMS = 100


def _validate_http_url(url_val, field_name: str) -> str:
    """Validate that an optional URL uses http:// or https:// and has a netloc."""
    if url_val is None:
        return ""
    if not isinstance(url_val, str):
        raise ValueError(f"Invalid {field_name}: must be a string.")
    cleaned = url_val.strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid {field_name}: only http:// and https:// URLs are allowed.")
    return cleaned


def _sanitize_opportunity_payload(raw: dict, default_status: str = "pending") -> dict:
    """Whitelist fields, validate ID/status/links/lengths for opportunity writes."""
    if not isinstance(raw, dict):
        raise ValueError("Opportunity payload must be a JSON object.")

    safe_id = db.validate_id(str(raw.get("id", "")), "id")
    title = str(raw.get("title", "")).strip()
    if not title or len(title) > 500:
        raise ValueError("Invalid title: must be 1-500 characters.")

    category = str(raw.get("category", "")).strip()
    if not category or len(category) > 64:
        raise ValueError("Invalid category: must be 1-64 characters.")

    status = str(raw.get("status") or default_status).strip().lower()
    if status not in _VALID_STATUSES:
        raise ValueError("Invalid status: must be pending, approved, or rejected.")

    sanitized = {
        "id": safe_id,
        "title": title,
        "category": category,
        "status": status,
    }

    if "organization" in raw and raw["organization"] is not None:
        org = str(raw["organization"]).strip()
        if len(org) > 300:
            raise ValueError("Invalid organization: max 300 characters.")
        sanitized["organization"] = org

    if "description" in raw and raw["description"] is not None:
        desc = str(raw["description"]).strip()
        if len(desc) > 10000:
            raise ValueError("Invalid description: max 10000 characters.")
        sanitized["description"] = desc

    if "deadline" in raw:
        dl = raw["deadline"]
        if dl is None or str(dl).strip() == "":
            sanitized["deadline"] = None
        else:
            dl_str = str(dl).strip()
            if len(dl_str) > 32:
                raise ValueError("Invalid deadline format.")
            sanitized["deadline"] = dl_str

    if "ai_found_on" in raw and raw["ai_found_on"] is not None:
        afo = str(raw["ai_found_on"]).strip()
        if afo:
            if len(afo) > 32:
                raise ValueError("Invalid ai_found_on format.")
            sanitized["ai_found_on"] = afo

    if "link" in raw:
        validated_link = _validate_http_url(raw["link"], "link")
        sanitized["link"] = validated_link or None

    if "source_url" in raw:
        validated_source = _validate_http_url(raw["source_url"], "source_url")
        sanitized["source_url"] = validated_source or None

    # Ensure only whitelisted keys are returned
    return {k: v for k, v in sanitized.items() if k in _ALLOWED_OPP_FIELDS}


@app.route('/pending-opportunities', methods=['GET'])
@require_admin_auth
def get_pending_opportunities():
    """Return pending opportunities via server-side service role."""
    items = db.get_pending()
    return jsonify({"success": True, "items": items}), 200


@app.route('/approve-opportunity', methods=['POST'])
@require_admin_auth
def approve_opportunity():
    """Approve an opportunity idempotently: update DB first, notify only on transition."""
    if request.content_length and request.content_length > _MAX_SINGLE_PAYLOAD_BYTES:
        return jsonify({"success": False, "error": "Payload too large"}), 413

    body = request.get_json(force=True, silent=True) or {}
    try:
        opp_id = db.validate_id(str(body.get("id", "")), "id")
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400

    item = db.get_opportunity_by_id(opp_id)
    if not item:
        return jsonify({"success": False, "error": f"Opportunity '{opp_id}' not found"}), 404

    if item.get("status") == "approved":
        return jsonify({
            "success": True,
            "already_approved": True,
            "whatsapp_sent": False,
            "telegram_sent": False,
            "opportunity": item
        }), 200

    update_fields = {"status": "approved"}
    if "link" in body and body.get("link"):
        try:
            validated_link = _validate_http_url(body.get("link"), "link")
            if validated_link:
                update_fields["link"] = validated_link
        except ValueError as e:
            return jsonify({"success": False, "error": str(e)}), 400

    updated_item = db.update_opportunity_fields(opp_id, update_fields)
    if not updated_item:
        return jsonify({"success": False, "error": "Failed to update opportunity status in database"}), 500

    print(f"\n[Server] ✅ Approved: {updated_item.get('title')}")

    wa_sent = False
    try:
        from whatsapp_notify import send_opportunity_notification
        wa_sent = send_opportunity_notification(updated_item)
    except Exception as e:
        print(f"[Server] ⚠ WhatsApp notification skipped: {e}")

    tg_sent = False
    try:
        from telegram_notify import notify_channel_new_opportunity
        tg_sent = notify_channel_new_opportunity(updated_item)
    except Exception as e:
        print(f"[Server] ⚠ Telegram notification skipped: {e}")

    return jsonify({
        "success": True,
        "already_approved": False,
        "whatsapp_sent": wa_sent,
        "telegram_sent": tg_sent,
        "opportunity": updated_item
    }), 200


@app.route('/reject-opportunity', methods=['POST'])
@require_admin_auth
def reject_opportunity():
    """Mark a pending opportunity as rejected."""
    if request.content_length and request.content_length > _MAX_SINGLE_PAYLOAD_BYTES:
        return jsonify({"success": False, "error": "Payload too large"}), 413

    body = request.get_json(force=True, silent=True) or {}
    try:
        opp_id = db.validate_id(str(body.get("id", "")), "id")
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400

    item = db.get_opportunity_by_id(opp_id)
    if not item:
        return jsonify({"success": False, "error": f"Opportunity '{opp_id}' not found"}), 404

    updated = db.update_opportunity_fields(opp_id, {"status": "rejected"})
    if not updated:
        return jsonify({"success": False, "error": "Failed to reject opportunity"}), 500

    return jsonify({"success": True, "opportunity": updated}), 200


@app.route('/upsert-opportunity', methods=['POST'])
@require_admin_auth
def upsert_opportunity_route():
    """Create or update an opportunity via validated admin endpoint."""
    if request.content_length and request.content_length > _MAX_SINGLE_PAYLOAD_BYTES:
        return jsonify({"success": False, "error": "Payload too large"}), 413

    body = request.get_json(force=True, silent=True) or {}
    raw_opp = body.get("opportunity") if isinstance(body.get("opportunity"), dict) else body
    try:
        sanitized = _sanitize_opportunity_payload(raw_opp, default_status="approved")
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400

    stored = db.upsert_opportunity(sanitized)
    if not stored:
        return jsonify({"success": False, "error": "Failed to save opportunity"}), 500

    return jsonify({"success": True, "opportunity": stored}), 200


@app.route('/delete-opportunity', methods=['POST'])
@require_admin_auth
def delete_opportunity_route():
    """Delete an opportunity by ID via validated admin endpoint."""
    if request.content_length and request.content_length > _MAX_SINGLE_PAYLOAD_BYTES:
        return jsonify({"success": False, "error": "Payload too large"}), 413

    body = request.get_json(force=True, silent=True) or {}
    try:
        opp_id = db.validate_id(str(body.get("id", "")), "id")
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400

    if not db.delete_opportunity(opp_id):
        return jsonify({"success": False, "error": "Failed to delete opportunity"}), 500

    return jsonify({"success": True}), 200


@app.route('/sync-pending', methods=['POST'])
@require_admin_auth
def sync_pending_route():
    """Sync pending items from pending.json into Supabase safely."""
    if request.content_length and request.content_length > _MAX_SYNC_PAYLOAD_BYTES:
        return jsonify({"success": False, "error": "Payload too large"}), 413

    body = request.get_json(force=True, silent=True) or {}
    raw_items = body.get("items")
    if not isinstance(raw_items, list):
        return jsonify({"success": False, "error": "items must be a list"}), 400
    if len(raw_items) > _MAX_SYNC_ITEMS:
        return jsonify({"success": False, "error": f"Too many items (max {_MAX_SYNC_ITEMS})"}), 400

    sanitized_items = []
    try:
        for raw in raw_items:
            sanitized_items.append(_sanitize_opportunity_payload(raw, default_status="pending"))
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400

    synced = db.sync_pending_items(sanitized_items)
    if synced < 0:
        return jsonify({"success": False, "error": "Failed to sync pending items"}), 500

    return jsonify({"success": True, "synced": synced}), 200

@app.route('/list-sources', methods=['GET'])
def list_sources():
    """List all configured scrape sources."""
    try:
        sources_file = "sources.json"
        if os.path.exists(sources_file):
            with open(sources_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        else:
            data = {"sources": []}
        return jsonify(data), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route('/debug-fetch', methods=['GET'])
@require_admin_auth
def debug_fetch():
    """Diagnose URL fetch safely on Render (gated behind ENABLE_DEBUG_ENDPOINTS=true + admin auth)."""
    if os.environ.get("ENABLE_DEBUG_ENDPOINTS", "false").strip().lower() != "true":
        return jsonify({"success": False, "error": "Not found"}), 404

    url = request.args.get('url', 'https://aglasem.com/exams').strip()
    try:
        status, body = safe_fetch_url(url)
    except ValueError:
        return jsonify({"success": False, "error": "URL is not allowed."}), 400
    except Exception:
        return jsonify({"success": False, "error": "Fetch failed."}), 502

    return jsonify({
        "success": True,
        "status": status,
        "content_len": len(body),
    }), 200


@app.route('/test-source', methods=['POST'])
@require_admin_auth
def test_source():
    """Test a source URL safely to auto-detect its type and discover links."""
    body = request.get_json(force=True, silent=True) or {}
    url = body.get("url", "").strip()
    filter_kws = body.get("filter_keywords", [])
    
    if not url:
        return jsonify({"success": False, "error": "Missing URL"}), 400

    try:
        status, html_text = safe_fetch_url(url)
    except ValueError:
        return jsonify({"success": False, "error": "URL is not allowed."}), 400
    except Exception:
        return jsonify({"success": False, "error": "Failed to fetch URL."}), 502

    if status >= 400 or not html_text:
        return jsonify({"success": False, "error": f"Source returned status {status}"}), 400

    try:
        from bs4 import BeautifulSoup
        is_sitemap = url.lower().endswith(".xml") or "sitemap" in url.lower()

        if is_sitemap:
            detected_type = "sitemap"
            soup = BeautifulSoup(html_text, "xml")
            keywords = ["scholarship", "admission", "fellowship", "dates", "deadline", "closing", "apply"]
            urls = [
                loc.text.strip() for loc in soup.find_all("loc")
                if loc.text and not loc.text.strip().endswith((".jpg", ".jpeg", ".png", ".webp"))
                and any(k in loc.text.lower() for k in keywords)
            ][-5:]
        else:
            detected_type = "category_page"
            if isinstance(filter_kws, str):
                filter_kws = [k.strip().lower() for k in filter_kws.split(",") if k.strip()]
            else:
                filter_kws = [str(k).strip().lower() for k in filter_kws if str(k).strip()]
            soup = BeautifulSoup(html_text, "html.parser")
            urls = []
            seen = set()
            for a in soup.find_all("a", href=True):
                abs_url = urljoin(url, a["href"].strip())
                if not abs_url.startswith(("http://", "https://")) or abs_url in seen:
                    continue
                if filter_kws and not any(kw in abs_url.lower() for kw in filter_kws):
                    continue
                seen.add(abs_url)
                urls.append(abs_url)
                if len(urls) >= 5:
                    break

        return jsonify({
            "success": True,
            "type": detected_type,
            "discovered_urls": urls,
            "count": len(urls)
        }), 200
    except Exception:
        return jsonify({"success": False, "error": "Failed to parse source."}), 500

@app.route('/save-source', methods=['POST'])
@require_admin_auth
def save_source():
    """Save a new source to sources.json."""
    body = request.get_json(force=True, silent=True) or {}
    url = body.get("url", "").strip()
    label = body.get("label", "").strip()
    category_hint = body.get("category_hint", "scholarships").strip()
    source_type = body.get("type", "").strip()
    filter_kws = body.get("link_filter_keywords", [])
    
    if not url or not label:
        return jsonify({"success": False, "error": "Missing URL or label"}), 400

    try:
        resolve_and_validate_url(url)
    except ValueError:
        return jsonify({"success": False, "error": "URL is not allowed."}), 400
        
    try:
        sources_file = "sources.json"
        if os.path.exists(sources_file):
            with open(sources_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        else:
            data = {"sources": []}
            
        sources = data.get("sources", [])
        
        # Check if already exists
        for src in sources:
            if src.get("url", "").strip().lower() == url.lower():
                return jsonify({"success": False, "error": "Source URL already exists"}), 400
                
        # Create new source
        new_src = {
            "url": url,
            "label": label,
            "category_hint": category_hint
        }
        if source_type:
            new_src["type"] = source_type
        if filter_kws:
            if isinstance(filter_kws, str):
                filter_kws = [k.strip() for k in filter_kws.split(",") if k.strip()]
            new_src["link_filter_keywords"] = filter_kws
            
        sources.append(new_src)
        data["sources"] = sources
        
        with open(sources_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            
        return jsonify({"success": True}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route('/delete-source', methods=['POST'])
@require_admin_auth
def delete_source():
    """Delete a source from sources.json."""
    body = request.get_json(force=True, silent=True) or {}
    url = body.get("url", "").strip()
    
    if not url:
        return jsonify({"success": False, "error": "Missing URL"}), 400
        
    try:
        sources_file = "sources.json"
        if not os.path.exists(sources_file):
            return jsonify({"success": False, "error": "sources.json not found"}), 404
            
        with open(sources_file, "r", encoding="utf-8") as f:
            data = json.load(f)
            
        sources = data.get("sources", [])
        new_sources = [s for s in sources if s.get("url", "").strip().lower() != url.lower()]
        
        if len(sources) == len(new_sources):
            return jsonify({"success": False, "error": "Source URL not found"}), 404
            
        data["sources"] = new_sources
        
        with open(sources_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            
        return jsonify({"success": True}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

if __name__ == "__main__":
    load_env()
    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir:
        os.chdir(script_dir)

    port = int(os.environ.get("PORT", 8000))
    print(f"\n==================================================")
    print(f"   Ekayan Info Portal — Production Web Server")
    print(f"   Running on: http://localhost:{port}")
    print(f"==================================================\n")
    app.run(host="0.0.0.0", port=port, debug=False)

