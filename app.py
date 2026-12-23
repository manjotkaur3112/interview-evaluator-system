"""Compatibility entry point for running the application from the project root."""
import os

from backend.app import app, create_app


if __name__ == "__main__":
    if not os.getenv("PROCTOR_CODE"):
        print("[auth] Proctor sign-up code is the default 'proctor123'. Set PROCTOR_CODE before sharing this app.")
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")),
            debug=os.getenv("FLASK_DEBUG", "0") == "1")
