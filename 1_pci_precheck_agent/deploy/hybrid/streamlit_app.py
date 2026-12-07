"""Entry point for Streamlit Community Cloud: the review UI, talking to the API through a Cloudflare tunnel.

Streamlit Cloud runs this file and installs deploy/hybrid/requirements.txt (UI packages only). It runs the
project's app.py with the project folder on the import path. API_URL (the tunnel's https address) comes from
the app's secrets (Settings -> Secrets), so the UI never touches a database: see deploy/hybrid/README.md.
"""

import runpy
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
runpy.run_path(str(PROJECT / "app.py"), run_name="__main__")
