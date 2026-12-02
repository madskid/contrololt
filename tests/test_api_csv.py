import csv
import io
import unittest

from app.api_master import _csv


class CsvExportTests(unittest.IsolatedAsyncioTestCase):
    async def test_export_is_excel_compatible_and_keeps_columns_separate(self):
        response = _csv([["OLT; A", "active"]], ["OLT", "Status"], "onus.csv")
        raw_body = "".join([chunk async for chunk in response.body_iterator])
        self.assertTrue(raw_body.startswith("\ufeff"))
        body = raw_body.removeprefix("\ufeff")

        self.assertTrue(body.startswith("sep=;\r\n"))
        csv_body = body.split("\r\n", 1)[1]
        rows = list(csv.reader(io.StringIO(csv_body), delimiter=";"))
        self.assertEqual(rows, [["OLT", "Status"], ["OLT; A", "active"]])
