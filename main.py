"""Startskript für `uv run main.py`: startet die Web-Oberfläche.

Die Kommandozeile ohne Webserver bleibt über `ansible-uml` bzw. `python -m ansible_uml` erreichbar.
"""

import uvicorn

from ansible_uml.web import app

__all__ = ["app"]

if __name__ == "__main__":
    uvicorn.run("ansible_uml.web:app", host="127.0.0.1", port=8200, reload=True)
