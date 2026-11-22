import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from roseblox.backend.network_history import (
    ConnectionRecord,
    NetworkHistoryStore,
    RegionStat,
    to_export_dict,
    to_markdown,
)


class NetworkHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        patcher = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "data")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = NetworkHistoryStore(self.root / "network_history.json", clock=lambda: 1000.0)

    def tearDown(self):
        self.directory.cleanup()

    def test_record_and_load(self):
        self.store.record("1.2.3.4", place_id=123, job_id="job-1", region="Frankfurt, Germany", ping_ms=24)
        records = self.store.load()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.address, "1.2.3.4")
        self.assertEqual(record.region, "Frankfurt, Germany")
        self.assertEqual(record.best_ping_ms, 24)
        self.assertEqual(record.last_ping_ms, 24)
        self.assertEqual(record.connections, 1)
        self.assertEqual(record.place_id, 123)
        self.assertEqual(record.job_id, "job-1")

    def test_private_loopback_and_non_ip_addresses_are_ignored(self):
        self.store.record("10.0.0.1")
        self.store.record("127.0.0.1")
        self.store.record("192.168.1.1")
        self.store.record("not-an-ip")
        self.assertEqual(self.store.load(), [])

    def test_repeated_connections_bump_count_and_keep_best_ping(self):
        self.store.record("1.2.3.4", region="A", ping_ms=40, timestamp=1000.0)
        self.store.record("1.2.3.4", region="A", ping_ms=22, timestamp=2000.0)
        self.store.record("1.2.3.4", region="A", ping_ms=60, timestamp=3000.0)
        records = self.store.load()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.connections, 3)
        self.assertEqual(record.best_ping_ms, 22)
        self.assertEqual(record.last_ping_ms, 60)
        self.assertEqual(record.last_seen, 3000.0)

    def test_load_returns_newest_first(self):
        self.store.record("1.2.3.4", timestamp=1000.0)
        self.store.record("5.6.7.8", timestamp=3000.0)
        self.store.record("9.10.11.12", timestamp=2000.0)
        self.assertEqual([r.address for r in self.store.load()], ["5.6.7.8", "9.10.11.12", "1.2.3.4"])

    def test_best_regions_ranked_by_ping(self):
        self.store.record("1.1.1.1", region="Frankfurt, Germany", ping_ms=24, timestamp=1000.0)
        self.store.record("2.2.2.2", region="Singapore", ping_ms=180, timestamp=2000.0)
        self.store.record("3.3.3.3", region="Frankfurt, Germany", ping_ms=20, timestamp=3000.0)
        regions = self.store.best_regions()
        self.assertEqual([r.region for r in regions], ["Frankfurt, Germany", "Singapore"])
        frankfurt = regions[0]
        self.assertEqual(frankfurt.best_ping_ms, 20)
        self.assertEqual(frankfurt.connections, 2)
        self.assertEqual(frankfurt.last_seen, 3000.0)

    def test_best_regions_without_ping_sort_after_measured(self):
        self.store.record("1.1.1.1", region="Singapore", ping_ms=180, timestamp=1000.0)
        self.store.record("2.2.2.2", region="Unknown Place", timestamp=2000.0)
        regions = self.store.best_regions()
        self.assertEqual(regions[0].region, "Singapore")
        self.assertIsNone(regions[1].best_ping_ms)

    def test_servers_without_a_region_are_not_in_best_regions(self):
        self.store.record("1.1.1.1", ping_ms=24, timestamp=1000.0)
        self.assertEqual(self.store.best_regions(), [])

    def test_update_ping_does_not_bump_count(self):
        self.store.record("1.2.3.4", region="A", ping_ms=40, timestamp=1000.0)
        self.store.update_ping("1.2.3.4", ping_ms=18)
        record = self.store.load()[0]
        self.assertEqual(record.connections, 1)
        self.assertEqual(record.best_ping_ms, 18)
        self.assertEqual(record.last_ping_ms, 18)

    def test_update_ping_fills_missing_region(self):
        self.store.record("1.2.3.4", timestamp=1000.0)
        self.assertIsNone(self.store.load()[0].region)
        self.store.update_ping("1.2.3.4", region="Frankfurt, Germany", ping_ms=24)
        record = self.store.load()[0]
        self.assertEqual(record.region, "Frankfurt, Germany")
        self.assertEqual(record.best_ping_ms, 24)

    def test_update_ping_ignores_unknown_address(self):
        self.store.update_ping("9.9.9.9", ping_ms=10)
        self.assertEqual(self.store.load(), [])

    def test_persistence_across_store_instances(self):
        self.store.record("1.2.3.4", region="A", ping_ms=24, timestamp=1000.0)
        reopened = NetworkHistoryStore(self.root / "network_history.json")
        records = reopened.load()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].address, "1.2.3.4")
        self.assertEqual(records[0].region, "A")

    def test_corrupted_file_is_rebuilt_from_scratch(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0)
        self.store.path.write_text("{not valid json", encoding="utf-8")
        self.assertEqual(self.store.load(), [])
        self.store.record("5.6.7.8", ping_ms=30, timestamp=2000.0)
        self.assertEqual(len(self.store.load()), 1)
        self.assertEqual(self.store.load()[0].address, "5.6.7.8")

    def test_record_uses_clock_when_timestamp_omitted(self):
        store = NetworkHistoryStore(self.root / "nh.json", clock=lambda: 4242.0)
        store.record("1.2.3.4", ping_ms=24)
        self.assertEqual(store.load()[0].last_seen, 4242.0)

    def test_delete_removes_one_server_and_returns_true(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0)
        self.store.record("5.6.7.8", ping_ms=30, timestamp=2000.0)
        self.assertTrue(self.store.delete("1.2.3.4"))
        self.assertEqual([r.address for r in self.store.load()], ["5.6.7.8"])

    def test_delete_unknown_address_returns_false(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0)
        self.assertFalse(self.store.delete("9.9.9.9"))
        self.assertEqual(len(self.store.load()), 1)

    def test_delete_ignores_private_address(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0)
        self.assertFalse(self.store.delete("127.0.0.1"))
        self.assertEqual(len(self.store.load()), 1)

    def test_clear_removes_every_server(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0)
        self.store.record("5.6.7.8", ping_ms=30, timestamp=2000.0)
        self.store.clear()
        self.assertEqual(self.store.load(), [])

    def test_clear_on_empty_store_is_a_noop(self):
        self.store.clear()
        self.assertEqual(self.store.load(), [])

    def test_load_hides_stale_servers_when_retention_set(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0)
        self.assertEqual(len(self.store.load(retention_days=30)), 1)
        self.store.record("5.6.7.8", ping_ms=30, timestamp=1000.0 - 31 * 86_400)
        visible = [r.address for r in self.store.load(retention_days=30)]
        self.assertEqual(visible, ["1.2.3.4"])
        # The stale record stays on disk until a record() prunes it.
        self.assertEqual(len(self.store.load()), 2)

    def test_load_with_zero_retention_keeps_everything(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0 - 10_000 * 86_400)
        self.assertEqual(len(self.store.load(retention_days=0)), 1)

    def test_record_prunes_servers_older_than_retention(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0 - 31 * 86_400)
        self.store.record("5.6.7.8", ping_ms=30, timestamp=1000.0, retention_days=30)
        self.assertEqual([r.address for r in self.store.load()], ["5.6.7.8"])

    def test_record_respects_max_servers_cap(self):
        for index in range(5):
            self.store.record(f"8.8.8.{index + 1}", ping_ms=24, timestamp=1000.0 + index, max_servers=3)
        kept = [r.address for r in self.store.load()]
        self.assertEqual(len(kept), 3)
        self.assertEqual(kept, ["8.8.8.5", "8.8.8.4", "8.8.8.3"])

    def test_best_regions_honors_retention(self):
        self.store.record("1.1.1.1", region="Frankfurt, Germany", ping_ms=24, timestamp=1000.0 - 31 * 86_400)
        self.store.record("2.2.2.2", region="Singapore", ping_ms=180, timestamp=1000.0)
        regions = self.store.best_regions(retention_days=30)
        self.assertEqual([r.region for r in regions], ["Singapore"])

    def test_prune_removes_stale_servers(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0)
        self.store.record("5.6.7.8", ping_ms=30, timestamp=1000.0 - 31 * 86_400)
        removed = self.store.prune(retention_days=30)
        self.assertEqual(removed, 1)
        self.assertEqual([r.address for r in self.store.load()], ["1.2.3.4"])

    def test_prune_enforces_max_servers_cap(self):
        for index in range(5):
            self.store.record(f"8.8.8.{index + 1}", ping_ms=24, timestamp=1000.0 + index)
        removed = self.store.prune(max_servers=3)
        self.assertEqual(removed, 2)
        kept = [r.address for r in self.store.load()]
        self.assertEqual(len(kept), 3)
        self.assertEqual(kept, ["8.8.8.5", "8.8.8.4", "8.8.8.3"])

    def test_prune_removes_servers_below_min_connections(self):
        self.store.record("1.1.1.1", ping_ms=24, timestamp=1000.0)
        self.store.record("1.1.1.1", ping_ms=20, timestamp=2000.0)
        self.store.record("2.2.2.2", ping_ms=30, timestamp=1000.0)
        removed = self.store.prune(min_connections=2)
        self.assertEqual(removed, 1)
        self.assertEqual([r.address for r in self.store.load()], ["1.1.1.1"])
        self.assertEqual(self.store.load()[0].connections, 2)

    def test_prune_on_empty_store_returns_zero(self):
        self.assertEqual(self.store.prune(retention_days=30, max_servers=10), 0)

    def test_prune_with_no_rules_returns_zero(self):
        self.store.record("1.2.3.4", ping_ms=24, timestamp=1000.0)
        self.assertEqual(self.store.prune(), 0)
        self.assertEqual(len(self.store.load()), 1)

    def test_record_does_not_prune_by_min_connections(self):
        # min_connections is a startup rule only; record() must not drop the server
        # it just added (which always starts at connections=1).
        self.store.record("1.1.1.1", ping_ms=24, timestamp=1000.0)
        self.store.record("2.2.2.2", ping_ms=30, timestamp=2000.0)
        self.assertEqual(
            sorted(r.address for r in self.store.load()), ["1.1.1.1", "2.2.2.2"]
        )

    def test_to_export_dict_has_settings_summary_regions_and_servers(self):
        records = [
            ConnectionRecord(
                address="1.2.3.4", region="Frankfurt, Germany", best_ping_ms=22,
                last_ping_ms=24, connections=3, last_seen=1000.0, place_id=123, job_id="job-1",
            ),
        ]
        regions = [RegionStat(region="Frankfurt, Germany", best_ping_ms=22, connections=3, last_seen=1000.0)]
        data = to_export_dict(
            records, regions,
            record_connections=True, retention_days=30, max_servers=200,
            prune_on_startup=True, min_connections=1, exported_at=1000.0,
        )
        self.assertEqual(data["settings"]["retention_days"], 30)
        self.assertEqual(data["summary"]["servers"], 1)
        self.assertEqual(data["summary"]["total_connections"], 3)
        self.assertEqual(data["summary"]["best_region"], "Frankfurt, Germany")
        self.assertEqual(len(data["regions"]), 1)
        self.assertEqual(data["servers"][0]["address"], "1.2.3.4")
        self.assertEqual(data["servers"][0]["connections"], 3)

    def test_to_export_dict_empty_store(self):
        data = to_export_dict(
            [], [],
            record_connections=False, retention_days=0, max_servers=200,
            prune_on_startup=False, min_connections=1, exported_at=1000.0,
        )
        self.assertEqual(data["summary"]["servers"], 0)
        self.assertIsNone(data["summary"]["best_region"])
        self.assertEqual(data["regions"], [])
        self.assertEqual(data["servers"], [])

    def test_to_markdown_contains_key_sections(self):
        records = [
            ConnectionRecord(
                address="1.2.3.4", region="Frankfurt, Germany", best_ping_ms=22,
                last_ping_ms=24, connections=3, last_seen=1000.0, place_id=123, job_id="job-1",
            ),
        ]
        regions = [RegionStat(region="Frankfurt, Germany", best_ping_ms=22, connections=3, last_seen=1000.0)]
        md = to_markdown(
            records, regions,
            record_connections=True, retention_days=30, max_servers=200,
            prune_on_startup=True, min_connections=1, exported_at=1000.0,
        )
        self.assertIn("# Roseblox network stats", md)
        self.assertIn("## Settings", md)
        self.assertIn("## Summary", md)
        self.assertIn("## Best regions", md)
        self.assertIn("## Servers", md)
        self.assertIn("1.2.3.4", md)
        self.assertIn("Frankfurt, Germany", md)
        self.assertIn("22 ms", md)

    def test_to_markdown_empty_store_has_no_region_or_server_tables(self):
        md = to_markdown(
            [], [],
            record_connections=True, retention_days=30, max_servers=200,
            prune_on_startup=True, min_connections=1, exported_at=1000.0,
        )
        self.assertIn("Servers recorded: 0", md)
        self.assertNotIn("## Best regions", md)
        self.assertNotIn("## Servers", md)


if __name__ == "__main__":
    unittest.main()
