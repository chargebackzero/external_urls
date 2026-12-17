import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bson import ObjectId
from pymongo.errors import PyMongoError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database import persistence


class DatabasePersistenceTests(unittest.TestCase):
    def test_api_record_saves_request_response_and_timestamp(self):
        record_id = ObjectId()
        insert_result = Mock(inserted_id=record_id)

        with patch.object(
            persistence._collections["page_crawl"],
            "insert_one",
            return_value=insert_result,
        ) as insert_one:
            saved_id = persistence.save_api_record(
                "page_crawl",
                {"website_url": "https://merchant.example/"},
                {"status": "success", "data": {"pages": []}},
                diagnostics={"crawl_errors": []},
            )

        document = insert_one.call_args.args[0]
        self.assertEqual(saved_id, str(record_id))
        self.assertEqual(document["operation"], "page_crawl")
        self.assertEqual(
            document["request"]["website_url"],
            "https://merchant.example/",
        )
        self.assertEqual(document["response"]["status"], "success")
        self.assertEqual(document["diagnostics"], {"crawl_errors": []})
        self.assertIsNotNone(document["created_at"].tzinfo)
        self.assertEqual(document["created_at"].utcoffset().total_seconds(), 0)

    def test_api_operations_use_descriptive_collections(self):
        self.assertEqual(
            persistence.COLLECTION_NAMES,
            {
                "page_crawl": "page_crawls",
                "external_link_extraction": "external_link_extractions",
            },
        )
        self.assertEqual(
            {
                operation: collection.name
                for operation, collection in persistence._collections.items()
            },
            persistence.COLLECTION_NAMES,
        )

    def test_unsupported_operation_is_rejected(self):
        with self.assertRaisesRegex(
            ValueError,
            "Unsupported API operation: unknown_operation",
        ):
            persistence.save_api_record(
                "unknown_operation",
                {},
                {},
            )

    def test_database_write_errors_are_not_silently_ignored(self):
        with patch.object(
            persistence._collections["page_crawl"],
            "insert_one",
            side_effect=PyMongoError("database unavailable"),
        ):
            with self.assertRaises(
                persistence.DatabasePersistenceError
            ) as raised:
                persistence.save_api_record(
                    "page_crawl",
                    {"website_url": "https://merchant.example/"},
                    {"status": "success", "data": {}},
                )

        self.assertIsInstance(raised.exception.__cause__, PyMongoError)


if __name__ == "__main__":
    unittest.main()
