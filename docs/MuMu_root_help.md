# MuMu root problem: help request

Paste this whole file to an AI assistant (ChatGPT, Claude, etc.) and ask it to help you fix it step by step.

## What I'm trying to do

I use **Light AI**, a Clash Royale AI that runs on the **MuMu Player** Android emulator on Windows.
Light starts a small read-only program (`cr_reader`) inside MuMu. That program needs **root** (`su`) to start.
Without root, Light shows:

```
Launching cr_reader (attempt 1/3)...
Attempt 1/3 not ready, retrying...
...
Failed to attest cr_reader after 3 attempts.
```

## The problem

In MuMu: **Device Settings → Developer options → Enable root = ON**.
But root does not actually work. From a Windows command prompt, in the Light folder:

```
.\outils\adb\adb.exe -s 127.0.0.1:16384 shell "su -c id"
```

prints:

```
/system/bin/sh: su: inaccessible or not found
```

It should print `uid=0(root) ...`.

## What I already checked

- adb works: `adb devices` shows `127.0.0.1:16384`, `127.0.0.1:5555` and `127.0.0.1:7555`. All three are the **same** MuMu instance (same Clash Royale process id).
- Clash Royale is running in that instance.
- I had 3 MuMu instances, I deleted 2. Only one is left.
- Root toggle is ON. I restarted MuMu. I also reinstalled MuMu. Still `su: not found`.
- ADB debug: "Enable local connection". Disk sharing: "Read-only system disk (recommended)".
- `cr_reader` is copied correctly to `/data/local/tmp/cr_reader`. It just can't start without root.
- Other Clash Royale AIs work for me, but they probably don't need root (they use screenshots + adb taps).

## For reference: a MuMu where it works

- MuMuPlayer **6.8.16.0**, Android 12 instance
- Root ON, Read-only system disk
- `su` exists at `/system/xbin/su` (`-rwsr-x--- root shell`) and `/system/bin/su`
- `su -c id` prints `uid=0(root) gid=0(root) groups=0(root) context=u:r:su:s0`

## Useful commands (run in the Light folder)

```
.\outils\adb\adb.exe kill-server
.\outils\adb\adb.exe connect 127.0.0.1:16384
.\outils\adb\adb.exe -s 127.0.0.1:16384 shell "ls -l /system/xbin/su /system/bin/su; getprop ro.build.version.release; su -c id"
```

## What I need

Help me get **working root in MuMu Player** so that `su -c id` prints `uid=0(root)`.
Things to look at: my MuMu version (☰ → About), the Android version of the instance (Android 9 or 12),
whether root needs a full MuMu restart or a new instance, and the official MuMu way to enable root.

Please only use MuMu's own settings and official MuMu downloads.
