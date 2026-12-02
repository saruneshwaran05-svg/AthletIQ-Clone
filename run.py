import os
import sys
import uvicorn

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ATHLETIQ_DIR = os.path.join(CURRENT_DIR, "SportSphere") if os.path.basename(CURRENT_DIR) != "SportSphere" else CURRENT_DIR

if ATHLETIQ_DIR not in sys.path:
    sys.path.insert(0, ATHLETIQ_DIR)

curr_python_path = os.environ.get("PYTHONPATH", "")
if ATHLETIQ_DIR not in curr_python_path:
    os.environ["PYTHONPATH"] = f"{ATHLETIQ_DIR}{os.pathsep}{curr_python_path}" if curr_python_path else ATHLETIQ_DIR

os.chdir(ATHLETIQ_DIR)

if __name__ == "__main__":
    host = os.getenv("HOST", "0.0.0.0" if os.getenv("PORT") else "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    reload_enabled = os.getenv("RELOAD", "false" if os.getenv("PORT") else "true").lower() == "true"

    print(f"Starting AthletIQ AI-Powered Sports Performance Tracking Platform on http://{host}:{port} ...")
    uvicorn_kwargs = {
        "host": host,
        "port": port,
        "reload": reload_enabled,
    }
    if reload_enabled:
        uvicorn_kwargs["reload_dirs"] = [ATHLETIQ_DIR]
        uvicorn_kwargs["reload_excludes"] = ["*.db", "*.db-wal", "*.db-shm", "*.pyc", "__pycache__", ".git"]

    uvicorn.run("app.main:app", **uvicorn_kwargs)

