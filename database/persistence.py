import logging
from datetime import datetime, timezone

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from config.settings import MONGODB_DATABASE, MONGODB_URI

logger = logging.getLogger(__name__)

_client = MongoClient(
    MONGODB_URI,
    serverSelectionTimeoutMS=5000,
)
COLLECTION_NAMES = {
    "page_crawl": "page_crawls",
    "external_link_extraction": "external_link_extractions",
}
_database = _client[MONGODB_DATABASE]
_collections = {
    operation: _database[collection_name]
    for operation, collection_name in COLLECTION_NAMES.items()
}


class DatabasePersistenceError(RuntimeError):
    """Raised when an API result cannot be persisted to MongoDB."""


def save_api_record(
    operation,
    request_data,
    response_data,
    diagnostics=None,
):
    if operation not in _collections:
        raise ValueError(f"Unsupported API operation: {operation}")

    document = {
        "operation": operation,
        "request": request_data,
        "response": response_data,
        "created_at": datetime.now(timezone.utc),
    }
    if diagnostics is not None:
        document["diagnostics"] = diagnostics

    try:
        result = _collections[operation].insert_one(document)
    except PyMongoError as error:
        logger.exception(
            "MongoDB write failed for API operation %s",
            operation,
        )
        raise DatabasePersistenceError(
            "MongoDB could not confirm saving this API result"
        ) from error

    return str(result.inserted_id)
