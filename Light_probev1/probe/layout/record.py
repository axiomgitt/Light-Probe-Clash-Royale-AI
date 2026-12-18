"""Wait for a Clash Royale battle and record the raw memory of its units (read-only). Stops after one battle."""
import gzip, json, socket, subprocess, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
ADB = str(HERE.parents[1] / "outils" / "adb" / "adb.exe"); PORT = 26795; SERIAL = "127.0.0.1:16384"
def adb(*a, t=20):
    r = subprocess.run([ADB, "-s", SERIAL, *a], capture_output=True, text=True, timeout=t); return (r.stdout + r.stderr).strip()
def ask(c):
    with socket.create_connection(("127.0.0.1", PORT), 4) as s:
        s.sendall(c.encode() + b"\n"); b = b""
        while not b.endswith(b"\n"):
            x = s.recv(1 << 20)
            if not x: break
            b += x
    return json.loads(b)
def start():
    adb("shell", "su 0 sh -c 'killall -9 cr_layout' 2>/dev/null")
    print("push", adb("push", str(HERE / "cr_layout"), "/data/local/tmp/cr_layout", t=60)[-80:], flush=True)
    adb("shell", "chmod 755 /data/local/tmp/cr_layout")
    subprocess.Popen([ADB, "-s", SERIAL, "shell", f"su 0 sh -c 'nohup /data/local/tmp/cr_layout --port {PORT} --probe /data/local/tmp/cr_layout >/data/local/tmp/cr_layout.log 2>&1 </dev/null &'"])
    adb("forward", f"tcp:{PORT}", f"tcp:{PORT}"); time.sleep(3)
end = time.time() + float(sys.argv[1]) * 60; pid = None; n = 0; last = -1; quiet = None; out = None
while time.time() < end:
    now = adb("shell", "pidof com.supercell.clashroyale").split()
    if not now: time.sleep(4); continue
    if now[0] != pid: pid = now[0]; print("game pid", pid, flush=True); time.sleep(5); start()
    try:
        t = time.time()
        while time.time() - t < 10:
            f = ask("layout")
            if f.get("ok") and f["tick"] != last:
                if out is None: out = gzip.open(HERE / f"battle_{int(time.time())}.jsonl.gz", "wt"); print("battle, tick", f["tick"], flush=True)
                last = f["tick"]; f["queue"] = ask("queue") if n % 3 == 0 else None; out.write(json.dumps(f) + "\n"); n += 1; quiet = time.time()
            elif out is None: time.sleep(1.5)
            elif quiet and time.time() - quiet > 15 and n > 300: print("done", n, "frames, last tick", last, flush=True); out.close(); adb("shell", "su 0 killall -9 cr_layout"); sys.exit(0)
            time.sleep(0.06)
    except (OSError, ValueError) as e:
        print("retry", type(e).__name__, e, flush=True); pid = None; time.sleep(3)
print("time over", n)
if out: out.close()
adb("shell", "su 0 killall -9 cr_layout")
