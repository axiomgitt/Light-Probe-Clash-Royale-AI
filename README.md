# Light AI

An AI that plays Clash Royale and Null's Royale on the MuMu Player emulator (Windows).

**Discord:** https://discord.gg/cQN77Ngv7 · **Free weights:** https://huggingface.co/axiomgitt/clash-royale-graveyard-ai

<p align="center">
  <img width="80%" alt="Light AI and MuMu with unit names overlay" src="https://github.com/user-attachments/assets/c3cb1e16-4fce-4937-8ddb-50f92beb4f44" />
</p>

> **Educational and research use only.** Do not use it on Ladder or in online matchmaking. Use it in Training Camp,
> in Friendly Battles with people who agreed, or on a private test server. Light AI does not check the kind of battle
> for you. Bots are against the game's rules and can get an account banned.

## Install

1. Install **Python 3.12 (64-bit)** and tick *Add python.exe to PATH*. Newer versions do not work with torch 2.5.1.
2. Download this repository and put the `Light_probev1` folder somewhere **outside OneDrive** (it needs about 2 GB), then run `install.bat` once.
   It must end with *Installation complete*.
3. Install **MuMu Player 12** and open Clash Royale in it. Set the screen to **900x2000**, **1080x2400** or **720x1600**.
4. Get a model: open **Models & Bridges** and click **Install** (see below).
5. Start `LightAI.exe`, click **Check MuMu**, then **PLAY**.

## Models

Models are not included. **Models & Bridges** downloads them in one click, from the authors' own pages below, and checks
each file before installing it. **Uninstall** moves a model to the Recycle Bin. If `modele/` is empty, Light AI downloads
Light Probe v7 (65 MB) by itself when it starts.

For any other model, use **+ Import model** or put the file in `modele/`. Light AI finds the right bridge by itself.

| Model | Where | Deck |
| --- | --- | --- |
| Light (Graveyard) | huggingface.co/axiomgitt/clash-royale-graveyard-ai | Graveyard |
| GolemSmash v1 / v2 / v3 | huggingface.co/willyy5/GolemSmash, install it from *Models & Bridges* | Golem, Hero Mini P.E.K.K.A, Phoenix, Bomber, Fireball, Evo Zap, Evo Elite Barbarians, Night Witch. Made for this deck only |
| Plan C (Entity V2) | by Superbaaaaber, install it from *Models & Bridges* | Graveyard Poison |
| Kylmaro Plan C | Plan C trained further, install it from *Models & Bridges* | Evo Furnace / Hero E-Wiz |
| Buttercup by B) | huggingface.co/beeahk/buttercup-clash-royale-ai-model | Elite Barbarians / Battle Ram |
| Mastermind v1 | github.com/Mr-Badass2/mastermind-v1, install it from *Models & Bridges* | Any deck |
| cr-rl / PPO | github.com/Superbaaaaber/cr-rl-public (releases) | General |

**GolemSmash** follows the rules of its author: always plain taps, and from v3 on ADB + root only (Rootless is switched off
while it is selected, so there is nothing to change in Light AI: just turn root on in the MuMu settings). Your settings
for the other models do not change.

A model marked *old format* was made for another version of the network and cannot be loaded.

## The two worlds

| | Clash Royale | Null's Royale |
| --- | --- | --- |
| Reader | **Rootless** (default): reads MuMu's memory from Windows, read only. No root, no ADB. | `nulls_reader` inside MuMu, read only. Needs root and ADB. |
| Other reader | `cr_reader` (turn Rootless off): needs root and ADB | Frida probe, developer fallback: this one loads code into the game |
| Touches | MuMu's own input library | ADB |
| Game versions | Rootless: 16.635 (`160635010`, `160635013`) and 17.456 (`172612006`), x86_64. `cr_reader` (root): 17.456 (`172612006`) only | 16.635 |

Settings has two touch options, *Humanized touches* (on by default) and *Mixed curved drags*. Turn them off for plain,
exact taps.

## Problems

| What you see | What to do |
| --- | --- |
| *Light AI is not installed yet* | Run `install.bat`. |
| *Windows refused access to MuMu's memory* | Start MuMu normally, not as administrator. |
| *Clash Royale was not found in MuMu* | Open the game and wait for the main screen. |
| *This Clash Royale version is not supported* | The game was updated. Wait for a Light AI update. |
| *Several MuMu instances are open* | Keep one open, or set the ADB address to 16384 + 32 x instance number. |
| *MuMu Player 12 was not found* | MuMu is in another folder: set the Windows variable `LIGHT_MUMU_DIR` to its `nx_main` or `shell` folder. |
| *no battle found yet* | Normal in the menu: start a battle. |
| *the battle could not be read for 30 s* | The game closed or froze. Light AI waits 90 s for the battle to come back, then stops: open the game again in MuMu and press **PLAY**. |
| Deck copy does not work | It needs MuMu's ADB, even in Rootless mode. Check the ADB address in Settings. |
| Cards are not placed | Check the screen size (step 3). |
| Antivirus alert | `LightAI.exe` is not signed and reads another program's memory. You can run `agent/light_app.py` from source instead (`pip install pywebview`). |

## Recordings

Every battle Light AI plays is recorded in `recordings/replays.db`, on your PC only: what was on the board, your cards,
the opponent's cards once they have landed, and the result. No account id or player name is written, and nothing is sent.
It takes about 0.5 MB per battle. You can delete the file at any time when Light AI is closed.

```
.venv\Scripts\python.exe agent\recordings.py list
```

## Tests

```
cd Light_probev1\agent
..\.venv\Scripts\python.exe -m unittest test_light_addons test_light_bridge test_live_view test_rootless test_stop_and_recovery test_audit_fixes test_rematch test_v4_view test_v150_addons test_golemsmash_rules test_planc test_model_catalog test_mastermind test_ui_window
```

## Licence and credits

MIT for Light AI's own code. See [CREDITS.md](https://github.com/axiomgitt/Light-Probe-Clash-Royale-AI/blob/main/Light_probev1/CREDITS.md): other parts keep their own licences.
Buttercup by B) · GolemSmash by willyy5 · cr-rl-public · Plan C by Superbaaaaber · FirstLight CR · Mastermind v1 by Mr-Badass2 · CRForge · TowerBench ·
