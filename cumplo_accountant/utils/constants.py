"""Environment-backed constants for cumplo-accountant."""

import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

# Basics
PROJECT_ID = os.getenv("PROJECT_ID", "")
LOG_FORMAT = "\n%(levelname)s: %(message)s"
IS_TESTING = bool(os.getenv("IS_TESTING"))
TIMEZONE = ZoneInfo("America/Santiago")

# Firestore
ACCOUNTS_DATABASE = os.getenv("ACCOUNTS_DATABASE", "accounts")

# Cumplo
CUMPLO_API_HOST = os.getenv("CUMPLO_API_HOST", "https://bff-global-app-prd-env.cumplo.cl")

# How the service identifies itself to Cumplo. The key is only known by them and by us
CUMPLO_CLIENT_NAME = "cumplo-alerts"
CUMPLO_CLIENT_KEY = os.getenv("CUMPLO_CLIENT_KEY", "")

# Encryption
PASSWORDS_ENCRYPTION_KEY = os.getenv("PASSWORDS_ENCRYPTION_KEY", "")

# Pub/Sub
SYNC_TOPIC = os.getenv("SYNC_TOPIC", "account.sync")

# Investing. Nothing is ever sent without it, whatever each person allows
INVESTING_ENABLED = os.getenv("INVESTING_ENABLED", "") == "true"
