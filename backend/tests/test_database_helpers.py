import unittest
from database_helpers import catalogue_revision, ordered_link_ids, prepare_import_documents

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

    def test_complete_export_preserves_rank_gaps(self):
        rows = [
            {"id": "b", "custom_order": 9, "created_at": NOW, "updated_at": NOW},
            {"id": "a", "custom_order": 2, "created_at": NOW, "updated_at": NOW},
        ]
        self.assertEqual(prepare_import_documents(rows, NOW), list(reversed(rows)))

    def test_preview_revision_allows_clicks_but_detects_content_changes(self):
        catalogue = {"settings": {"sort_mode": "custom"}, "links": [
            {"id": "a", "title": "A", "custom_order": 2, "clicks": 0, "updated_at": NOW},
            {"id": "b", "title": "B", "custom_order": 3, "clicks": 1, "updated_at": NOW},
        ]}
        revision = catalogue_revision(catalogue)
        catalogue["links"].reverse()
        catalogue["links"][0].update(clicks=8, updated_at="2026-02-01T00:00:00+00:00")
        self.assertEqual(catalogue_revision(catalogue), revision)
        catalogue["links"][0]["title"] = "Changed"
        self.assertNotEqual(catalogue_revision(catalogue), revision)


if __name__ == "__main__":
    unittest.main()
