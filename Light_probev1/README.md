# Light AI

An AI that plays Clash Royale and Null's Royale on the MuMu Player emulator (Windows).

## ⬇️ [Download Light AI for Windows](https://github.com/axiomgitt/Light-Probe-Clash-Royale-AI/releases/latest)

The Setup is in the **Releases**, not in the files of this page: open the link, go down to **Assets** and take
**`LightAI-Setup-….exe`**. It installs everything. After that, Light AI tells you when there is an update.

**Discord:** https://discord.gg/cQN77Ngv7 · **Free weights:** https://huggingface.co/axiomgitt/clash-royale-graveyard-ai

<p align="center">
  <img width="80%" alt="Light AI and MuMu with unit names overlay" src="https://github.com/user-attachments/assets/c3cb1e16-4fce-4937-8ddb-50f92beb4f44" />
</p>

> **Educational and research use only.** Do not use it on Ladder or in online matchmaking. Use it in Training Camp,
> in Friendly Battles with people who agreed, or on a private test server. Light AI does not check the kind of battle
> for you. Bots are against the game's rules and can get an account banned.

## Install

1. Download **LightAI-Setup** from the [latest release](https://github.com/axiomgitt/Light-Probe-Clash-Royale-AI/releases/latest) and run it.
   It brings everything Light AI needs, Python included, and can copy your models, battles and settings from an older Light AI folder.
   Windows may say *unknown publisher*, because the Setup is not signed: **More info**, then **Run anyway**.
2. Install **MuMu Player 12** and open Clash Royale in it. Set the screen to **900x2000**, **1080x2400** or **720x1600**.
3. Start **Light AI**, open **Models & Bridges** and click **Install** on a model (see below).
4. Click **Check MuMu**, then **PLAY**.

**Updates:** Light AI tells you when there is a new version, and one click installs it. *Setup & settings > App & updates* can do it
automatically. Your models, battles and settings are kept.

<details><summary>Without the Setup (from the source files)</summary>

1. Install **Python 3.12 (64-bit)** and tick *Add python.exe to PATH*. Newer versions do not work with torch 2.5.1.
2. Download this repository, put the `Light_probev1` folder **outside OneDrive** (it needs about 2 GB), and run `install.bat` once.
   It must end with *Installation complete*. Then start Light AI with `.venv\Scripts\python.exe agent\light_app.py`.
3. `LightAI.exe` is not in the repository any more: it comes with the Setup, in the releases.

</details>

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
| CRYPtonite v0.6 (v0.5 too) | huggingface.co/crip-torium/CRYPtonite, install it from *Models & Bridges* (non-commercial use only) | Any deck |
| cr-rl / PPO | github.com/Superbaaaaber/cr-rl-public (releases) | General |

**GolemSmash** follows the rules of its author: always plain taps, and its own deck. From v3 on, its author asks for
ADB + root; Rootless works too, the choice is yours. Your settings for the other models do not change.

A model marked *old format* was made for another version of the network and cannot be loaded.

## The two worlds

| | Clash Royale | Null's Royale |
| --- | --- | --- |
| Reader | **Rootless** (default): reads MuMu's memory from Windows, read only. No root, no ADB. | `nulls_reader` inside MuMu, read only. Needs root and ADB. |
| Other reader | `cr_reader` (turn Rootless off): needs root and ADB | Frida probe, developer fallback: this one loads code into the game |
| Touches | MuMu's own input library | ADB |
| Game versions | Rootless: 16.635 (`160635010`, `160635013`) and 17.456 (`172612006`, `172701002`), x86_64. `cr_reader` (root): 17.456 (`172612006`, `172701002`) only | 16.635 |

Settings has two touch options, *Humanized touches* (on by default) and *Mixed curved drags*. Turn them off for plain,
exact taps.

## Language

*Setup & settings > Language*: English or Spanish. The texts are in `agent/ui/lang/`; a text without a translation stays in English.

## On your phone (optional, off by default)

Watch the game and control Light AI from the phone's browser, without installing anything on the phone. Beside the game it counts your trophies: what you had at the first battle of the session, what you have now and what each battle changed (Clash Royale only).

1. *Setup & settings > Phone*: turn on **Use Light AI from the phone**.
2. If the firewall shows *Closed*, press **Open the firewall** and answer **Yes** to Windows.
3. Scan the code with the phone's camera, or type the address and the key.

To use a deck of the *Decks* tab: **Copy to MuMu** opens the game on the phone, ready to be touched. Pick the deck to replace at the top of the game, then tap its yellow button **Copy to deck**.

At home the phone must be on the same Wi-Fi as the PC. Away from home, use [Tailscale](https://tailscale.com) on both.
The PC and MuMu must stay on. Nothing is opened to the Internet and no server of ours is used: the page only answers
devices of your own network that have the key. It is not encrypted on your Wi-Fi, so use it on networks you trust.
Turn off **Allow touching the game** to only watch, press PLAY and STOP.

## Problems

| What you see | What to do |
| --- | --- |
| *Light AI is not fully installed* | Run LightAI-Setup again (or `install.bat` if you use the source files). |
| *Windows refused access to MuMu's memory* | Start MuMu normally, not as administrator. |
| *Clash Royale was not found in MuMu* | Open the game and wait for the main screen. |
| *This Clash Royale version is not supported* | The game was updated. Wait for a Light AI update. |
| *Several MuMu instances are open* | Keep one open, or set the ADB address to 16384 + 32 x instance number. |
| *MuMu Player 12 was not found* | MuMu is in another folder: set the Windows variable `LIGHT_MUMU_DIR` to its `nx_main` or `shell` folder. |
| *no battle found yet* | Normal in the menu: start a battle. |
| *the battle could not be read for 30 s* | The game closed or froze. Light AI waits 90 s for the battle to come back, then stops: open the game again in MuMu and press **PLAY**. |
| Deck copy does not work | It needs MuMu's ADB, even in Rootless mode. Check the ADB address in Settings. |
| A card of a deck is in black and white | The account in MuMu does not have it yet. The game refuses a deck with such a card, so the deck is copied without it and its place stays empty. Light AI reads this from the game's memory (Clash Royale, Rootless mode, not while the AI plays); it stays on the PC. |
| Cards are not placed | Check the screen size (step 2). |
| Antivirus alert | `LightAI.exe` is not signed and reads another program's memory. You can run `agent/light_app.py` from source instead (`pip install pywebview`). |

## Recordings

Every battle Light AI plays is recorded in `recordings/replays.db`, on your PC only: what was on the board, your cards,
the opponent's cards once they have landed, and the result. No account id or player name is written.
No battle is sent unless you turn on **Share my battles**.
It takes about 0.5 MB per battle. You can delete the file at any time when Light AI is closed.

```
.venv\Scripts\python.exe agent\recordings.py list
```

### Players online

While it is open, Light AI sends a small signal every 10 minutes, to know how many people use it: a random number (a new
one each time it opens), its version, if the AI is playing, and if you share your battles (yes or no). It goes to `presence.ofthevalley.cc`, run by the Light AI
team. No name, no account, and the IP address is not stored. The number of players shows next to *System status*.
Turn it off with *Setup & settings > App & updates > Count me*: you are no longer counted, the number is still shown.

### Share my battles (optional, off by default)

It is up to you. Light AI asks once, and you can change your answer at any time in *Setup & settings > Battle replays*.
If you say yes, **every battle recorded on this PC is sent**: the old ones, the next ones, and the ones you played yourself
while it was recording. They go to `telemetry.ofthevalley.cc`, run by the Light AI team, and are used to train and improve
Clash Royale AI models.

- **Sent:** what happened on the board, the decks and cards of both players, their trophies or medals when known, the
  result, the game mode and arena, the day (not the time), the AI model, the versions of Light AI and the game, and a few
  technical numbers (AI settings, speed, cards placed).
- **Not sent:** names, clans, account numbers, and battles played with a private model. The IP address is not stored.
- Each battle is sent once it is finished. **Battles already sent cannot be taken back.**

## Tests

```
cd agent
..\.venv\Scripts\python.exe -m unittest test_light_addons test_online_count test_light_bridge test_live_view test_rootless test_stop_and_recovery test_audit_fixes test_rematch test_v4_view test_v150_addons test_golemsmash_rules test_planc test_model_catalog test_mastermind test_cryptonite test_ui_window test_replay_telemetry test_updater test_local_side test_gem_limit test_i18n test_phone test_session_trophies test_card_pictures test_own_cards
```

## Licence and credits

MIT for Light AI's own code. See [CREDITS.md](https://github.com/axiomgitt/Light-Probe-Clash-Royale-AI/blob/main/Light_probev1/CREDITS.md): other parts keep their own licences.
Buttercup by B) · GolemSmash by willyy5 · cr-rl-public · Plan C by Superbaaaaber · FirstLight CR · Mastermind v1 by Mr-Badass2 · CRYPtonite by crip-torium (CC BY-NC 4.0) · CRForge · TowerBench ·
