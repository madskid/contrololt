import unittest

from sqlalchemy.dialects import sqlite

from app.api_master import _base_select, _order


class OnuListSortingTests(unittest.TestCase):
    def sql(self, sort_by, sort_dir):
        return str(
            _base_select()
            .order_by(*_order("changed", sort_by, sort_dir))
            .compile(dialect=sqlite.dialect())
        )

    def test_zone_and_splitter_sort_case_insensitively_in_both_directions(self):
        zone_sql = self.sql("zone", "asc")
        splitter_sql = self.sql("splitter", "desc")

        self.assertIn("lower(zones.name) ASC NULLS LAST", zone_sql)
        self.assertIn("lower(odbs.name) DESC NULLS LAST", splitter_sql)

    def test_onu_sort_uses_numeric_location_columns_and_direction(self):
        sql = self.sql("onu", "desc")

        self.assertIn("lower(olts.name) DESC, onus.slot DESC, onus.pon DESC, onus.onu_number DESC", sql)

    def test_default_diagnostics_sort_is_preserved(self):
        sql = self.sql(None, "asc")

        self.assertIn("onus.status_changed_at DESC NULLS LAST", sql)


if __name__ == "__main__":
    unittest.main()
