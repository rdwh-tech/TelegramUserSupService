import unittest
from unittest.mock import AsyncMock, Mock

from bot import texts
from bot.services.system_events import (
    InvalidSystemEventPayloadError,
    refresh_company_config,
    ticket_status_notification,
    validate_bot_replaced,
)


class SystemEventTests(unittest.IsolatedAsyncioTestCase):
    def test_waiting_for_customer_generates_notification(self):
        payload = {
            "old_status": "in_progress",
            "new_status": "waiting_client",
            "trigger_type": "operator_wait_client",
        }
        self.assertEqual(
            ticket_status_notification(payload, 1042),
            texts.TICKET_WAITING_CLIENT.format(ticket_number=1042),
        )

    def test_client_reopen_generates_notification(self):
        payload = {
            "old_status": "closed",
            "new_status": "new",
            "trigger_type": "client_reopen",
        }
        self.assertEqual(
            ticket_status_notification(payload, 1042),
            texts.TICKET_REOPENED.format(ticket_number=1042),
        )

    def test_operator_reopen_generates_notification(self):
        payload = {
            "old_status": "closed",
            "new_status": "new",
            "trigger_type": "operator_reopen",
        }
        self.assertIn("1042", ticket_status_notification(payload, 1042))

    def test_reassigned_ticket_returns_to_queue(self):
        payload = {
            "old_status": "in_progress",
            "new_status": "new",
            "trigger_type": "system_reassign",
        }
        self.assertEqual(
            ticket_status_notification(payload, 42),
            texts.TICKET_RETURNED_TO_QUEUE.format(ticket_number=42),
        )

    def test_reassign_l1_and_l2_allowed_transitions(self):
        for old in ("in_progress", "waiting_client"):
            for new in ("new", "in_progress"):
                with self.subTest(old=old, new=new):
                    self.assertEqual(ticket_status_notification({
                        "old_status": old, "new_status": new, "trigger_type": "system_reassign",
                    }, 42), texts.TICKET_RETURNED_TO_QUEUE.format(ticket_number=42))

    def test_reassign_does_not_accept_closed_or_new_ticket(self):
        for old in ("new", "closed"):
            with self.subTest(old=old), self.assertRaises(InvalidSystemEventPayloadError):
                ticket_status_notification({
                    "old_status": old, "new_status": "in_progress", "trigger_type": "system_reassign",
                }, 42)

    def test_client_message_does_not_send_duplicate_notification(self):
        payload = {
            "old_status": "waiting_client",
            "new_status": "in_progress",
            "trigger_type": "client_message",
        }
        self.assertIsNone(ticket_status_notification(payload, 1042))

    def test_invalid_transition_rejected(self):
        payload = {
            "old_status": "in_progress",
            "new_status": "waiting_client",
            "trigger_type": "system_reassign",
        }
        with self.assertRaises(InvalidSystemEventPayloadError):
            ticket_status_notification(payload, 1042)

    def test_duplicate_status_rejected(self):
        payload = {
            "old_status": "new",
            "new_status": "new",
            "trigger_type": "client_reopen",
        }
        with self.assertRaises(InvalidSystemEventPayloadError):
            ticket_status_notification(payload, 1042)

    def test_invalid_status_data_rejected(self):
        payload = {
            "old_status": ["closed"],
            "new_status": "new",
            "trigger_type": "operator_reopen",
        }
        with self.assertRaises(InvalidSystemEventPayloadError):
            ticket_status_notification(payload, 1042)

    def test_closed_status_must_use_dedicated_event(self):
        payload = {
            "old_status": "in_progress",
            "new_status": "closed",
            "trigger_type": "operator_wait_client",
        }
        with self.assertRaises(InvalidSystemEventPayloadError):
            ticket_status_notification(payload, 1042)

    async def test_config_updated_refreshes_both_caches(self):
        api = Mock()
        api.get_config = AsyncMock()
        api.get_faq = AsyncMock()
        await refresh_company_config(api, {"changed": ["faq", "welcome_message"]})
        api.get_config.assert_awaited_once_with(refresh=True)
        api.get_faq.assert_awaited_once_with(refresh=True)

    async def test_empty_changed_still_refreshes(self):
        api = Mock()
        api.get_config = AsyncMock()
        api.get_faq = AsyncMock()
        await refresh_company_config(api, {"changed": []})
        api.get_config.assert_awaited_once_with(refresh=True)
        api.get_faq.assert_awaited_once_with(refresh=True)

    async def test_invalid_config_update_has_no_api_calls(self):
        api = Mock()
        api.get_config = AsyncMock()
        api.get_faq = AsyncMock()
        with self.assertRaises(InvalidSystemEventPayloadError):
            await refresh_company_config(api, {"changed": "faq"})
        api.get_config.assert_not_awaited()
        api.get_faq.assert_not_awaited()

    async def test_config_refresh_failure_propagates(self):
        api = Mock()
        api.get_config = AsyncMock(side_effect=RuntimeError("temporary error"))
        api.get_faq = AsyncMock()
        with self.assertRaises(RuntimeError):
            await refresh_company_config(api, {"changed": ["faq"]})
        api.get_faq.assert_not_awaited()

    def test_replacement_timestamp_must_be_utc(self):
        validate_bot_replaced({"replaced_at": "2026-11-19T12:00:00Z"})
        with self.assertRaises(InvalidSystemEventPayloadError):
            validate_bot_replaced({"replaced_at": "2026-11-19T12:00:00+03:00"})

    def test_replacement_timestamp_must_be_valid(self):
        with self.assertRaises(InvalidSystemEventPayloadError):
            validate_bot_replaced({"replaced_at": "not a date"})


if __name__ == "__main__":
    unittest.main()
