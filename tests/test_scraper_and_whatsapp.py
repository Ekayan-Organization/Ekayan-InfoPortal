import os
import sys
import unittest
from datetime import date
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scraper
import whatsapp_notify
import db


FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


class TestScraperDeterministicFilters(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 7)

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

            restored = db.restore_pending_from_backup(backup_key)
            self.assertEqual(restored, 2)
            self.assertEqual(statuses["ai-1"], "pending")
            self.assertEqual(statuses["ai-2"], "pending")


if __name__ == "__main__":
    unittest.main()
