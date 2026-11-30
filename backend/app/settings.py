# Settings anyone can change without touching the code: backend/settings.json

import json
from pathlib import Path

SETTINGS_FILE = Path(__file__).resolve().parents[1] / "settings.json"
SETTINGS = json.loads(SETTINGS_FILE.read_text())
