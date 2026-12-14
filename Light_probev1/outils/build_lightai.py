"""Build the Light AI window app (agent/light_app.py) into one .exe with PyInstaller.

    python outils/build_lightai.py            -> Light_probev1/LightAI-dev.exe (the shipped LightAI.exe is untouched)
    python outils/build_lightai.py --name LightAI   -> replaces Light_probev1/LightAI.exe

The .exe must sit in Light_probev1/ (or a folder above agent/): at start it looks for
agent/light_bridge.py next to itself and runs everything from there. Only the window code
and agent/ui/ are inside the .exe; models, the bridge and the probe stay as files.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # Light_probev1
AGENT = ROOT / "agent"
# heavy packages the window never imports; keep them out even if installed
EXCLUDE = ["torch", "torchvision", "onnxruntime", "scipy", "pandas", "matplotlib", "sympy", "pyarrow", "wandb",
           "fitz", "pymupdf", "reportlab", "pptx", "IPython", "jupyter", "notebook", "pytest"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="LightAI-dev", help="exe name without .exe (default LightAI-dev)")
    a = ap.parse_args()
    out = ROOT / f"{a.name}.exe"
    work = Path(tempfile.gettempdir()) / "lightai-build"
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
           "--name", a.name, "--distpath", str(work / "dist"), "--workpath", str(work / "build"),
           "--specpath", str(work), "--paths", str(AGENT),
           "--add-data", f"{AGENT / 'ui'};ui", "--collect-data", "webview",
           "--icon", str(AGENT / "assets" / "light_logo.ico")]
    for m in EXCLUDE:
        cmd += ["--exclude-module", m]
    cmd.append(str(AGENT / "light_app.py"))
    print("Building", out.name, "...", flush=True)
    r = subprocess.run(cmd, cwd=str(work.parent))
    if r.returncode != 0:
        print("Build failed (see the PyInstaller output above).", file=sys.stderr)
        return r.returncode
    built = work / "dist" / f"{a.name}.exe"
    try:
        shutil.copy2(built, out)
    except PermissionError:
        print(f"Could not replace {out}: close Light AI first, then run the build again.", file=sys.stderr)
        return 1
    print(f"Built {out} ({out.stat().st_size / 1048576:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
