"""Ejecución en segundo plano del enriquecimiento de TMDB, con estado consultable y parada limpia.

No depende de SQLAlchemy: recibe la función de trabajo ``run(progress, should_stop) -> resumen`` y la
ejecuta en un hilo. Así el control de estado se prueba sin base de datos.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

LOG_LINES = 30
STATUSES = ("idle", "running", "completed", "stopped", "failed")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class EnrichRunner:
    def __init__(self, run: Callable[[Callable[[Any], None], Callable[[], bool]], Any]) -> None:
        self._run = run
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._reset(status="idle", total=0)

    def _reset(self, *, status: str, total: int) -> None:
        self._state: dict[str, Any] = {
            "status": status, "total": total, "processed": 0, "updated": 0, "skipped": 0, "errors": 0,
            "started_at": None, "finished_at": None,
        }
        self._log: deque[str] = deque(maxlen=LOG_LINES)

    def start(self, *, total: int) -> bool:
        """Lanza el trabajo. Devuelve False si ya hay uno en marcha (evita ejecuciones duplicadas)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._reset(status="running", total=max(0, int(total)))
            self._state["started_at"] = _now()
            self._log.append(f"[{_now()}] Inicio: {total} fichas objetivo (pausa 1,5–2,5 s por título)")
            self._thread = threading.Thread(target=self._worker, name="enrich-runner", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> bool:
        """Pide parada limpia: se completa el título en curso y no se empieza otro."""
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                return False
            self._stop_event.set()
            self._log.append(f"[{_now()}] Parada solicitada: se termina el título en curso")
            return True

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {**self._state, "log": list(self._log)}

    def _on_progress(self, outcome: Any) -> None:
        with self._lock:
            self._state["processed"] += 1
            if getattr(outcome, "error", None):
                self._state["errors"] += 1
                line = f"✗ {outcome.movie_id}: {outcome.error}"
            elif getattr(outcome, "skipped", None):
                self._state["skipped"] += 1
                line = f"· {outcome.movie_id}: {outcome.skipped}"
            else:
                self._state["updated"] += 1
                line = f"✓ {outcome.movie_id}: campos {', '.join(outcome.filled) or '—'}"
            self._log.append(f"[{_now()}] {line}")

    def _worker(self) -> None:
        try:
            self._run(self._on_progress, self._stop_event.is_set)
            final = "stopped" if self._stop_event.is_set() else "completed"
            message = "Parada limpia" if final == "stopped" else "Proceso terminado"
        except Exception as exc:  # noqa: BLE001 - el hilo no debe morir en silencio
            final, message = "failed", f"Error: {exc}"
        with self._lock:
            self._state["status"] = final
            self._state["finished_at"] = _now()
            self._log.append(f"[{_now()}] {message}")
