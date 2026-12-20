import os
import sys
import unittest
from datetime import date
from unittest.mock import patch, MagicMock

os.environ.setdefault("EKAYAN_SKIP_STARTUP_ENV_CHECK", "true")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scraper
import whatsapp_notify
import telegram_notify
import server
import db


FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


class TestScraperDeterministicFilters(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 7)

    def test_allows_deadline_equal_to_today(self):
        item = {"title": "Closing Today Fellowship", "deadline": "2026-12-07", "link": "https://example.org/today"}
        ok, reason, _ = scraper.filter_valid_opportunity(item, "https://example.org/today", today_date=self.today)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

    def test_rejects_past_deadline(self):
        item = {"title": "Some Scholarship", "deadline": "2026-04-30", "link": "https://example.org/a"}
        ok, reason, _ = scraper.filter_valid_opportunity(item, "https://example.org/a", today_date=self.today)
        self.assertFalse(ok)
        self.assertEqual(reason, "deadline_past")

    def test_rejects_stale_year_when_deadline_null(self):
        item = {"title": "Unimoni Student Stars 2023", "deadline": None, "link": "https://example.org/unimoni"}
        ok, reason, _ = scraper.filter_valid_opportunity(item, "https://example.org/unimoni", today_date=self.today)
        self.assertFalse(ok)
        self.assertEqual(reason, "stale_year_2023")

    def test_rejects_closed_month_cycle_when_deadline_null(self):
        item = {
            "title": "Spring Fellowship",
            "description": "Applications closed in April 2026 for all candidates.",
            "deadline": None,
            "link": "https://example.org/spring"
        }
        ok, reason, _ = scraper.filter_valid_opportunity(item, "https://example.org/spring", today_date=self.today)
        self.assertFalse(ok)
        self.assertEqual(reason, "closed_month_cycle")

    def test_keeps_valid_rolling_no_deadline_item(self):
        item = {
            "title": "Pune NGO Program Coordinator",
            "description": "Rolling applications open for Pune candidates.",
            "deadline": None,
            "link": "https://www.devnetjobsindia.org/job1"
        }
        ok, reason, needs_review = scraper.filter_valid_opportunity(
            item, "https://www.devnetjobsindia.org/", today_date=self.today, multi_item=True
        )
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")
        self.assertFalse(needs_review)

    def test_flags_ambiguous_external_link_not_hard_reject(self):
        item = {
            "title": "University of York Mumbai Admissions 2027",
            "deadline": None,
            "link": "https://unrelated-ad.com/york-mumbai"
        }
        ok, reason, needs_review = scraper.filter_valid_opportunity(
            item,
            "https://school.careers360.com/articles/up-sainik-school-admission-2026-27",
            today_date=self.today,
            multi_item=False
        )
        self.assertTrue(ok)
        self.assertTrue(needs_review)
        self.assertEqual(reason, "verify_link_mismatch")

    def test_allows_trusted_application_portal_without_flag(self):
        item = {
            "title": "Ekayan Youth Fellowship 2027",
            "deadline": "2027-01-15",
            "link": "https://forms.gle/abc123"
        }
        ok, reason, needs_review = scraper.filter_valid_opportunity(
            item,
            "https://example.org/some-article",
            today_date=self.today,
            multi_item=False
        )
        self.assertTrue(ok)
        self.assertFalse(needs_review)
        self.assertEqual(reason, "ok")

    def test_canonicalize_url_strips_tracking_and_slashes(self):
        u1 = "https://www.Buddy4Study.com/article/maharashtra-scholarship/?utm_source=wa&fbclid=123#top"
        u2 = "https://www.buddy4study.com/article/maharashtra-scholarship"
        self.assertEqual(scraper.canonicalize_url(u1), scraper.canonicalize_url(u2))

    def test_html_to_clean_text_strips_sidebar_and_falls_back_from_short_main(self):
        with open(os.path.join(FIXTURES_DIR, "careers360_sidebar_ad.html"), encoding="utf-8") as f:
            c360 = f.read()
        clean_c360 = scraper._html_to_clean_text(c360, "https://school.careers360.com/articles/up-sainik-school-admission-2026-27")
        self.assertIn("UP Sainik School Admission", clean_c360)
        self.assertNotIn("University of York", clean_c360)

        with open(os.path.join(FIXTURES_DIR, "short_main_fallback.html"), encoding="utf-8") as f:
            short_html = f.read()
        clean_short = scraper._html_to_clean_text(short_html, "https://www.buddy4study.com/article/mahadbt-scholarship")
        self.assertIn("Maharashtra Post Matric Scholarship", clean_short)


class TestWhatsAppAndBackupRestore(unittest.TestCase):
    def test_parse_command_reject_all_confirmation(self):
        self.assertEqual(whatsapp_notify.parse_command("REJECT ALL"), ("REJECT_ALL_PROMPT", None))
        self.assertEqual(whatsapp_notify.parse_command("reject all confirm"), ("REJECT_ALL_CONFIRM", None))
        self.assertEqual(whatsapp_notify.parse_command("approve 1, 2"), ("APPROVE", [1, 2]))

    def test_format_list_item_prefers_link_and_shows_verify_badge(self):
        item = {
            "number": 1,
            "title": "Test Opp",
            "organization": "Org",
            "deadline": None,
            "link": "https://actual-link.org/apply",
            "source_url": "https://parent-page.org/list",
            "needs_review": True
        }
        formatted = whatsapp_notify._format_list_item(item)
        self.assertIn("https://actual-link.org/apply", formatted)
        self.assertNotIn("https://parent-page.org/list", formatted)
        self.assertIn("[⚠️ Verify Link]", formatted)

    def test_telegram_card_links_to_ad_free_portal_detail_page(self):
        opp = {
            "id": "ai-test123",
            "title": "MahaDBT Scholarship",
            "organization": "Govt of Maharashtra",
            "category": "scholarships",
            "deadline": "2027-03-31",
            "description": "Eligibility: Maharashtra students.",
            "link": "https://ad-heavy-blog.example/mahadbt"
        }
        card = telegram_notify.format_opportunity_card(opp)
        self.assertIn("https://ekayan-info-portal-pi.vercel.app/opportunity.html?id=ai-test123", card)
        self.assertNotIn("https://ad-heavy-blog.example/mahadbt", card)

    def test_sync_pending_review_sorts_maharashtra_and_pune_first(self):
        fake_pending = [
            {"id": "ai-other-sch", "category": "scholarships", "title": "National Test Scholarship", "ai_found_on": "2026-12-18"},
            {"id": "ai-mh-sch", "category": "scholarships", "title": "MahaDBT Scholarship 2026-27", "ai_found_on": "2026-12-02"},
            {"id": "ai-other-job", "category": "jobs", "title": "Remote AI Engineer", "ai_found_on": "2026-12-18"},
            {"id": "ai-pune-job", "category": "jobs", "title": "Regional Director Pune", "ai_found_on": "2026-12-15"},
        ]
        state = {"pending_review": []}
        with patch.object(db, "get_pending", return_value=fake_pending), \
             patch.object(db, "save_bot_state", return_value=True):
            synced = whatsapp_notify._sync_pending_review(state)
        self.assertEqual([x["id"] for x in synced], ["ai-mh-sch", "ai-other-sch", "ai-pune-job", "ai-other-job"])
        self.assertEqual([x["number"] for x in synced], [1, 2, 3, 4])

    def test_sync_pending_review_auto_rejects_expired_items(self):
        fake_pending = [
            {"id": "ai-exp", "category": "scholarships", "title": "Expired Opp", "deadline": "2020-01-01"},
            {"id": "ai-live", "category": "scholarships", "title": "Maharashtra Active", "deadline": "2099-12-31"},
        ]
        state = {"pending_review": []}
        with patch.object(db, "get_pending", return_value=fake_pending), \
             patch.object(db, "update_opportunity_status", return_value=True) as mock_upd, \
             patch.object(db, "save_bot_state", return_value=True):
            synced = whatsapp_notify._sync_pending_review(state)
        mock_upd.assert_called_once_with("ai-exp", "rejected")
        self.assertEqual([x["id"] for x in synced], ["ai-live"])

    def test_reject_all_confirm_backs_up_and_soft_rejects_and_restores(self):
        fake_pending = [{"id": "ai-1", "title": "Item 1"}, {"id": "ai-2", "title": "Item 2"}]
        store = {"state_queue": {"pending_review": list(fake_pending)}}
        statuses = {"ai-1": "pending", "ai-2": "pending", "ai-approved": "approved"}

        def fake_get_bot_state(key="state_queue"):
            return store.get(key, {})

        def fake_save_bot_state(val, key="state_queue"):
            store[key] = val
            return True

        def fake_update_status(opp_id, status):
            if opp_id in statuses:
                statuses[opp_id] = status
                return True
            return False

        with patch.object(db, "get_pending", return_value=fake_pending), \
             patch.object(db, "get_bot_state", side_effect=fake_get_bot_state), \
             patch.object(db, "save_bot_state", side_effect=fake_save_bot_state), \
             patch.object(db, "update_opportunity_status", side_effect=fake_update_status), \
             patch.object(whatsapp_notify, "send_whatsapp_text"):
            whatsapp_notify.reject_all_items(reply_to="919911340423", actor="919911340423")

            self.assertEqual(statuses["ai-1"], "rejected")
            self.assertEqual(statuses["ai-2"], "rejected")
            self.assertEqual(statuses["ai-approved"], "approved")
            backup_key = store["state_queue"]["last_bulk_cleanup"]["backup_key"]
            self.assertTrue(backup_key.startswith("pending_backup_"))

            restored = db.restore_pending_from_backup(backup_key, actor="test_admin")
            self.assertEqual(restored, 2)
            self.assertEqual(statuses["ai-1"], "pending")
            self.assertEqual(statuses["ai-2"], "pending")
            self.assertEqual(store["state_queue"]["last_restore"]["actor"], "test_admin")

    def test_restore_requires_actor(self):
        with self.assertRaises(ValueError):
            db.restore_pending_from_backup("pending_backup_x", actor="  ")

    def test_dry_run_zero_side_effects_and_no_double_counting(self):
        import json, tempfile
        fake_sources = {
            "sources": [{"url": "https://example.org/list", "label": "Mock Source", "category_hint": "jobs", "multi_item": True}]
        }
        fake_extracted = [
            {"id": "ai-old", "title": "Old 2024 Job", "category": "jobs", "deadline": None, "link": "https://example.org/old", "source_url": "https://example.org/list"},
            {"id": "ai-new", "title": "Pune Python Dev 2027", "category": "jobs", "deadline": "2027-01-20", "link": "https://example.org/new", "source_url": "https://example.org/list"}
        ]
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            report_path = tmp.name
        try:
            with patch.object(scraper, "DRY_RUN_REPORT_FILE", report_path), \
                 patch.object(scraper, "GEMINI_API_KEY", "test-key"), \
                 patch.object(scraper, "load_json", return_value=fake_sources), \
                 patch.object(db, "get_pending", return_value=[]), \
                 patch.object(db, "get_existing_opportunities_from_supabase", return_value=(set(), set())), \
                 patch.object(scraper, "fetch_page_text", return_value="X" * 500), \
                 patch.object(scraper, "extract_opportunities", return_value=fake_extracted), \
                 patch.object(db, "save_pending") as mock_save_pending, \
                 patch.object(db, "save_bot_state") as mock_save_state, \
                 patch.object(whatsapp_notify, "notify_admin_new_opportunities") as mock_wa:
                scraper.main(dry_run=True)
                self.assertEqual(mock_save_pending.call_count, 0)
                self.assertEqual(mock_save_state.call_count, 0)
                self.assertEqual(mock_wa.call_count, 0)

            with open(report_path, encoding="utf-8") as f:
                report = json.load(f)
            self.assertEqual(report["stats"]["rejection_counts"], {"stale_year_2024": 1})
            self.assertEqual(report["per_source_summary"]["Mock Source"]["hard_reject_count"], 1)
            self.assertEqual(report["per_source_summary"]["Mock Source"]["accepted_count"], 1)
            self.assertEqual(len(report["per_source_summary"]["Mock Source"]["sample_items"]), 1)
        finally:
            if os.path.exists(report_path):
                os.remove(report_path)


class TestPhase1ServerSecurity(unittest.TestCase):
    VALID_SECRET = "test-admin-secret-at-least-24-chars"

    def setUp(self):
        server._ADMIN_RATE_BUCKET.clear()
        server._AUTH_FAIL_BUCKET.clear()
        self.client = server.app.test_client()

    def test_admin_secret_must_be_at_least_24_chars(self):
        with patch.dict(os.environ, {"ADMIN_SECRET": "short-secret"}):
            with self.assertRaises(RuntimeError):
                server.get_admin_secret()

    def test_webhook_verify_token_required_at_startup_and_empty_never_matches(self):
        with patch.dict(os.environ, {"WEBHOOK_VERIFY_TOKEN": ""}):
            with self.assertRaises(RuntimeError):
                server.get_webhook_verify_token()
            r = self.client.get("/webhook?hub.mode=subscribe&hub.verify_token=&hub.challenge=abc")
            self.assertEqual(r.status_code, 403)

    def test_proxyfix_and_successful_login_resets_failure_counter(self):
        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET}):
            # 3 failed attempts from ProxyFix-resolved client IP 198.51.100.10
            for _ in range(3):
                r = self.client.post(
                    "/verify-admin",
                    headers={"Authorization": "Bearer wrong", "X-Forwarded-For": "198.51.100.10"},
                    environ_base={"REMOTE_ADDR": "10.0.0.1"},
                )
                self.assertEqual(r.status_code, 401)
            self.assertEqual(len(server._AUTH_FAIL_BUCKET.get("198.51.100.10", [])), 3)

            # Successful login resets failure counter for that IP
            r_ok = self.client.post(
                "/verify-admin",
                headers={"Authorization": f"Bearer {self.VALID_SECRET}", "X-Forwarded-For": "198.51.100.10"},
                environ_base={"REMOTE_ADDR": "10.0.0.1"},
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertNotIn("198.51.100.10", server._AUTH_FAIL_BUCKET)

    def test_admin_routes_require_bearer_auth(self):
        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET}):
            for idx, path in enumerate(("/run-scraper", "/approve-opportunity", "/save-source", "/delete-source", "/test-source", "/verify-admin")):
                resp = self.client.post(path, json={}, environ_base={"REMOTE_ADDR": f"203.0.113.{idx + 1}"})
                self.assertEqual(resp.status_code, 401, f"Expected 401 for {path}")

            ok_resp = self.client.post(
                "/verify-admin",
                headers={"Authorization": f"Bearer {self.VALID_SECRET}"},
                environ_base={"REMOTE_ADDR": "203.0.113.99"},
            )
            self.assertEqual(ok_resp.status_code, 200)

    def test_verify_admin_rate_limits_after_5_failed_attempts(self):
        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET}):
            for _ in range(5):
                r = self.client.post(
                    "/verify-admin",
                    headers={"Authorization": "Bearer wrong-secret", "Origin": "https://ekayan-info-portal-pi.vercel.app"},
                )
                self.assertEqual(r.status_code, 401)
                self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "https://ekayan-info-portal-pi.vercel.app")

            r6 = self.client.post(
                "/verify-admin",
                headers={"Authorization": f"Bearer {self.VALID_SECRET}", "Origin": "https://ekayan-info-portal-pi.vercel.app"},
            )
            self.assertEqual(r6.status_code, 429)
            self.assertEqual(r6.headers.get("Access-Control-Allow-Origin"), "https://ekayan-info-portal-pi.vercel.app")
            self.assertIsNone(r6.headers.get("Access-Control-Allow-Credentials"))

    def test_cors_allowlist_and_vary_origin(self):
        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET}):
            r_ok = self.client.post(
                "/verify-admin",
                headers={"Authorization": f"Bearer {self.VALID_SECRET}", "Origin": "https://ekayan-info-portal-pi.vercel.app"},
            )
            self.assertEqual(r_ok.headers.get("Access-Control-Allow-Origin"), "https://ekayan-info-portal-pi.vercel.app")
            self.assertEqual(r_ok.headers.get("Vary"), "Origin")
            self.assertIsNone(r_ok.headers.get("Access-Control-Allow-Credentials"))

            r_bad = self.client.post(
                "/verify-admin",
                headers={"Authorization": f"Bearer {self.VALID_SECRET}", "Origin": "https://evil.example"},
            )
            self.assertIsNone(r_bad.headers.get("Access-Control-Allow-Origin"))
            self.assertEqual(r_bad.headers.get("Vary"), "Origin")

    def test_debug_fetch_gated_by_env_flag(self):
        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET, "ENABLE_DEBUG_ENDPOINTS": "false"}):
            r = self.client.get("/debug-fetch?url=https://example.com", headers={"Authorization": f"Bearer {self.VALID_SECRET}"})
            self.assertEqual(r.status_code, 404)

    def test_ssrf_blocks_ipv4_ipv6_mapped_and_redirects_with_generic_error(self):
        self.assertFalse(server.is_safe_ip("127.0.0.1"))
        self.assertFalse(server.is_safe_ip("169.254.169.254"))
        self.assertFalse(server.is_safe_ip("10.0.0.5"))
        self.assertFalse(server.is_safe_ip("::1"))
        self.assertFalse(server.is_safe_ip("fc00::1"))
        self.assertFalse(server.is_safe_ip("::ffff:127.0.0.1"))
        self.assertFalse(server.is_safe_ip("::ffff:169.254.169.254"))
        self.assertTrue(server.is_safe_ip("93.184.216.34"))

        for bad_url in (
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
            "http://[::ffff:127.0.0.1]/",
            "file:///etc/passwd",
        ):
            with self.assertRaises(ValueError) as ctx:
                server.resolve_and_validate_url(bad_url)
            self.assertEqual(str(ctx.exception), "URL is not allowed.")

        # Test redirect to private IP is blocked and error message is generic
        fake_resp = MagicMock()
        fake_resp.status = 302
        fake_resp.headers = {"Location": "http://169.254.169.254/latest/meta-data/"}
        fake_pool = MagicMock()
        fake_pool.request.return_value = fake_resp

        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET, "ENABLE_DEBUG_ENDPOINTS": "true"}), \
             patch.object(server.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 80))]), \
             patch.object(server.urllib3, "HTTPConnectionPool", return_value=fake_pool):
            r = self.client.get(
                "/debug-fetch?url=http://public.example/redirect",
                headers={"Authorization": f"Bearer {self.VALID_SECRET}"},
            )
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.get_json()["error"], "URL is not allowed.")

    def test_ssrf_https_tls_verified_ignores_proxies_caps_2mb_and_test_source_works(self):
        # Verify >2MB stream is capped at 2MB, TLS cert verification is enabled, and HTTP_PROXY is ignored
        big_chunk = b"a" * (1024 * 1024)
        fake_resp = MagicMock()
        fake_resp.status = 200
        fake_resp.headers = {}
        fake_resp.stream.return_value = [big_chunk, big_chunk, big_chunk]  # 3 MB total
        fake_pool = MagicMock()
        fake_pool.request.return_value = fake_resp

        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:8888", "HTTPS_PROXY": "http://127.0.0.1:8888"}), \
             patch.object(server.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             patch.object(server.urllib3, "HTTPSConnectionPool", return_value=fake_pool) as mock_https_pool:
            status, body = server.safe_fetch_url("https://example.org/big")
            self.assertEqual(status, 200)
            self.assertEqual(len(body), server.MAX_RESPONSE_BYTES)
            _, kwargs = mock_https_pool.call_args
            self.assertEqual(kwargs["cert_reqs"], "CERT_REQUIRED")
            self.assertEqual(kwargs["server_hostname"], "example.org")
            self.assertEqual(kwargs["assert_hostname"], "example.org")

        # Verify normal public HTTPS URL works through /test-source
        html_sample = '<html><body><a href="https://example.org/scholarship-2027">Test</a></body></html>'.encode("utf-8")
        fake_resp2 = MagicMock()
        fake_resp2.status = 200
        fake_resp2.headers = {}
        fake_resp2.stream.return_value = [html_sample]
        fake_pool2 = MagicMock()
        fake_pool2.request.return_value = fake_resp2

        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET}), \
             patch.object(server.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             patch.object(server.urllib3, "HTTPSConnectionPool", return_value=fake_pool2):
            r = self.client.post(
                "/test-source",
                headers={"Authorization": f"Bearer {self.VALID_SECRET}"},
                json={"url": "https://example.org/list", "filter_keywords": "scholarship"},
            )
            self.assertEqual(r.status_code, 200)
            data = r.get_json()
            self.assertTrue(data["success"])
            self.assertEqual(data["discovered_urls"], ["https://example.org/scholarship-2027"])


class TestPhase2SupabaseRLSAndAdminEndpoints(unittest.TestCase):
    VALID_SECRET = "test_admin_secret_at_least_24_chars_long"

    def setUp(self):
        self.client = server.app.test_client()
        with server._RATE_LOCK:
            server._ADMIN_RATE_BUCKET.clear()
            server._AUTH_FAIL_BUCKET.clear()

    def test_db_missing_env_fails_loudly(self):
        with patch.dict(os.environ, {"SUPABASE_URL": "", "SUPABASE_SERVICE_ROLE_KEY": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                db.get_supabase_config()

        with patch.dict(os.environ, {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                db.get_supabase_config()

    def test_db_id_validation_prevents_filter_injection(self):
        for bad_id in ("abc&status=eq.approved", "abc.123", "a/b", "", "id with space"):
            with self.assertRaises(ValueError):
                db.validate_id(bad_id, "id")

        self.assertEqual(db.validate_id("opp-123_ABC", "id"), "opp-123_ABC")

        fake_resp = MagicMock()
        fake_resp.json.return_value = [{"id": "opp-123_ABC", "status": "pending"}]
        with patch.dict(os.environ, {"SUPABASE_URL": "https://example.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "svc_secret_value"}), \
             patch.object(db.requests, "get", return_value=fake_resp) as mock_get:
            row = db.get_opportunity_by_id("opp-123_ABC")
            self.assertEqual(row["id"], "opp-123_ABC")
            _, kwargs = mock_get.call_args
            self.assertEqual(kwargs["params"], {"id": "eq.opp-123_ABC", "limit": "1"})

    def test_new_admin_endpoints_require_auth(self):
        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET}):
            self.assertEqual(self.client.get("/pending-opportunities").status_code, 401)
            for path in ("/reject-opportunity", "/upsert-opportunity", "/delete-opportunity", "/sync-pending"):
                self.assertEqual(self.client.post(path, json={"id": "opp-1"}).status_code, 401)

    def test_upsert_and_sync_validation_rejects_bad_inputs_and_whitelists_fields(self):
        headers = {"Authorization": f"Bearer {self.VALID_SECRET}"}
        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET}):
            # Bad link schemes on /upsert-opportunity (javascript: and data:)
            for bad_link in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>"):
                r = self.client.post(
                    "/upsert-opportunity",
                    headers=headers,
                    json={"id": "opp-1", "title": "Test", "category": "jobs", "link": bad_link},
                )
                self.assertEqual(r.status_code, 400)

            # Bad link schemes on /sync-pending
            for bad_link in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>"):
                r = self.client.post(
                    "/sync-pending",
                    headers=headers,
                    json={"items": [{"id": "opp-1", "title": "Test", "category": "jobs", "link": bad_link}]},
                )
                self.assertEqual(r.status_code, 400)

            # Bad status
            r = self.client.post(
                "/upsert-opportunity",
                headers=headers,
                json={"id": "opp-1", "title": "Test", "category": "jobs", "status": "hacked"},
            )
            self.assertEqual(r.status_code, 400)

            # Unknown fields stripped via whitelist
            with patch.object(server.db, "upsert_opportunity", side_effect=lambda o: o) as mock_upsert:
                r = self.client.post(
                    "/upsert-opportunity",
                    headers=headers,
                    json={
                        "id": "opp-1",
                        "title": "Test",
                        "category": "jobs",
                        "link": "https://example.org/apply",
                        "evil_col": "injected",
                        "created_at": "1999-01-01",
                    },
                )
                self.assertEqual(r.status_code, 200)
                stored = mock_upsert.call_args[0][0]
                self.assertNotIn("evil_col", stored)
                self.assertNotIn("created_at", stored)
                self.assertEqual(stored["status"], "approved")

            # Sync item count cap (>100 rejected)
            too_many = [{"id": f"opp-{i}", "title": "T", "category": "jobs"} for i in range(101)]
            r = self.client.post("/sync-pending", headers=headers, json={"items": too_many})
            self.assertEqual(r.status_code, 400)

    def test_approve_opportunity_db_first_and_idempotent(self):
        headers = {"Authorization": f"Bearer {self.VALID_SECRET}"}
        with patch.dict(os.environ, {"ADMIN_SECRET": self.VALID_SECRET}):
            # 1. Already approved -> idempotent 200, no DB update, no notifications
            with patch.object(server.db, "get_opportunity_by_id", return_value={"id": "opp-1", "title": "T", "status": "approved"}), \
                 patch.object(server.db, "update_opportunity_fields") as mock_upd:
                r = self.client.post("/approve-opportunity", headers=headers, json={"id": "opp-1"})
                self.assertEqual(r.status_code, 200)
                data = r.get_json()
                self.assertTrue(data["already_approved"])
                self.assertFalse(data["whatsapp_sent"])
                self.assertFalse(data["telegram_sent"])
                mock_upd.assert_not_called()

            # 2. DB update failure -> 500 and no notifications
            with patch.object(server.db, "get_opportunity_by_id", return_value={"id": "opp-2", "title": "T", "status": "pending"}), \
                 patch.object(server.db, "update_opportunity_fields", return_value=None):
                r = self.client.post("/approve-opportunity", headers=headers, json={"id": "opp-2"})
                self.assertEqual(r.status_code, 500)


class TestPhase4WebhookAndOrigins(unittest.TestCase):
    APP_SECRET = "meta_app_secret_for_unit_tests_123456"

    def setUp(self):
        self.client = server.app.test_client()
        with server.seen_message_ids_lock:
            server.in_memory_seen_ids.clear()

    def _sign(self, raw_bytes: bytes, secret: str = None) -> str:
        import hashlib, hmac
        s = secret if secret is not None else self.APP_SECRET
        return "sha256=" + hmac.new(s.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest()

    def test_meta_app_secret_missing_fails_loudly(self):
        with patch.dict(os.environ, {"META_APP_SECRET": ""}):
            with self.assertRaises(RuntimeError):
                server.get_meta_app_secret()

    def test_webhook_post_missing_or_invalid_signature_returns_403(self):
        raw = b'{"entry":[]}'
        with patch.dict(os.environ, {"META_APP_SECRET": self.APP_SECRET}), \
             patch.object(server, "safe_handle_message") as mock_handle:
            r_missing = self.client.post("/webhook", data=raw, content_type="application/json")
            self.assertEqual(r_missing.status_code, 403)
            mock_handle.assert_not_called()

            r_bad = self.client.post(
                "/webhook",
                data=raw,
                content_type="application/json",
                headers={"X-Hub-Signature-256": "sha256=deadbeef"},
            )
            self.assertEqual(r_bad.status_code, 403)
            mock_handle.assert_not_called()

    def test_webhook_post_valid_signature_returns_200(self):
        raw = b'{"entry":[]}'
        sig = self._sign(raw)
        with patch.dict(os.environ, {"META_APP_SECRET": self.APP_SECRET}), \
             patch.object(server, "safe_handle_message") as mock_handle:
            r_ok = self.client.post(
                "/webhook",
                data=raw,
                content_type="application/json",
                headers={"X-Hub-Signature-256": sig},
            )
            self.assertEqual(r_ok.status_code, 200)
            mock_handle.assert_called_once()

    def test_webhook_post_valid_signature_non_allowlisted_sender_returns_200_and_executes_nothing(self):
        import json
        payload = {
            "entry": [{"changes": [{"value": {"messages": [{"id": "wamid.unauth1", "from": "+91 11111-11111", "type": "text", "text": {"body": "APPROVE 1"}}]}}]}]
        }
        raw = json.dumps(payload).encode("utf-8")
        sig = self._sign(raw)
        with patch.dict(os.environ, {"META_APP_SECRET": self.APP_SECRET, "ADMIN_PHONE_NUMBERS": "+91 99113-40423", "ADMIN_WAID": ""}), \
             patch.object(server.db, "get_bot_state", return_value={"seen_message_ids": []}), \
             patch.object(server.db, "save_bot_state", return_value=True), \
             patch.object(whatsapp_notify, "process_admin_decision") as mock_decision, \
             patch.object(whatsapp_notify, "send_pending_list_to_admin") as mock_list:
            # Run background thread synchronously so we can assert nothing executed
            with patch.object(server.threading, "Thread", side_effect=lambda target, args: type("SyncThread", (), {"daemon": True, "start": lambda s: target(*args)})()):
                r = self.client.post(
                    "/webhook",
                    data=raw,
                    content_type="application/json",
                    headers={"X-Hub-Signature-256": sig},
                )
            self.assertEqual(r.status_code, 200)
            mock_decision.assert_not_called()
            mock_list.assert_not_called()

    def test_admin_phone_numbers_allowlist(self):
        payload_unauth = {
            "entry": [{"changes": [{"value": {"messages": [{"id": "m1", "from": "+911111111111", "type": "text", "text": {"body": "LIST"}}]}}]}]
        }
        payload_auth = {
            "entry": [{"changes": [{"value": {"messages": [{"id": "m2", "from": "+919911340423", "type": "text", "text": {"body": "LIST"}}]}}]}]
        }
        with patch.dict(os.environ, {"ADMIN_PHONE_NUMBERS": "919911340423", "ADMIN_WAID": ""}), \
             patch.object(whatsapp_notify, "send_pending_list_to_admin") as mock_list:
            whatsapp_notify.handle_incoming_whatsapp_message(payload_unauth)
            mock_list.assert_not_called()

            whatsapp_notify.handle_incoming_whatsapp_message(payload_auth)
            mock_list.assert_called_once_with(reply_to="919911340423")

        with patch.dict(os.environ, {"ADMIN_PHONE_NUMBERS": "", "ADMIN_WAID": ""}), \
             patch.object(whatsapp_notify, "send_pending_list_to_admin") as mock_list:
            whatsapp_notify.handle_incoming_whatsapp_message(payload_auth)
            mock_list.assert_not_called()

    def test_duplicate_message_id_ignored(self):
        body = {
            "entry": [{"changes": [{"value": {"messages": [{"id": "wamid.dup123", "from": "919911340423", "type": "text", "text": {"body": "LIST"}}]}}]}]
        }
        with patch.object(server.db, "get_bot_state", return_value={"seen_message_ids": []}), \
             patch.object(server.db, "save_bot_state", return_value=True), \
             patch.object(whatsapp_notify, "handle_incoming_whatsapp_message") as mock_wa:
            server.safe_handle_message(body)
            server.safe_handle_message(body)
            mock_wa.assert_called_once()

    def test_batch_webhook_processes_all_messages_and_deduplicates(self):
        body = {
            "entry": [
                {"changes": [{"value": {"messages": [
                    {"id": "wamid.b1", "from": "919911340423", "type": "text", "text": {"body": "LIST"}},
                    {"id": "wamid.b2", "from": "919911340423", "type": "text", "text": {"body": "LIST"}},
                ]}}]},
                {"changes": [{"value": {"messages": [
                    {"id": "wamid.b2", "from": "919911340423", "type": "text", "text": {"body": "LIST"}},
                    {"id": "wamid.b3", "from": "919911340423", "type": "text", "text": {"body": "LIST"}},
                ]}}]},
            ]
        }
        with patch.object(server.db, "get_bot_state", return_value={"seen_message_ids": []}), \
             patch.object(server.db, "save_bot_state", return_value=True), \
             patch.object(whatsapp_notify, "handle_incoming_whatsapp_message") as mock_wa:
            server.safe_handle_message(body)
            self.assertEqual(mock_wa.call_count, 3)

    def test_old_vercel_origin_removed_and_telegram_portal_url_updated(self):
        with patch.dict(os.environ, {"ADMIN_SECRET": "test_admin_secret_at_least_24_chars_long"}):
            r_old = self.client.post(
                "/verify-admin",
                headers={"Authorization": "Bearer test_admin_secret_at_least_24_chars_long", "Origin": "https://ekayan-info-portal.vercel.app"},
            )
            self.assertIsNone(r_old.headers.get("Access-Control-Allow-Origin"))

        import telegram_notify
        self.assertEqual(telegram_notify.PORTAL_BASE_URL, "https://ekayan-info-portal-pi.vercel.app")


class TestPhase3XSSAndUrlSanitization(unittest.TestCase):
    def test_scraper_sanitize_http_url_payloads(self):
        for bad in (
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "file:///etc/passwd",
            "vbscript:msgbox(1)",
            "http://example.com/<script>",
            "not a valid host",
        ):
            self.assertEqual(scraper.sanitize_http_url(bad), "")
            self.assertFalse(scraper.is_safe_http_url(bad))

        self.assertEqual(scraper.sanitize_http_url("erp.awesindia.edu.in"), "https://erp.awesindia.edu.in")
        self.assertEqual(scraper.sanitize_http_url("https://example.org/apply?id=1"), "https://example.org/apply?id=1")
        self.assertEqual(scraper.sanitize_http_url("http://example.org/path"), "http://example.org/path")

    def test_js_escape_html_and_sanitize_url_with_real_payloads(self):
        import shutil, subprocess
        node_bin = shutil.which("node")
        if node_bin:
            js_script = r"""
const fs = require('fs');
const path = require('path');
global.window = { location: { hostname: 'ekayan-info-portal-pi.vercel.app' }, supabase: null };
const code = fs.readFileSync(path.join(process.cwd(), 'js', 'config.js'), 'utf8');
eval(code);

const xss1 = '<img src=x onerror=alert(1)>';
const xss2 = '"><script>';
const badUrl = 'javascript:alert(1)';
const idWithQuote = 'opp-1" onclick="alert(1)';

const e1 = window.escapeHtml(xss1);
const e2 = window.escapeHtml(xss2);
const eId = window.escapeHtml(idWithQuote);
if (e1.includes('<') || e1.includes('>')) throw new Error('xss1 not escaped: ' + e1);
if (e2.includes('"') || e2.includes('<')) throw new Error('xss2 not escaped: ' + e2);
if (eId.includes('"')) throw new Error('quote in id not escaped: ' + eId);

if (window.sanitizeHttpUrl(badUrl) !== '') throw new Error('javascript: url not blocked');
if (window.sanitizeHttpUrl('data:text/html,<script>') !== '') throw new Error('data: url not blocked');
if (window.sanitizeHttpUrl('erp.awesindia.edu.in') !== 'https://erp.awesindia.edu.in/') {
  throw new Error('schemeless host normalization failed: ' + window.sanitizeHttpUrl('erp.awesindia.edu.in'));
}
if (window.sanitizeHttpUrl('https://example.org/form') !== 'https://example.org/form') {
  throw new Error('https url failed');
}
console.log('NODE_XSS_OK');
"""
            res = subprocess.run(
                [node_bin, "-e", js_script],
                cwd=os.path.dirname(os.path.dirname(__file__)),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("NODE_XSS_OK", res.stdout)

    def test_target_blank_links_have_noopener_noreferrer(self):
        repo_root = os.path.dirname(os.path.dirname(__file__))
        for fname in ("portal.js", "opportunity.js", "review.js", "sources.js", "admin.js"):
            with open(os.path.join(repo_root, "js", fname), encoding="utf-8") as f:
                content = f.read()
            if 'target="_blank"' in content:
                self.assertIn('rel="noopener noreferrer"', content, f"Missing rel=noopener noreferrer in {fname}")


class TestStep5TitleLinkMismatchGuard(unittest.TestCase):
    def test_real_mismatch_cases_are_flagged_not_dropped(self):
        today = date(2026, 12, 20)

        # 1. University of York, Mumbai linking to UP Sainik School article
        york_item = {
            "title": "University of York, Mumbai - UG & PG Admissions 2027",
            "link": "https://school.careers360.com/articles/up-sainik-school-admission",
            "deadline": None,
            "description": "Admissions 2027",
        }
        ok, reason, needs_review = scraper.filter_valid_opportunity(
            york_item,
            "https://school.careers360.com/articles/up-sainik-school-admission-2026-27",
            today_date=today,
            multi_item=False,
            page_heading="UP Sainik School Admission 2026-27",
        )
        self.assertTrue(ok)
        self.assertTrue(needs_review)
        self.assertEqual(reason, "verify_link_mismatch")

        # 2. Navyug School Admission linking to exams.nta.ac.in/NSSNET (trusted .ac.in domain)
        navyug_item = {
            "title": "Navyug School Admission 2027",
            "link": "https://exams.nta.ac.in/NSSNET",
            "deadline": None,
            "description": "NSSNET 2027",
        }
        # Trusted domain is exempt from URL-slug check when page title matches
        ok2, reason2, nr2 = scraper.filter_valid_opportunity(
            navyug_item,
            "https://school.careers360.com/articles/navyug-school-admission",
            today_date=today,
            multi_item=False,
            page_heading="Navyug School Admission 2027",
        )
        self.assertTrue(ok2)
        self.assertFalse(nr2)
        self.assertEqual(reason2, "ok")

        # Trusted domain is NOT exempt from page <title>/<h1> check when page heading mismatches
        ok2_bad, _, nr2_bad = scraper.filter_valid_opportunity(
            navyug_item,
            "https://school.careers360.com/articles/unrelated-exam",
            today_date=today,
            multi_item=False,
            page_heading="Unrelated Entrance Exam 2027",
        )
        self.assertTrue(ok2_bad)
        self.assertTrue(nr2_bad)

        # 3. Dr Gita Piramal Scholarship linking to Oxford article
        piramal_item = {
            "title": "Dr Gita Piramal Scholarship",
            "link": "https://www.buddy4study.com/article/oxford-university-college-announces-scholarship-program-for-indian-students",
            "deadline": None,
            "description": "Scholarship details",
        }
        ok3, reason3, nr3 = scraper.filter_valid_opportunity(
            piramal_item,
            "https://www.buddy4study.com/article/oxford-university-college-announces-scholarship-program-for-indian-students",
            today_date=today,
            multi_item=False,
            page_heading="Oxford University College Announces Scholarship Program for Indian Students",
        )
        self.assertTrue(ok3)
        self.assertTrue(nr3)
        self.assertEqual(reason3, "verify_link_mismatch")

        # 4. Correct item passes without flagging
        mht_cet_item = {
            "title": "MHT CET (Maharashtra Common Entrance Test)",
            "link": "https://admission.aglasem.com/mht-cet/",
            "deadline": "2027-03-15",
            "description": "Maharashtra CET Cell entrance test",
        }
        ok4, reason4, nr4 = scraper.filter_valid_opportunity(
            mht_cet_item,
            "https://aglasem.com/exams/mhtcet",
            today_date=today,
            multi_item=False,
            page_heading="MHT CET 2027 Application Form, Exam Dates, Syllabus",
        )
        self.assertTrue(ok4)
        self.assertFalse(nr4)
        self.assertEqual(reason4, "ok")


if __name__ == "__main__":
    unittest.main()
