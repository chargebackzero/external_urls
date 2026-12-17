import os
from dotenv import load_dotenv

load_dotenv()

APP_NAME = os.getenv("APP_NAME", "External Link Detection System")

APP_ENV = os.getenv("APP_ENV", "development")

APP_HOST = os.getenv("APP_HOST", "127.0.0.1")

APP_PORT = int(os.getenv("APP_PORT", 8000))

MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://localhost:27017")

MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "external_link_detection")
