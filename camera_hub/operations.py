"""Host-side presets and recent power diagnostics, isolated by operating mode."""
import json
import sqlite3

from fastapi import HTTPException
from pydantic import Field, model_validator

from .settings import VideoOptions


class Preset(VideoOptions):
    name: str = Field(min_length=1, max_length=64, pattern=r'^\S(?:.*\S)?$')

    @model_validator(mode='after')
    def video_only(self):
        if 'mode' in self.values:
            raise ValueError('Change controls separately')
        if self.values.get('shutter') and 'ev' in self.values:
            raise ValueError('EV requires Auto shutter')
        return self


class Operations:
    def __init__(self, manager):
        name = 'operations.sqlite3' if manager.mode == 'cohn' else 'demo-operations.sqlite3'
        self.path = manager.state_dir / name

    def open(self):
        self.db = sqlite3.connect(self.path)
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS presets (
                name TEXT PRIMARY KEY COLLATE NOCASE, options TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS power_events (
                id INTEGER PRIMARY KEY, event TEXT NOT NULL
            );
        ''')

    def close(self):
        self.db.close()

    def presets(self):
        return [dict(name=name, values=json.loads(options))
                for name, options in self.db.execute('SELECT name, options FROM presets ORDER BY name')]

    def save(self, preset: Preset):
        try:
            with self.db:
                self.db.execute('INSERT INTO presets VALUES (?, ?)', (preset.name, json.dumps(preset.values)))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, 'Choose a different preset name') from exc
        return self.presets()

    def remove(self, name):
        with self.db:
            self.db.execute('DELETE FROM presets WHERE name = ?', (name,))
        return self.presets()

    def record(self, event):
        with self.db:
            self.db.execute('INSERT INTO power_events(event) VALUES (?)', (json.dumps(event),))
            self.db.execute('DELETE FROM power_events WHERE id <= (SELECT MAX(id) - 500 FROM power_events)')

    def history(self):
        return [json.loads(row[0]) for row in self.db.execute(
            'SELECT event FROM power_events ORDER BY id DESC LIMIT 50')]
