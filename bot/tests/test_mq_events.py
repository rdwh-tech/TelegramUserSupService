import json
import unittest
from uuid import uuid4

from bot.services.mq_events import (
    InvalidEventError,
    UnsupportedEventVersion,
    parse_event,
)


class TestMqEvents(unittest.TestCase):
    def setUp(self):
        self.event = {
            "event_id": str(uuid4()),
            "event_type": "ticket.taken",
            "schema_version": 1,
            "occurred_at": "2026-11-19T10:15:30Z",
            "company_id": str(uuid4()),
            "correlation_id": str(uuid4()),
            "payload": {"telegram_chat_id": 123, "ticket_id": str(uuid4())},
        }

    def parse(self):
        return parse_event(json.dumps(self.event).encode("utf-8"))

    def test_valid_event(self):
        parsed = self.parse()
        self.assertEqual(parsed.event_type, "ticket.taken")
        self.assertEqual(parsed.event_id, self.event["event_id"])
        self.assertEqual(parsed.payload["telegram_chat_id"], 123)
        self.assertEqual(parsed.occurred_at.isoformat(), "2026-11-19T10:15:30+00:00")

    def test_unknown_type_is_not_invalid(self):
        self.event["event_type"] = "future.event"
        self.assertEqual(self.parse().event_type, "future.event")

    def test_new_payload_fields_are_allowed(self):
        self.event["payload"]["new_field"] = {"enabled": True}
        self.assertTrue(self.parse().payload["new_field"]["enabled"])

    def test_unsupported_version(self):
        self.event["schema_version"] = 2
        with self.assertRaises(UnsupportedEventVersion):
            self.parse()

    def test_malformed_json_and_utf8(self):
        for raw in (b"{broken", b"\xff", b"[]"):
            with self.subTest(raw=raw), self.assertRaises(InvalidEventError):
                parse_event(raw)

    def test_invalid_identifiers(self):
        for field in ("event_id", "company_id", "correlation_id"):
            with self.subTest(field=field):
                previous = self.event[field]
                self.event[field] = "not-a-uuid"
                with self.assertRaises(InvalidEventError):
                    self.parse()
                self.event[field] = previous

    def test_invalid_time(self):
        for value in ("invalid", "2026-11-19T10:15:30", "2026-11-19T13:15:30+03:00"):
            with self.subTest(value=value):
                self.event["occurred_at"] = value
                with self.assertRaises(InvalidEventError):
                    self.parse()

    def test_invalid_payload_and_version(self):
        for field, value in (("payload", None), ("schema_version", True), ("event_type", "")):
            with self.subTest(field=field):
                previous = self.event[field]
                self.event[field] = value
                with self.assertRaises(InvalidEventError):
                    self.parse()
                self.event[field] = previous


if __name__ == "__main__":
    unittest.main()
