"""Engine events arrive on worker threads; Qt widgets may only be touched on
the GUI thread.  EngineBridge re-emits every engine event as a Qt signal,
which Qt delivers to the GUI thread (queued connection) automatically."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class EngineBridge(QObject):
    event = Signal(str, dict)

    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        engine.subscribe(self._on_event)

    def _on_event(self, name, data):
        self.event.emit(name, dict(data))
