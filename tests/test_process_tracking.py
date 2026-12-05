import threading
import time
import unittest
from types import SimpleNamespace

from roseblox.backend.process_tracking import ProcessSessionTracker, ProcessTrackingUpdate


class ProcessSessionTrackerTests(unittest.TestCase):
    def make_session(self):
        return SimpleNamespace(process=SimpleNamespace(poll=lambda: None))

    def test_register_publishes_discovery_updates(self):
        session = self.make_session()
        snapshot = object()
        published = []
        ready = threading.Event()

        def discover(received_session, *, timeout):
            self.assertIs(received_session, session)
            self.assertEqual(timeout, 0.5)
            return snapshot

        def publish(update):
            published.append(update)
            ready.set()

        tracker = ProcessSessionTracker(
            publish,
            poll_interval=10,
            query_timeout=0.5,
            discover=discover,
        )
        try:
            self.assertTrue(tracker.register("player-1", session))
            self.assertTrue(ready.wait(1))
        finally:
            tracker.stop()

        self.assertEqual(len(published), 1)
        self.assertIsInstance(published[0], ProcessTrackingUpdate)
        self.assertEqual(published[0].installation_id, "player-1")
        self.assertEqual(published[0].session_token, id(session))
        self.assertFalse(hasattr(published[0], "session"))
        self.assertIs(published[0].snapshot, snapshot)
        self.assertIsNone(published[0].error)

    def test_duplicate_registration_for_same_session_is_ignored(self):
        session = self.make_session()
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def discover(*_args, **_kwargs):
            calls.append(1)
            entered.set()
            release.wait(1)
            return object()

        tracker = ProcessSessionTracker(
            lambda _update: None,
            poll_interval=10,
            discover=discover,
        )
        try:
            self.assertTrue(tracker.register("player-1", session))
            self.assertTrue(entered.wait(1))
            self.assertFalse(tracker.register("player-1", session))
            self.assertEqual(len(calls), 1)
        finally:
            release.set()
            tracker.stop()

    def test_unregister_prevents_late_publication(self):
        session = self.make_session()
        entered = threading.Event()
        release = threading.Event()
        published = []

        def discover(*_args, **_kwargs):
            entered.set()
            release.wait(1)
            return object()

        tracker = ProcessSessionTracker(
            published.append,
            poll_interval=10,
            discover=discover,
        )
        tracker.register("player-1", session)
        self.assertTrue(entered.wait(1))
        self.assertTrue(tracker.unregister("player-1", session))
        release.set()
        time.sleep(0.05)
        tracker.stop()

        self.assertEqual(published, [])

    def test_unregister_does_not_remove_replacement_session(self):
        first = self.make_session()
        second = self.make_session()
        entered = threading.Event()
        release = threading.Event()

        def discover(*_args, **_kwargs):
            entered.set()
            release.wait(1)
            return object()

        tracker = ProcessSessionTracker(
            lambda _update: None,
            poll_interval=10,
            discover=discover,
        )
        try:
            tracker.register("player-1", first)
            self.assertTrue(entered.wait(1))
            self.assertTrue(tracker.register("player-1", second))
            self.assertFalse(tracker.unregister("player-1", first))
        finally:
            release.set()
            tracker.stop()

    def test_discovery_errors_are_published_and_worker_keeps_running(self):
        session = self.make_session()
        published = []
        ready = threading.Event()
        attempts = []

        def discover(*_args, **_kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("temporary query failure")
            return "recovered"

        def publish(update):
            published.append(update)
            if len(published) == 2:
                ready.set()

        tracker = ProcessSessionTracker(
            publish,
            poll_interval=0.01,
            discover=discover,
        )
        try:
            tracker.register("player-1", session)
            self.assertTrue(ready.wait(1))
        finally:
            tracker.stop()

        self.assertEqual(published[0].snapshot, None)
        self.assertIn("temporary query failure", published[0].error)
        self.assertEqual(published[1].snapshot, "recovered")
        self.assertIsNone(published[1].error)

    def test_failed_refresh_retains_last_successful_snapshot(self):
        session = self.make_session()
        published = []
        ready = threading.Event()
        attempts = []

        def discover(*_args, **_kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                return "last-good"
            raise RuntimeError("temporary failure")

        def publish(update):
            published.append(update)
            if len(published) == 2:
                ready.set()

        tracker = ProcessSessionTracker(
            publish,
            poll_interval=0.01,
            discover=discover,
        )
        try:
            tracker.register("player-1", session)
            self.assertTrue(ready.wait(1))
        finally:
            tracker.stop()

        self.assertEqual(published[1].snapshot, "last-good")
        self.assertIn("temporary failure", published[1].error)

    def test_stopped_tracker_rejects_new_sessions(self):
        tracker = ProcessSessionTracker(lambda _update: None)
        tracker.stop()
        self.assertFalse(tracker.register("player-1", self.make_session()))

    def test_session_exit_ends_worker(self):
        running = {"value": True}
        session = SimpleNamespace(
            process=SimpleNamespace(poll=lambda: None if running["value"] else 0)
        )
        entered = threading.Event()
        published = []

        def discover(*_args, **_kwargs):
            entered.set()
            return "snapshot"

        tracker = ProcessSessionTracker(
            published.append,
            poll_interval=0.01,
            discover=discover,
        )
        tracker.register("player-1", session)
        self.assertTrue(entered.wait(1))
        running["value"] = False
        deadline = time.monotonic() + 1
        restarted = False
        while time.monotonic() < deadline:
            if tracker.register("player-1", session):
                restarted = True
                break
            time.sleep(0.01)
        tracker.stop()

        self.assertTrue(restarted, "worker did not release its registration after session exit")
        self.assertTrue(published)
