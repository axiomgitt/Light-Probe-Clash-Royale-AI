"""Build the two files of a release: LightAI-Setup-<version>.exe and LightAI-Update-<version>-<runtime>.exe

    python outils/build_lightai.py --name LightAI                        first: the window, with this version's code
    python outils/setup/build_runtime.py ... --out runtime               once, again only when requirements.txt changes
    python outils/setup/build_setup.py --iscc ISCC.exe --runtime runtime --out dist

Only files known to git (or new and not ignored) are taken, so models, battles, settings and logs can never get in.
Attach BOTH files to the GitHub release named v<version>: Light AI looks for exactly these names.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from build_runtime import file_list, list_path, runtime_id

ROOT = Path(__file__).resolve().parents[2]
# From the start of the path: third_party/sfnet/tools is needed by SF-Net. outils/light_tools holds old test programs.
SKIP = re.compile(r"^(docs|reports|telemetry_server|outils/setup|outils/light_tools|tools|native_runner/tools)/|agent/test_|CHANGELOG_|install\.bat$|requirements-train|\.gitignore$"
                  r"|outils/(build_lightai|ui_dev_server)\.py$")
# runtime-gpu: the graphics card pack (agent/gpu_pack.py), several GB that each player downloads for their own card
NEVER = re.compile(r"\.(pt|onnx|db|sqlite|log|keystore|tmp|zip)$|launcher_prefs|local_account|(^|/)(recordings|runs|\.venv|runtime-gpu[^/]*)/", re.I)
MUST = ("LightAI.exe", "agent/light_bridge.py", "agent/gpu_pack.py", "agent/dml_pack.py", "agent/onnx_card.py", "agent/ui/index.html", "probe/out/cr_reader", "outils/adb/adb.exe",
        "agent/phone_server.py", "agent/phone_screen.py", "agent/ui/phone.js", "agent/ui/i18n.js", "agent/ui/lang/es.js", "agent/ui/lang/zh.js",
        "third_party/sfnet/tools/env_adapter.py")
PERSONAL = re.compile(rb"[A-Z]:[\\/]+Users[\\/]+(?!Public|<|%|\w*\.\.\.)[\w.-]+", re.I)


def stage(out: Path) -> list[str]:
    names = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT, capture_output=True,
                           check=True).stdout.decode("utf-8").split("\0")
    names = sorted({n for n in [*names, "LightAI.exe"] if n and not SKIP.search(n) and (ROOT / n).is_file()})
    lost = [n for n in MUST if n not in names]           # LightAI.exe is built here, git does not know it
    if lost:
        sys.exit(f"these files are missing from the Setup: {lost}")
    bad = [n for n in names if NEVER.search(n)]
    if bad:
        sys.exit(f"these files must not be in the Setup: {bad}")
    for n in names:
        (out / n).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / n, out / n)
    user = Path.home().name.lower().encode()
    for n in names:
        data = (out / n).read_bytes()
        if user in data.lower() or (not n.endswith((".exe", ".dll")) and PERSONAL.search(data)):
            sys.exit(f"a personal path is in {n}")
    return names


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iscc", type=Path, required=True, help="ISCC.exe of Inno Setup")
    ap.add_argument("--runtime", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--stage-only", action="store_true")
    a = ap.parse_args()
    out, runtime = a.out.resolve(), a.runtime.resolve()
    version = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"', (ROOT / "agent" / "light_app.py").read_text("utf-8"), re.M)[1]
    rid = runtime_id(ROOT / "requirements.txt")
    if (runtime / "RUNTIME_ID").read_text("utf-8").strip() != rid:
        sys.exit("requirements.txt changed since this runtime was made: run build_runtime.py again")
    listed = list_path(runtime)
    want = json.loads(listed.read_text("utf-8")) if listed.is_file() else None
    if want is None or file_list(runtime) != want:
        sys.exit("files of the runtime are missing or changed since it was made: run build_runtime.py again")
    exe = ROOT / "LightAI.exe"
    newest = max(p.stat().st_mtime for p in [*(ROOT / "agent").glob("*.py"), *(ROOT / "agent" / "ui").rglob("*")]
                 if not p.name.startswith("test_"))
    if exe.stat().st_mtime < newest:
        sys.exit("LightAI.exe is older than its code: run outils/build_lightai.py --name LightAI first")
    st = out / "stage"
    shutil.rmtree(st, ignore_errors=True)
    print(f"Light AI {version}, runtime {rid}: {len(stage(st))} files", flush=True)
    if a.stage_only:
        return 0
    base = [str(a.iscc), "/Qp", f"/DAppVersion={version}", f"/DStageDir={st}", f"/DRuntimeId={rid}", f"/DOutDir={out}"]
    iss = str(Path(__file__).with_name("lightai.iss"))
    jobs = [subprocess.Popen([*base, iss]), subprocess.Popen([*base, f"/DRuntimeDir={runtime}", iss])]
    if any([j.wait() for j in jobs]):                    # wait for both
        sys.exit("Inno Setup failed")
    for f in sorted(out.glob(f"LightAI-*-{version}*.exe")):
        print(f"{f.name}  {f.stat().st_size / 1e6:.0f} MB  sha256 {hashlib.sha256(f.read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
