"""Config (site values) from YAML and secrets from one-file-per-secret. Nothing here is ever printed."""
import os
from pathlib import Path

import yaml


class Config:
    def __init__(self, path=None, secrets_dir=None):
        self.path = Path(path or os.environ.get("COLLECTOR_CONFIG", "/config/config.yaml"))
        self.secrets_dir = Path(secrets_dir or os.environ.get("COLLECTOR_SECRETS", "/secrets"))
        self.data = yaml.safe_load(self.path.read_text()) or {}

    def get(self, dotted, default=None):
        cur = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def secret(self, name):
        """Secret value or None. Never log the return value."""
        f = self.secrets_dir / name
        return f.read_text().strip() if f.is_file() else None

    def has_secret(self, name):
        return (self.secrets_dir / name).is_file()
