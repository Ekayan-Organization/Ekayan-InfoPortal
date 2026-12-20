import os
import re
import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def validate_id(value: str, field_name: str = "id") -> str:
    """Validate an opportunity ID or bot_state key to prevent PostgREST filter injection."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid {field_name}: must be a string.")
    cleaned = value.strip()
    if not _SAFE_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {field_name} format.")
    return cleaned


def get_supabase_config() -> tuple[str, str]:
    """Return (supabase_url, service_role_key) from env; fail loudly if missing."""
    url = os.environ.get("SUPABASE_URL", "").strip()
    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not service_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")
    if "supabase.com/dashboard/project/" in url:
        project_ref = url.split("supabase.com/dashboard/project/")[-1].split("?")[0].strip("/")
        url = f"https://{project_ref}.supabase.co"
    return url.rstrip("/"), service_key


if os.environ.get("EKAYAN_SKIP_STARTUP_ENV_CHECK", "false").lower() != "true":
    get_supabase_config()


def _get_headers(content_type=False, prefer_upsert=False, prefer_return=False, prefer_ignore_duplicates=False):
    _, service_key = get_supabase_config()
    headers = {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}"
    }
    if content_type:
        headers["Content-Type"] = "application/json"
    prefer_parts = []
    if prefer_upsert:
        prefer_parts.append("resolution=merge-duplicates")
    elif prefer_ignore_duplicates:
        prefer_parts.append("resolution=ignore-duplicates")
    if prefer_return:
        prefer_parts.append("return=representation")
    if prefer_parts:
        headers["Prefer"] = ",".join(prefer_parts)
    return headers


def get_opportunity_by_id(opp_id: str):
    """Fetch a single opportunity by ID regardless of status."""
    safe_id = validate_id(opp_id, "id")
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/opportunities"
    params = {"id": f"eq.{safe_id}", "limit": "1"}
    try:
        resp = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list) and len(data) > 0:
            return data[0]
        return None
    except Exception as e:
        print(f"[Supabase DB] Error fetching opportunity '{safe_id}': {e}")
        return None


def get_pending() -> list:
    """Fetch opportunities with status 'pending' from Supabase."""
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/opportunities"
    params = {"status": "eq.pending", "order": "created_at.asc"}
    try:
        resp = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"[Supabase DB] Error fetching pending opportunities: {e}")
        return []


def save_pending(opportunities: list) -> bool:
    """Insert or update pending opportunities to Supabase."""
    if not opportunities:
        return True

    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/opportunities"
    payload = []
    for opp in opportunities:
        item = opp.copy()
        if "id" in item and item["id"] is not None:
            item["id"] = validate_id(str(item["id"]), "id")
        if "status" not in item:
            item["status"] = "pending"
        payload.append(item)

    try:
        resp = requests.post(
            url,
            headers=_get_headers(content_type=True, prefer_upsert=True),
            json=payload,
            timeout=15
        )
        resp.raise_for_status()
        return True
    except Exception as e:
        print(f"[Supabase DB] Error saving pending opportunities: {e}")
        if 'resp' in locals():
            print(f"[Supabase DB] Response: {resp.text}")
        return False


def update_opportunity_fields(opp_id: str, fields: dict):
    """Patch validated fields on a specific opportunity by ID and return updated row or None."""
    safe_id = validate_id(opp_id, "id")
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/opportunities"
    params = {"id": f"eq.{safe_id}"}
    try:
        resp = requests.patch(
            url,
            headers=_get_headers(content_type=True, prefer_return=True),
            params=params,
            json=fields,
            timeout=10
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list) and len(data) > 0:
            return data[0]
        return None
    except Exception as e:
        print(f"[Supabase DB] Error updating opportunity '{safe_id}': {e}")
        if 'resp' in locals():
            print(f"[Supabase DB] Response: {resp.text}")
        return None


def update_opportunity_status(opp_id: str, status: str) -> bool:
    """Update status of a specific opportunity by ID."""
    return update_opportunity_fields(opp_id, {"status": status}) is not None


def upsert_opportunity(opp: dict):
    """Insert or update a single opportunity and return the stored row or None."""
    safe_id = validate_id(str(opp.get("id", "")), "id")
    item = opp.copy()
    item["id"] = safe_id
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/opportunities"
    try:
        resp = requests.post(
            url,
            headers=_get_headers(content_type=True, prefer_upsert=True, prefer_return=True),
            json=item,
            timeout=10
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list) and len(data) > 0:
            return data[0]
        return item
    except Exception as e:
        print(f"[Supabase DB] Error upserting opportunity '{safe_id}': {e}")
        if 'resp' in locals():
            print(f"[Supabase DB] Response: {resp.text}")
        return None


def delete_opportunity(opp_id: str) -> bool:
    """Delete an opportunity by validated ID."""
    safe_id = validate_id(opp_id, "id")
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/opportunities"
    params = {"id": f"eq.{safe_id}"}
    try:
        resp = requests.delete(
            url,
            headers=_get_headers(),
            params=params,
            timeout=10
        )
        resp.raise_for_status()
        return True
    except Exception as e:
        print(f"[Supabase DB] Error deleting opportunity '{safe_id}': {e}")
        if 'resp' in locals():
            print(f"[Supabase DB] Response: {resp.text}")
        return False


def sync_pending_items(items: list) -> int:
    """Insert new pending items ignoring existing IDs; returns count processed."""
    if not items:
        return 0
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/opportunities"
    payload = []
    for opp in items:
        item = opp.copy()
        item["id"] = validate_id(str(item.get("id", "")), "id")
        if "status" not in item:
            item["status"] = "pending"
        payload.append(item)
    try:
        resp = requests.post(
            url,
            headers=_get_headers(content_type=True, prefer_ignore_duplicates=True, prefer_return=True),
            json=payload,
            timeout=15
        )
        resp.raise_for_status()
        data = resp.json()
        return len(data) if isinstance(data, list) else len(payload)
    except Exception as e:
        print(f"[Supabase DB] Error syncing pending items: {e}")
        if 'resp' in locals():
            print(f"[Supabase DB] Response: {resp.text}")
        return -1


def get_bot_state(key: str = "state_queue") -> dict:
    """Fetch bot queue or backup state from Supabase by key."""
    safe_key = validate_id(key, "key")
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/bot_state"
    params = {"key": f"eq.{safe_key}", "select": "value"}
    try:
        resp = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if data and isinstance(data, list) and len(data) > 0:
            return data[0].get("value", {})
        return {}
    except Exception as e:
        print(f"[Supabase DB] Error fetching bot state ({safe_key}): {e}")
        return {}


def save_bot_state(state_dict: dict, key: str = "state_queue") -> bool:
    """Save bot queue or backup state to Supabase by key."""
    safe_key = validate_id(key, "key")
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/bot_state"
    payload = {
        "key": safe_key,
        "value": state_dict
    }
    try:
        resp = requests.post(
            url,
            headers=_get_headers(content_type=True, prefer_upsert=True),
            json=payload,
            timeout=10
        )
        resp.raise_for_status()
        return True
    except Exception as e:
        print(f"[Supabase DB] Error saving bot state ({safe_key}): {e}")
        if 'resp' in locals():
            print(f"[Supabase DB] Response: {resp.text}")
        return False

def backup_pending_to_supabase(items: list, reason: str = "cleanup") -> str:
    """Persist a durable snapshot of pending items to Supabase bot_state before bulk cleanup."""
    from datetime import datetime, timezone
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_key = f"pending_backup_{ts}"
    snapshot = {
        "created_at_utc": ts,
        "reason": reason,
        "count": len(items),
        "ids": [item.get("id") for item in items if item.get("id")],
        "items": items
    }
    if save_bot_state(snapshot, key=backup_key):
        return backup_key
    return ""

def restore_pending_from_backup(backup_key: str, actor: str = "cli_admin") -> int:
    """Restore soft-rejected items from a Supabase bot_state backup snapshot back to 'pending'."""
    actor_clean = (actor or "").strip()
    if not actor_clean:
        raise ValueError("actor is required to restore pending items from backup.")
    snapshot = get_bot_state(key=backup_key)
    ids = snapshot.get("ids") or [item.get("id") for item in snapshot.get("items", []) if item.get("id")]
    restored = 0
    for opp_id in ids:
        if update_opportunity_status(opp_id, "pending"):
            restored += 1
    state = get_bot_state(key="state_queue")
    state["last_restore"] = {
        "actor": actor_clean,
        "backup_key": backup_key,
        "restored_count": restored,
        "total_in_backup": len(ids)
    }
    save_bot_state(state, key="state_queue")
    print(f"[Supabase DB] Restore by {actor_clean} from {backup_key}: {restored}/{len(ids)} items restored to pending")
    return restored

def get_existing_opportunities_from_supabase() -> tuple:
    """Fetch all opportunity titles and links/source_urls to prevent duplicates."""
    base_url, _ = get_supabase_config()
    url = f"{base_url}/rest/v1/opportunities"
    params = {"select": "title,link,source_url"}
    try:
        resp = requests.get(url, headers=_get_headers(), params=params, timeout=10)
        resp.raise_for_status()
        titles = set()
        links = set()
        for item in resp.json():
            if item.get("title"):
                titles.add(item.get("title").lower().strip())
            if item.get("link"):
                links.add(str(item.get("link")).lower().strip())
            if item.get("source_url"):
                links.add(str(item.get("source_url")).lower().strip())
        return titles, links
    except Exception as e:
        print(f"[Supabase DB] Error fetching existing opportunities: {e}")
        return set(), set()
