"""Make the Python that LightAI-Setup.exe installs: Python 3.12 with every package of requirements.txt, ready to run.

    python outils/setup/build_runtime.py --python-home <Python 3.12 folder> --site-packages <.venv/Lib/site-packages> --out runtime

Players then need no Python, no pip and no Internet to install Light AI. Only files needed to run are kept: headers,
link libraries, tests and pip stay out. No path of this PC may be left in the result (checked at the end).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SYSTEM_DLLS = ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll", "concrt140.dll", "vcomp140.dll")
PY_SKIP = {"site-packages", "test", "tests", "idlelib", "turtledemo", "ensurepip", "lib2to3", "__pycache__", "pydoc_data"}
SITE_SKIP = {"pip", "setuptools", "_distutils_hack", "__pycache__", "distutils-precedence.pth"}


def runtime_id(requirements: Path) -> str:
    """Changes only when the packages change: a small update is enough for the PCs that have the same one."""
    lines = sorted(x.strip().lower() for x in requirements.read_text("utf-8").splitlines() if x.strip() and not x.startswith("#"))
    return hashlib.sha256(("py3.12\n" + "\n".join(lines)).encode()).hexdigest()[:8]


def file_list(runtime: Path) -> dict[str, int]:
    return {p.relative_to(runtime).as_posix(): p.stat().st_size for p in runtime.rglob("*") if p.is_file()}


def list_path(runtime: Path) -> Path:
    """The list of files made next to the folder. Windows' clean-up of Temp once emptied half of a runtime before the
    Setup was built: build_setup.py compares both and stops."""
    return runtime.with_name(runtime.name + ".files.json")


def site_ignore(folder: str, names: list[str]) -> set[str]:
    f = Path(folder)
    out = {n for n in names if n == "__pycache__" or n.lower().endswith((".lib", ".pdb", ".whl", ".h", ".hpp", ".pyx", ".pxd"))}
    if f.name == "site-packages":
        out |= {n for n in names if n in SITE_SKIP or re.match(r"(pip|setuptools)-.*\.dist-info$", n)}
    if f.name == "torch":
        out |= {"include", "share", "test"} & set(names)
    if f.name in ("pyarrow", "numpy", "networkx", "sympy", "mpmath"):
        out |= {"tests", "include", "src"} & set(names)
    if f.name.endswith(".dist-info"):
        out |= {"direct_url.json", "RECORD", "INSTALLER", "REQUESTED"} & set(names)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--python-home", type=Path, required=True)
    ap.add_argument("--site-packages", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    out = a.out.resolve()
    if out.exists():
        sys.exit(f"{out} already exists: remove it first")
    out.mkdir(parents=True)
    for n in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll", "LICENSE.txt"):
        shutil.copy2(a.python_home / n, out / n)
    shutil.copytree(a.python_home / "DLLs", out / "DLLs", ignore=shutil.ignore_patterns("*test*", "*.pdb"))
    shutil.copytree(a.python_home / "tcl", out / "tcl", ignore=shutil.ignore_patterns("*.lib", "demos", "*.sh"))
    shutil.copytree(a.python_home / "Lib", out / "Lib", ignore=lambda d, names: {n for n in names if n in PY_SKIP})
    site = out / "Lib" / "site-packages"
    shutil.copytree(a.site_packages, site, ignore=site_ignore)
    # Microsoft's C++ libraries next to python.exe: on a PC without them PyTorch does not load ("c10.dll not found").
    system = Path(os.environ["SystemRoot"]) / "System32"
    for n in SYSTEM_DLLS:
        if (system / n).is_file():
            shutil.copy2(system / n, out / n)
    (out / "RUNTIME_ID").write_text(runtime_id(ROOT / "requirements.txt"), "utf-8")
    # Ready-made bytecode, without the folder of this PC in it.
    subprocess.run([str(out / "python.exe"), "-I", "-B", "-m", "compileall", "-q", "-f", "-j", "4", "-s", str(out), "-p", "runtime",
                    "--invalidation-mode", "unchecked-hash", str(out / "Lib")], check=False, stdout=subprocess.DEVNULL)
    user = Path.home().name.encode()
    bad = [p for p in out.rglob("*") if p.is_file() and p.suffix not in (".dll", ".pyd", ".exe") and user in p.read_bytes()]
    for p in bad:
        print("PERSONAL PATH IN", p.relative_to(out), file=sys.stderr)
    files = file_list(out)
    list_path(out).write_text(json.dumps(files), "utf-8")
    size = sum(files.values())
    print(f"runtime {(out / 'RUNTIME_ID').read_text()}: {size / 1e6:.0f} MB, {len(files)} files")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
