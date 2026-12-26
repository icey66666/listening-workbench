"""Minimal capability bridge for custom answers. No direct project file serving."""

from pathlib import Path
import secrets

from flask import Response


def read_components(directory: Path):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Invalid project directory")
    result = []
    for filename, closing in (("page.html", None), ("style.css", "</style"), ("page.js", "</script")):
        path = directory / filename
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 256 * 1024:
            raise ValueError("Missing or oversized component")
        data = path.read_text(encoding="utf-8")
        if closing and closing in data.lower():
            raise ValueError("Unexpected closing element")
        result.append(data)
    return result


def install(app, code, require):
    @app.get("/api/projects/<slug>/frame")
    def custom_frame(slug):
        task = app.extensions["project_access"](slug)
        require(task.get("renderer") == "custom", "not_found", "当前任务没有自定义页面", 404)
        html, css, js = task["components"]
        nonce = secrets.token_urlsafe(24)
        bridge = (code / "static" / "frame-bridge.js").read_text(encoding="utf-8")
        content = (
            f'<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<style>{css}</style><body>{html}<script nonce="{nonce}">{bridge}</script>'
            f'<script nonce="{nonce}">{js}</script></body></html>'
        )
        response = Response(content, mimetype="text/html")
        response.headers["Content-Security-Policy"] = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
            "sandbox allow-scripts; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
        )
        response.headers["Permissions-Policy"] = "microphone=(), camera=(), geolocation=()"
        return response
