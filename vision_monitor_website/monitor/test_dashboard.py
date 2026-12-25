import json
from datetime import datetime, timedelta
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from .dashboard import activity, classify, stamp, CAMERAS, camera_names
from .consumers import MonitorAlertConsumer


class DashboardTests(TestCase):
    def test_state_changes(self):
        now = datetime.now()
        row = [now, now, now, "kitchen_presence", None]
        for value, expected in [(None, "uncertain"), ("present", "present"), ("bad", "uncertain")]:
            row[-1] = value
            self.assertEqual(classify(now, now, row)[1], expected)
        later = now + timedelta(seconds=121)
        row[2] = later
        self.assertEqual(classify(later, later, row)[1], "stale")
        self.assertEqual(classify(later, now, row)[1], "stale")
        self.assertEqual(classify(now, later, row)[1], "stale")
        self.assertEqual(classify(now, now, [now, now, now, "altar_curtain", "closed"])[1], "closed")
        self.assertIsNone(stamp(b"bad"))

    def test_key_formats(self):
        for index, key in CAMERAS.items():
            name = camera_names[key]
            for identity in (name, f"{name} {index}", key):
                raw = json.dumps({"camera_states": {identity: "Single person present"}})
                self.assertEqual(activity(raw), {index: "one person"})


class AlertTests(IsolatedAsyncioTestCase):
    async def test_no_caption(self):
        socket = MonitorAlertConsumer()
        socket.send = AsyncMock()
        await socket.send_message({"message": "caption"})
        socket.send.assert_not_called()
        index, key = next(iter(CAMERAS.items()))
        data = dict(type="alert", camera_id=f"{camera_names[key]} {index}", alert_type="ALERT")
        await socket.send_message({"message": json.dumps(data)})
        self.assertEqual(json.loads(socket.send.call_args.kwargs["text_data"]),
                         {"index": index, "status": "alert"})
