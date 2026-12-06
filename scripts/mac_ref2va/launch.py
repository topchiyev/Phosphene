"""Unpack the bundled Studio revision beside the managed installation."""
import json
import os
from pathlib import Path
import signal
import socket
import sys
import tarfile
import tempfile

home = Path.home() / "Library/Application Support/Phosphene"
resources = Path(__file__).resolve().parent
sha = (resources / "revision").read_text().strip()
port = int(sys.argv[1])
managed = home / "app/current"
root = home / "ref2va" / sha
runtime = managed / "ltx-2-mlx"
h3 = managed / "minimax-h3-mlx"

# Never run boot recovery on the state of a second, live Studio.
for f in (Path.home() / ".phosphene/servers").glob("*.json"):
    try:
        other = json.loads(f.read_text())
        if not other.get("root") or not Path(other["root"]).resolve().is_relative_to(home.resolve()):
            continue
        os.kill(int(other["pid"]), 0)
    except (FileNotFoundError, ProcessLookupError, ValueError, KeyError):
        continue
    sys.exit("Another Studio is using Phosphene's data. Quit it before starting Ref2VA.")
with socket.socket() as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))

queue = home / "state/panel_queue.json"
if queue.exists() and "--resume" not in sys.argv:
    data = json.loads(queue.read_text())
    if data.get("current") or data.get("queue"):
        sys.exit("Jobs appeared in the shared queue. Reopen the app to confirm resuming them.")

if not root.exists():
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp) / "studio"
        stage.mkdir()
        with tarfile.open(resources / "studio.tar.gz") as archive:
            archive.extractall(stage, filter="data")
        links = {k: home / k for k in ("audio_inputs", "cache", "datasets", "examples",
                                        "presets", "projects", "state", "training", "voices")}
        links.update(mlx_models=home / "models", mlx_outputs=home / "outputs",
                     panel_uploads=home / "uploads")
        links.update({"ltx-2-mlx": runtime, "minimax-h3-mlx": h3})
        for name, dest in links.items():
            (stage / name).symlink_to(dest)
        stage.rename(root)

env = dict(os.environ, PHOSPHENE_HOME=str(home), PHOSPHENE_DISTRIBUTION="mac-app",
           PHOSPHENE_EDITION="free", PHOSPHENE_PANEL_COMMIT=sha, PHOSPHENE_H3_APP_RUNNER="0",
           PHOSPHENE_BUNDLED_MCP=str(resources / "agents/phosphene_mcp.py"),
           LTX_PORT=str(port), LTX_MLX_PATH=str(runtime), LTX_H3_ROOT=str(h3),
           LTX_MODELS_DIR=str(home / "models"), LTX_H3_MODELS=str(home / "models/hailuo-h3"),
           LTX_OUTPUT_DIR=str(home / "outputs"), LTX_STATE_DIR=str(home / "state"),
           LTX_UPLOADS_DIR=str(home / "uploads"), PHOSPHENE_ANALYTICS_DISABLED="1",
           PATH=f"{home}/runtime/bin:/opt/homebrew/bin:/usr/local/bin:/usr/sbin:/sbin:" + os.defpath)
os.chdir(root)
signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})
signal.signal(signal.SIGINT, signal.SIG_DFL)
os.execve(sys.executable, [sys.executable, "-Bu", "mlx_ltx_panel.py"], env)
