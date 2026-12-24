"""Observed MCP sessions, with explicitly declared (never inferred) model names."""

import os
import sys
import threading
import time
import uuid

from .bridge import timestamp, utc_now, write_json


def label(value, fallback=""):
    if not isinstance(value, str):
        return fallback
    return " ".join("".join(character if character.isprintable() else " " for character in value).split())[:160]


def prune_sessions(directory, max_age=86400):
    """Remove session files nobody rewrote for a day; a live session rewrites its own every five seconds."""
    cutoff = time.time() - max_age
    for path in directory.glob("*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


class SessionPresence:
    def __init__(self, home, client_info, configured_model=None):
        self.directory = home / "sessions"
        self.directory.mkdir(parents=True, exist_ok=True)
        prune_sessions(self.directory)
        self.id = uuid.uuid4().hex
        self.path = self.directory / (self.id + ".json")
        self._lock = threading.RLock()
        self._stop = threading.Event()
        configured_model = label(configured_model)
        now = timestamp(utc_now())
        self.data = {"id": self.id, "client_name": label(client_info.get("name"), "Unknown MCP client"),
                     "client_title": label(client_info.get("title")),
                     "client_version": label(client_info.get("version")),
                     "client_label": "", "transport": "stdio", "process_id": os.getpid(),
                     "state": "initializing", "started_utc": now, "updated_utc": now,
                     "last_activity_utc": now, "last_tool": "", "model": label(configured_model),
                     "model_source": "configured" if configured_model else "not_reported",
                     "model_reported_utc": now if configured_model else None}
        self.publish()
        self._thread = threading.Thread(target=self._heartbeat, name="cutbridge-presence", daemon=True)
        self._thread.start()

    def publish(self):
        with self._lock:
            self.data["updated_utc"] = timestamp(utc_now())
            try:
                write_json(self.path, self.data)
            except OSError:
                # Presence is advisory. A short Windows file-sharing conflict
                # must not fail a valid editing call; the next heartbeat retries.
                return False
            return True

    def _heartbeat(self):
        while not self._stop.wait(5):
            try:
                self.publish()
                panel = sys.modules.get("cutbridge.panel")      # loaded by the first editorial call: without one there is nothing to keep fresh
                if panel:
                    panel.refresh_due()
            except OSError:
                # A stale presence record is safer than advertising a live session.
                pass

    def touch(self, tool=None, ready=False):
        with self._lock:
            if ready:
                self.data["state"] = "connected"
            self.data["last_activity_utc"] = timestamp(utc_now())
            if tool:
                self.data["last_tool"] = label(tool)
            self.publish()

    def report(self, arguments):
        with self._lock:
            if "model" in arguments:
                self.data["model"] = label(arguments["model"])
                self.data["model_source"] = "agent_reported" if self.data["model"] else "not_reported"
                self.data["model_reported_utc"] = timestamp(utc_now()) if self.data["model"] else None
            if "client_label" in arguments:
                self.data["client_label"] = label(arguments["client_label"])
            self.touch("cutbridge_report_session", ready=True)
            return {"session_id": self.id, "model": self.data["model"],
                    "model_source": self.data["model_source"],
                    "detail": "Labels are declarations, not independently verified model identity. Update after switching models."}

    def close(self):
        self._stop.set()
        self._thread.join(timeout=1)
        with self._lock:
            self.data["state"] = "disconnected"
            try:
                self.publish()
            except OSError:
                pass
