import unittest
from database_helpers import ordered_link_ids, prepare_import_documents

NOW = "2026-01-01T00:00:00+00:00"


class DatabaseHelpersTests(unittest.TestCase):
    def test_partial_reorder_preserves_remaining_links(self):
        current = [
            {"id": "a", "custom_order": 0, "title": "A"},
            {"id": "b", "custom_order": 1, "title": "B"},
            {"id": "c", "custom_order": 2, "title": "C"},
        ]
        self.assertEqual(ordered_link_ids(["b"], current), ["b", "a", "c"])
        for invalid in (["a", "a"], ["missing"]):
            with self.assertRaises(ValueError):
                ordered_link_ids(invalid, current)

    def test_import_normalizes_order_and_dates(self):
        rows = [{"id": "a", "custom_order": 9}, {"id": "b", "custom_order": None, "created_at": "2025-01-01"}]
        output = prepare_import_documents(rows, NOW)
        self.assertEqual([x["id"] for x in output], ["b", "a"])
        self.assertEqual([x["custom_order"] for x in output], [0, 1])
        self.assertEqual(output[0]["created_at"], "2025-01-01T00:00:00+00:00")
        self.assertEqual(output[1]["created_at"], NOW)
        self.assertEqual(rows[0]["custom_order"], 9)

    def test_import_rejects_duplicate_or_invalid_date(self):
        for rows in ([{"id": "a"}, {"id": "a"}], [{"created_at": "bad"}]):
            with self.assertRaises(ValueError):
                prepare_import_documents(rows, NOW)

    def test_empty_import(self):
        self.assertEqual(prepare_import_documents([], NOW), [])


if __name__ == "__main__":
    unittest.main()
