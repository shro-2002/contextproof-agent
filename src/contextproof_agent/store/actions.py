"""Action rows. WP-01 stub; owner WP-02."""

from contextproof_agent.store.db import Database


class ActionStore:
    def __init__(self, db: Database) -> None:
        self.db = db
