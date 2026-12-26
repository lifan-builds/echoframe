# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase, mock

from echoframe import recover_foreground as recovery


class ForegroundTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 26, 21, 30, tzinfo=timezone.utc)
        self.args = SimpleNamespace(
            frame="http://frame", display="192.0.2.1", ha="http://ha",
            hours=recovery.hours("21:00-06:00"), timer=["timer"], media=["tv", "speaker"],
            script="script.resume", occupied="kitchen",
        )
        self.client = dict(ip=self.args.display, role="display",
                           last_foreground=(self.now - timedelta(seconds=66)).isoformat())
        self.status = dict(clients=[self.client], paused=False)
        self.entities = dict(timer="idle", tv="off", speaker="idle", kitchen="on")
        self.http = mock.patch.object(recovery, "urlopen").start()
        self.read = mock.patch.object(recovery, "read_json", side_effect=self.get).start()
        self.addCleanup(mock.patch.stopall)

    def get(self, url, token=None):
        if url == "http://frame/api/status":
            self.assertIsNone(token)
            return self.status
        self.assertEqual((url, token), ("http://ha/api/states", "token"))
        return [dict(entity_id=k, state=v) for k, v in self.entities.items()]

    def check(self, retry=None):
        return recovery.check(self.args, "token", self.now, retry or self.now)

    def test_reopen_once_after_three_misses_then_cool_down(self):
        retry = self.check()
        self.check(retry)
        self.http.assert_called_once()
        request = self.http.call_args.args[0]
        self.assertEqual(request.full_url, "http://ha/api/services/script/turn_on")
        self.assertEqual(request.data, b'{"entity_id": "script.resume"}')
        self.assertEqual(request.get_header("Authorization"), "Bearer token")

    def test_yield_to_activity_and_unknown_status(self):
        for entity, value in [("kitchen", "off"), ("timer", "active"), ("timer", "paused"),
                              ("tv", "playing"), ("speaker", "paused"), ("tv", "unavailable")]:
            with self.subTest(entity=entity, value=value), mock.patch.dict(self.entities, {entity: value}):
                self.check()
        del self.entities["timer"]
        self.check()
        self.http.assert_not_called()

    def test_only_previous_foreground_display_during_configured_hours(self):
        for field, value in [("ip", "192.0.2.2"), ("role", "viewer"), ("last_foreground", None),
                             ("last_foreground", self.now.isoformat())]:
            with mock.patch.dict(self.client, {field: value}):
                self.check()
        with mock.patch.dict(self.status, {"paused": True}):
            self.check()
        self.now = self.now.replace(hour=12)
        self.check()
        self.http.assert_not_called()

    def test_foreground_return_during_ha_read_cancels_launch(self):
        self.read.side_effect = [self.status, self.get("http://ha/api/states", "token"),
                                 dict(clients=[dict(self.client, last_foreground=self.now.isoformat())], paused=False)]
        self.check()
        self.http.assert_not_called()
