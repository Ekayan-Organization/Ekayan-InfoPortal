"""
Ekayan Info Portal — WhatsApp Notifier & Bot Logic
===================================================
Handles:
1. Sending student group notifications when an opportunity is approved.
2. Sending admin notifications about newly scraped opportunities.
3. Parsing and executing admin commands (APPROVE <n>, REJECT <n>, LIST) received via webhook.
"""

import os
import sys
import json
import requests
import re
from datetime import datetime, date
from dotenv import load_dotenv
import db

# Load environment variables
load_dotenv()

WHATSAPP_TOKEN   = os.getenv("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID  = os.getenv("PHONE_NUMBER_ID", "")
def get_admin_phone_numbers() -> list:
    """Return digits-only admin phone numbers from ADMIN_PHONE_NUMBERS and ADMIN_WAID."""
    import re
    numbers = []
    for env_name in ("ADMIN_PHONE_NUMBERS", "ADMIN_WAID"):
        raw = os.getenv(env_name, "")
        for part in raw.split(","):
            cleaned = re.sub(r"\D", "", part)
            if cleaned and cleaned not in numbers:
                numbers.append(cleaned)
    return numbers


ADMIN_WAID       = os.getenv("ADMIN_WAID", "")
ADMIN_WAIDS      = get_admin_phone_numbers()
STUDENT_GROUP_ID = os.getenv("STUDENT_GROUP_ID", "")
WHATSAPP_ENABLED = os.getenv("WHATSAPP_ENABLED", "false").lower() == "true"

print(f"[DEBUG WA Config] WHATSAPP_ENABLED={WHATSAPP_ENABLED}")
print(f"[DEBUG WA Config] WHATSAPP_TOKEN length={len(WHATSAPP_TOKEN) if WHATSAPP_TOKEN else 0}")
print(f"[DEBUG WA Config] PHONE_NUMBER_ID={PHONE_NUMBER_ID[:4] if PHONE_NUMBER_ID else 'empty'}...")
if not ADMIN_WAIDS:
    print("[WA Config] WARNING: Admin phone allowlist is empty; all incoming WhatsApp admin commands will be ignored.")
else:
    print(f"[WA Config] Admin allowlist configured ({len(ADMIN_WAIDS)} number(s)).")


META_API_URL = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}/messages"
STATE_FILE = "state.json"
PENDING_FILE = "pending.json"

# Force UTF-8 encoding on Windows to prevent console print crashes
if sys.platform.startswith('win'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass


# ─── JSON Data Helpers ────────────────────────────────────────────────────────
def load_json_file(filepath):
    if not os.path.exists(filepath):
        if filepath == STATE_FILE:
            return {}
        return []
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"Error loading {filepath}: {e}")
        if filepath == STATE_FILE:
            return {}
        return []


def save_json_file(filepath, data):
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"Error saving {filepath}: {e}")


# ─── WhatsApp Sending Utilities ──────────────────────────────────────────────
def send_whatsapp_text(to_number, text_message) -> bool:
    """Sends a basic raw text message to any verified number."""
    if not WHATSAPP_ENABLED:
        print("[WA Notifier] WhatsApp is disabled (WHATSAPP_ENABLED is not true).")
        return False
    if not WHATSAPP_TOKEN:
        print("[WA Notifier] Missing WHATSAPP_TOKEN in environment.")
        return False
    if not PHONE_NUMBER_ID:
        print("[WA Notifier] Missing PHONE_NUMBER_ID in environment.")
        return False

    payload = {
        "messaging_product": "whatsapp",
        "to": to_number,
        "type": "text",
        "text": {"preview_url": True, "body": text_message}
    }
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json"
    }

    try:
        print(f"[WA Notifier] Sending HTTP POST to Meta API...")
        resp = requests.post(META_API_URL, json=payload, headers=headers, timeout=15)
        print(f"[WA Notifier] Response Status Code: {resp.status_code}")
        print(f"[WA Notifier] Response Body: {resp.text}")
        resp.raise_for_status()
        return True
    except Exception as e:
        print(f"  ⚠ Failed to send WA text to {to_number}: {e}")
        if 'resp' in locals():
            print(f"    API Response: {resp.text}")
        return False


def send_opportunity_notification(opportunity: dict) -> bool:
    """
    Sends a beautifully formatted student alert to the student group channel.
    """
    if not STUDENT_GROUP_ID:
        print("  ⚠ STUDENT_GROUP_ID not configured in .env. Skipping notification.")
        return False

    title        = opportunity.get("title", "New Opportunity")
    organization = opportunity.get("organization", "Unknown")
    category     = opportunity.get("category", "general").title()
    deadline     = opportunity.get("deadline") or "Not specified"
    description  = (opportunity.get("description") or "")[:250].strip()
    link         = opportunity.get("link") or opportunity.get("source_url", "")

    if deadline and deadline != "Not specified":
        try:
            from datetime import datetime
            d = datetime.strptime(deadline, "%Y-%m-%d")
            deadline = d.strftime("%d %b %Y")
        except Exception:
            pass

    message = (
        f"🎓 *New Opportunity — Ekayan Foundation*\n\n"
        f"📌 *{title}*\n"
        f"🏫 {organization}\n"
        f"🏷️ Category: {category}\n"
        f"📅 Deadline: {deadline}\n\n"
        f"📝 {description}...\n\n"
        f"🔗 *Apply / More Info:*\n{link}\n\n"
        f"──────────────────\n"
        f"🔴 *DISCLAIMER:*\n"
        f"_Shared for information only. Please verify the eligibility, deadline, fees and other details on the official provider website before applying. Ekayan does not guarantee the accuracy or outcome of this opportunity._\n\n"
        f"_Powered by Ekayan Info Portal_"
    )

    return send_whatsapp_text(STUDENT_GROUP_ID, message)


def parse_command(text: str):
    """Normalize and parse admin command text into (command, list_of_numbers_or_None)."""
    text = text.strip()
    
    # Match: LIST (any case, optional trailing words/symbols)
    if re.match(r'^list\b', text, re.IGNORECASE):
        return ("LIST", None)
        
    # Match: REJECT ALL CONFIRM (must come before REJECT ALL and REJECT <nums>)
    if re.match(r'^reject\s+all\s+confirm\b', text, re.IGNORECASE):
        return ("REJECT_ALL_CONFIRM", None)

    # Match: REJECT ALL (without CONFIRM -> prompt warning)
    if re.match(r'^reject\s+all\b', text, re.IGNORECASE):
        return ("REJECT_ALL_PROMPT", None)

    # Match: REJECT EXPIRED (any case)
    if re.match(r'^reject\s+expired\b', text, re.IGNORECASE):
        return ("REJECT_EXPIRED", None)
        
    # Match: APPROVE/REJECT (any case) followed by digits
    m = re.match(r'^(approve|reject)\s*(.*)', text, re.IGNORECASE)
    if m:
        cmd = m.group(1).upper()
        nums_str = m.group(2)
        nums = [int(n) for n in re.findall(r'\d+', nums_str)]
        if nums:
            return (cmd, nums)
            
    return (None, None)


def format_deadline(deadline_str: str) -> str:
    """Formats deadline with human-readable alert if closing soon."""
    if not deadline_str or str(deadline_str).strip().lower() in ["", "null", "none"]:
        return "No deadline"
    try:
        d = datetime.strptime(deadline_str, "%Y-%m-%d").date()
        days_left = (d - date.today()).days
        if days_left < 0:
            return f"{deadline_str} ❌ Expired"
        if days_left == 0:
            return f"{deadline_str} ⚠️ Closes Today!"
        if days_left <= 7:
            return f"{deadline_str} ⚠️ Expires in {days_left}d!"
        return deadline_str
    except Exception:
        return deadline_str


def _get_category_group(category: str) -> str:
    """Map an opportunity category string to a display group key."""
    cat = (category or "").strip().lower()
    if any(k in cat for k in ["admission", "scholarship", "exam"]):
        return "admissions_scholarships"
    if any(k in cat for k in ["fellowship", "job", "internship"]):
        return "fellowships_jobs"
    return "other"


_LOCAL_PRIORITY_KEYWORDS = (
    "pune", "mumbai", "maharashtra", "mht-cet", "mht cet", "mahadbt",
    "mahasarathi", "nagpur", "nashik", "thane", "aurangabad", "kolhapur"
)


def _is_maharashtra_priority(item: dict) -> bool:
    """Return True if an opportunity matches Pune / Mumbai / Maharashtra keywords."""
    haystack = " ".join([
        str(item.get("title") or ""),
        str(item.get("organization") or ""),
        str(item.get("link") or ""),
        str(item.get("source_url") or ""),
        str(item.get("description") or ""),
    ]).lower()
    return any(kw in haystack for kw in _LOCAL_PRIORITY_KEYWORDS)


def _sort_and_number_queue(items: list) -> list:
    """Sort queue by category group, Maharashtra/Pune priority first, newest first, and number 1..N."""
    group_order = {"admissions_scholarships": 0, "fellowships_jobs": 1, "other": 2}
    ordered = list(items)
    ordered.sort(key=lambda x: str(x.get("ai_found_on") or x.get("created_at") or ""), reverse=True)
    ordered.sort(key=lambda x: (
        group_order.get(_get_category_group(x.get("category")), 2),
        0 if _is_maharashtra_priority(x) else 1
    ))
    for idx, item in enumerate(ordered):
        item["number"] = idx + 1
    return ordered


def _priority_sort_key(item: dict) -> tuple:
    """Sort key: group (Admissions/Scholarships -> Fellowships/Jobs -> Other), Maharashtra/Pune first, newest first."""
    group_order = {"admissions_scholarships": 0, "fellowships_jobs": 1, "other": 2}
    grp = group_order.get(_get_category_group(item.get("category")), 2)
    local_rank = 0 if _is_maharashtra_priority(item) else 1
    found_date = str(item.get("ai_found_on") or item.get("created_at") or "")
    # Negate lexicographical date by inverting chars or sorting separately; use tuple with reverse-friendly key
    return (grp, local_rank, found_date)


def _format_list_item(item: dict) -> str:
    """Format a single opportunity item for WhatsApp LIST / alerts."""
    org = item.get("organization") or "Unknown"
    if len(org) > 40 or "unspecified" in org.lower() or "details on linked" in org.lower():
        org = "Unknown"

    deadline = format_deadline(item.get("deadline"))
    source_link = (item.get("link") or item.get("source_url") or "").strip()
    verify_tag = " [⚠️ Verify Link]" if item.get("needs_review") else ""

    line = f"*{item['number']}.* *{item['title']}*{verify_tag}\n"
    line += f"   🏫 {org} | 📅 {deadline}\n"
    if source_link:
        line += f"   🔗 {source_link}\n"
    line += "\n"
    return line


def send_chunked_list(to_number: str, items: list, footer: str, header_override: str = None):
    """Groups pending items by category and splits long lists to avoid WhatsApp's 4096-char limit."""
    groups = [
        ("admissions_scholarships", "🎓 *ADMISSIONS & SCHOLARSHIPS*\n──────────────────\n"),
        ("fellowships_jobs", "💼 *FELLOWSHIPS & JOBS*\n──────────────────\n"),
        ("other", "📌 *OTHER OPPORTUNITIES*\n──────────────────\n"),
    ]
    grouped_items = {key: [] for key, _ in groups}
    for item in items:
        grouped_items[_get_category_group(item.get("category"))].append(item)

    header = header_override if header_override is not None else "📋 *Pending Review Queue:*\n\n"
    MAX_WA_LENGTH = 3500
    chunks = []
    current_chunk = header

    for key, section_header in groups:
        section_items = grouped_items[key]
        if not section_items:
            continue

        if len(current_chunk) + len(section_header) > MAX_WA_LENGTH:
            chunks.append(current_chunk)
            current_chunk = "📋 *(continued)*\n\n" + section_header
        else:
            current_chunk += section_header

        for item in section_items:
            line = _format_list_item(item)
            if len(current_chunk) + len(line) > MAX_WA_LENGTH:
                chunks.append(current_chunk)
                current_chunk = "📋 *(continued)*\n\n" + section_header + line
            else:
                current_chunk += line

    current_chunk += footer
    chunks.append(current_chunk)

    for chunk in chunks:
        send_whatsapp_text(to_number, chunk)


# ─── Admin Interaction Bot Logic ─────────────────────────────────────────────
def is_deadline_expired(deadline_str: str) -> bool:
    """Returns True if the deadline date is strictly in the past."""
    if not deadline_str:
        return False
    d_str = str(deadline_str).strip()
    if d_str.lower() in ["", "null", "none", "no deadline", "flexible"]:
        return False
    try:
        # Extract YYYY-MM-DD
        match = re.search(r'\d{4}-\d{2}-\d{2}', d_str)
        if match:
            deadline_date = datetime.strptime(match.group(0), "%Y-%m-%d").date()
            return deadline_date < date.today()
    except Exception as e:
        print(f"[WA Notifier] Error parsing deadline '{deadline_str}': {e}")
    return False


# ─── Admin Interaction Bot Logic ─────────────────────────────────────────────
def _send_to_admins(text: str):
    """Send a notification message to all configured admin WhatsApp numbers."""
    for admin_id in ADMIN_WAIDS:
        send_whatsapp_text(admin_id, text)


def notify_admin_new_opportunities(new_items: list):
    """
    Called by scraper.py. Sends the admin a numbered list of new items to approve.
    Saves the list mapping to state.json.
    """
    if not ADMIN_WAIDS:
        print("[WA Notifier] Missing ADMIN_WAID in environment.")
        return
    if not new_items:
        print("[WA Notifier] No new items to notify admin about.")
        return

    # Load existing state or start fresh
    state = db.get_bot_state()
    if not isinstance(state, dict):
        state = {}
    
    pending_review = state.get("pending_review", [])
    
    # Filter out expired items before adding to queue
    valid_new_items = []
    expired_count = 0
    for item in new_items:
        if is_deadline_expired(item.get("deadline")):
            print(f"[WA Notifier] Auto-rejecting expired scraped opportunity: {item.get('title')} ({item.get('deadline')})")
            db.update_opportunity_status(item.get("id"), "rejected")
            expired_count += 1
        else:
            valid_new_items.append(item)

    if not valid_new_items:
        print(f"[WA Notifier] All {len(new_items)} new opportunities were auto-rejected as expired.")
        if expired_count > 0:
            _send_to_admins(f"🧹 *Ekayan Scraper Run:* Auto-rejected {expired_count} newly scraped opportunities because their deadlines were in the past.")
        return

    # Add valid new items to the review queue, sort Maharashtra/Pune first, and re-index 1..N
    new_ids = set()
    for item in valid_new_items:
        new_id = item.get("id")
        if new_id:
            new_ids.add(new_id)
        pending_review.append({
            "number": 0,
            "id": new_id,
            "category": item.get("category"),
            "title": item.get("title"),
            "organization": item.get("organization"),
            "deadline": item.get("deadline"),
            "link": item.get("link"),
            "source_url": item.get("source_url"),
            "ai_found_on": item.get("ai_found_on"),
            "description": item.get("description"),
            "needs_review": bool(item.get("needs_review", False))
        })

    pending_review = _sort_and_number_queue(pending_review)

    state["pending_review"] = pending_review
    db.save_bot_state(state)

    # Send newly found items sorted by category & Maharashtra/Pune priority
    new_sorted = [it for it in pending_review if it.get("id") in new_ids]
    header = f"🔔 *Ekayan Scraper — {len(new_sorted)} New Opportunities Found!*\n"
    if expired_count > 0:
        header += f"🧹 _(Also auto-rejected {expired_count} expired opportunities)_\n"
    header += "\n"
    footer = (
        "Reply:\n"
        "👉 *APPROVE <number>* (e.g. `APPROVE 1`)\n"
        "👉 *REJECT <number>* (e.g. `REJECT 2`)\n"
        "👉 *LIST* (to view all pending opportunities)"
    )
    for admin_id in ADMIN_WAIDS:
        send_chunked_list(admin_id, new_sorted, footer, header_override=header)


def handle_incoming_whatsapp_message(payload: dict):
    """
    Parses incoming messages from Meta Webhook and processes admin commands.
    """
    try:
        # Extract message details
        entry = payload.get("entry", [])[0]
        change = entry.get("changes", [])[0]
        value = change.get("value", {})
        messages = value.get("messages", [])
        
        if not messages:
            return
            
        message = messages[0]
        import re
        from_number = re.sub(r"\D", "", str(message.get("from") or ""))
        msg_type = message.get("type")
        
        # We only care about text messages from authorized Admins
        allowed_admins = get_admin_phone_numbers()
        if msg_type != "text" or not allowed_admins or from_number not in allowed_admins:
            masked = f"***{from_number[-4:]}" if len(from_number) >= 4 else "***"
            print(f"[WA Bot] Ignored message from unauthorized number: {masked}")
            return
            
        text = message.get("text", {}).get("body", "").strip()
        if not text:
            return
            
        print(f"[WA Bot] Received message from Admin ({from_number}): '{text}'")
        
        # Command Routing
        command, nums = parse_command(text)
        
        if command == "LIST":
            send_pending_list_to_admin(reply_to=from_number)
        elif command == "REJECT_EXPIRED":
            reject_expired_items(reply_to=from_number)
        elif command == "REJECT_ALL_PROMPT":
            pending_count = len(db.get_pending())
            send_whatsapp_text(
                from_number,
                f"⚠️ *Confirm Bulk Reject:*\nThis will soft-reject all *{pending_count}* currently pending items (status='rejected'; approved/live items are untouched).\n\nReply **`REJECT ALL CONFIRM`** to proceed."
            )
        elif command == "REJECT_ALL_CONFIRM":
            reject_all_items(reply_to=from_number, actor=from_number)
        elif command in ["APPROVE", "REJECT"] and nums:
            process_admin_decision(command, nums, reply_to=from_number)
        else:
            send_whatsapp_text(from_number, "❓ Unknown command.\nAvailable commands:\n• `LIST`\n• `APPROVE <numbers>` (e.g., `approve 1,2` or `approve 1 2`)\n• `REJECT <numbers>`\n• `REJECT EXPIRED`\n• `REJECT ALL CONFIRM`")
            
    except Exception as e:
        print(f"[WA Bot] Exception inside webhook handler: {e}")
 
 
def _sync_pending_review(state: dict) -> list:
    """Sync bot_state.pending_review with live 'pending' rows from Supabase, auto-rejecting expired items."""
    pending_db = db.get_pending()
    active_db = []
    auto_rejected = 0
    for item in pending_db:
        if is_deadline_expired(item.get("deadline")):
            opp_id = item.get("id")
            if opp_id and db.update_opportunity_status(opp_id, "rejected"):
                auto_rejected += 1
        else:
            active_db.append(item)

    if auto_rejected:
        print(f"[WA Bot] Auto-rejected {auto_rejected} expired pending item(s) during LIST sync.")

    pending_db_map = {item.get("id"): item for item in active_db if item.get("id")}

    existing = state.get("pending_review", [])
    synced = []
    seen_ids = set()

    for entry in existing:
        opp_id = entry.get("id")
        if opp_id in pending_db_map and opp_id not in seen_ids:
            merged = pending_db_map[opp_id].copy()
            if entry.get("needs_review"):
                merged["needs_review"] = True
            synced.append(merged)
            seen_ids.add(opp_id)

    for opp in active_db:
        opp_id = opp.get("id")
        if opp_id and opp_id not in seen_ids:
            synced.append(opp)
            seen_ids.add(opp_id)

    # Sort by group -> Maharashtra/Pune priority -> newest first, then number sequentially from 1
    synced = _sort_and_number_queue(synced)

    if synced != existing:
        state["pending_review"] = synced
        db.save_bot_state(state)

    return synced


def _default_admin_waid() -> str:
    return ADMIN_WAIDS[0] if ADMIN_WAIDS else ""


def reject_all_items(reply_to: str = None, actor: str = "admin"):
    """Backs up all pending items to Supabase bot_state and soft-rejects (status='rejected') only pending rows."""
    target = reply_to or _default_admin_waid()
    pending_db = db.get_pending()
    if not pending_db:
        state = db.get_bot_state()
        state["pending_review"] = []
        db.save_bot_state(state)
        send_whatsapp_text(target, "✅ No pending items to reject.")
        return

    backup_key = db.backup_pending_to_supabase(pending_db, reason=f"reject_all_confirm_by_{actor}")
    rejected_count = 0
    for item in pending_db:
        opp_id = item.get("id")
        if opp_id and db.update_opportunity_status(opp_id, "rejected"):
            rejected_count += 1

    state = db.get_bot_state()
    state["pending_review"] = []
    state["last_bulk_cleanup"] = {
        "action": "REJECT_ALL_CONFIRM",
        "actor": actor,
        "count": rejected_count,
        "backup_key": backup_key
    }
    db.save_bot_state(state)
    print(f"[WA Bot] REJECT ALL CONFIRM by {actor}: soft-rejected {rejected_count} pending items (backup={backup_key})")

    backup_note = f"\n💾 Backup key: `{backup_key}`" if backup_key else ""
    send_whatsapp_text(
        target,
        f"🗑️ *Soft-rejected {rejected_count} pending items* (approved/live items untouched).{backup_note}\n\n👉 Send `LIST` or run the scraper to fetch fresh opportunities."
    )


def send_pending_list_to_admin(reply_to: str = None):
    """Sends current list of pending numbered opportunities to the admin."""
    target = reply_to or _default_admin_waid()
    state = db.get_bot_state()
    pending_review = _sync_pending_review(state)
    
    if not pending_review:
        send_whatsapp_text(target, "✅ No items currently pending review.")
        return
        
    footer = "Reply:\n• `APPROVE <number>`\n• `REJECT <number>`\n• `REJECT EXPIRED`"
    send_chunked_list(target, pending_review, footer)


def reject_expired_items(reply_to: str = None):
    """Finds all expired items in the pending queue, rejects them in DB, and removes them from the queue."""
    target = reply_to or _default_admin_waid()
    state = db.get_bot_state()
    pending_review = state.get("pending_review", [])
    
    if not pending_review:
        send_whatsapp_text(target, "✅ No items currently pending review.")
        return
        
    expired_items = []
    valid_items = []
    
    for item in pending_review:
        if is_deadline_expired(item.get("deadline")):
            expired_items.append(item)
        else:
            valid_items.append(item)
            
    if not expired_items:
        send_whatsapp_text(target, "✅ No expired items found in the pending queue.")
        return
        
    # Process rejection for each expired item in Supabase
    for item in expired_items:
        db.update_opportunity_status(item.get("id"), "rejected")
        
    # Re-index remaining from 1 onwards
    for idx, item in enumerate(valid_items):
        item["number"] = idx + 1
        
    state["pending_review"] = valid_items
    db.save_bot_state(state)
    
    # Send summary message
    msg = f"🗑️ *Rejected & Removed {len(expired_items)} Expired Items:*\n"
    for item in expired_items:
        msg += f"• {item.get('title')} ({item.get('deadline')})\n"
    msg += "\n👉 Type `LIST` to see the updated queue (numbers are re-indexed from 1)."
    send_whatsapp_text(target, msg)


def process_admin_decision(action, item_numbers, reply_to: str = None):
    """Approves or rejects multiple numbered opportunities, then re-indexes the remaining ones."""
    target = reply_to or _default_admin_waid()
    state = db.get_bot_state()
    pending_review = state.get("pending_review", [])
    
    if not pending_review:
        send_whatsapp_text(target, "⚠ No opportunities currently in review queue.")
        return

    # Find matching entries based on original numbers
    matches = []
    for num in item_numbers:
        for entry in pending_review:
            if entry.get("number") == num:
                if entry not in matches:
                    matches.append(entry)
                break

    not_found = [num for num in item_numbers if not any(e.get("number") == num for e in pending_review)]
    
    if not matches:
        send_whatsapp_text(target, f"⚠ None of the requested numbers {item_numbers} were found in the active queue.")
        return

    # Fetch all pending items from Supabase in one request for performance
    pending = db.get_pending()
    pending_map = {item.get("id"): item for item in pending}

    success_titles = []
    missing_db_titles = []
    tg_failed_titles = []

    # Process each matched item
    for match in matches:
        opp_id = match.get("id")
        title = match.get("title")
        
        target_item = pending_map.get(opp_id)
        if not target_item:
            missing_db_titles.append(title)
            continue

        # Update status in Supabase
        db.update_opportunity_status(opp_id, "approved" if action == "APPROVE" else "rejected")
        
        if action == "APPROVE":
            # Post to Telegram channel
            tg_success = False
            try:
                from telegram_notify import notify_channel_new_opportunity
                tg_success = notify_channel_new_opportunity(target_item)
            except Exception as tg_err:
                print(f"[Telegram Notify] Error posting to Telegram: {tg_err}")

            if not tg_success:
                tg_failed_titles.append(title)

            # Post to WhatsApp student group
            send_opportunity_notification(target_item)
            
            # Save to live list (opportunities.json) for web UI
            live = load_json_file("opportunities.json")
            if not isinstance(live, list):
                live = []
            live.append({
                "id": target_item.get("id"),
                "category": target_item.get("category"),
                "title": target_item.get("title"),
                "organization": target_item.get("organization"),
                "deadline": target_item.get("deadline"),
                "description": target_item.get("description"),
                "link": target_item.get("link") or target_item.get("source_url")
            })
            save_json_file("opportunities.json", live)
            
            # Rate limit guard: wait 1 second between batch approvals to prevent Telegram rate limit issues
            import time
            time.sleep(1.0)
            
        success_titles.append(title)

    # Remove processed (and stale/missing-in-DB) matches from state queue and re-index remaining items
    matched_ids = {m.get("id") for m in matches}
    pending_review = [e for e in pending_review if e.get("id") not in matched_ids]
    
    # Re-index remaining from 1 onwards
    for idx, item in enumerate(pending_review):
        item["number"] = idx + 1

    state["pending_review"] = pending_review
    db.save_bot_state(state)

    # Construct the summary message to admin
    summary_msg = f"⚙️ *Batch Command Results:*\n\n"
    if success_titles:
        action_verb = "Approved & Published" if action == "APPROVE" else "Rejected & Removed"
        summary_msg += f"✅ *{action_verb} ({len(success_titles)} items):*\n"
        for t in success_titles:
            suffix = " (⚠️ Telegram post failed)" if t in tg_failed_titles else ""
            summary_msg += f"• {t}{suffix}\n"
        summary_msg += "\n"

    if missing_db_titles:
        summary_msg += f"⚠ *No Longer in Pending DB ({len(missing_db_titles)} items):*\n"
        for t in missing_db_titles:
            summary_msg += f"• {t}\n"
        summary_msg += "\n"

    if not_found:
        summary_msg += f"❓ *Numbers Not Found in Queue:* {', '.join(map(str, not_found))}\n\n"

    summary_msg += "👉 Type `LIST` to see the updated queue (numbers are re-indexed from 1)."
    send_whatsapp_text(target, summary_msg)


# ─── Direct Script Run ───────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 50)
    print("  WhatsApp Notifier & Bot — Test Mode")
    print("=" * 50)
    
    if not WHATSAPP_ENABLED:
        print("\n⚠ Bot is currently disabled. Set WHATSAPP_ENABLED=true in .env to run.")
    else:
        print(f"Bot enabled.")
        print(f"Admin numbers: {ADMIN_WAIDS}")
        print(f"Group ID: {STUDENT_GROUP_ID}")
        
        # Send a test hello message
        print("\nSending hello test message to Admins...")
        _send_to_admins("👋 Hello! The Ekayan Bot system is initialized and ready.")
        print("✅ Check your WhatsApp to see if you received the greeting!")
