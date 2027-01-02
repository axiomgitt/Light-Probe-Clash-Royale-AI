<div align="center">
  <a href="https://github.com/axiomgitt/LightAI/blob/main/LICENSE">
    <img src="https://img.shields.io/github/license/axiomgitt/LightAI" alt="License">
  </a>
  <a href="https://github.com/axiomgitt/LightAI/releases/latest">
    <img src="https://img.shields.io/github/downloads/axiomgitt/LightAI/total" alt="Downloads">
  </a>
  <a href="https://github.com/axiomgitt/LightAI/graphs/contributors">
    <img src="https://img.shields.io/github/contributors/axiomgitt/LightAI.svg" alt="GitHub Contributors">
  </a>
  <a href="https://github.com/axiomgitt/LightAI">
    <img src="https://img.shields.io/badge/Visit-axiomgitt%2FLightAI-orange" alt="Visit axiomgitt/LightAI">
  </a>
</div>

<div>
  <p align="center">
    <a href="https://discord.gg/ZP8ZmDzBfM">
      <img src="https://img.shields.io/badge/Join%20our%20Discord-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Join our Discord" />
    </a>
    <a href="https://huggingface.co/axiomgitt/clash-royale-graveyard-ai">
      <img src="https://img.shields.io/badge/Free%20weights-Hugging%20Face-FFD21E?style=for-the-badge&logo=huggingface&logoColor=black" alt="Free weights on Hugging Face" />
    </a>
  </p>
</div>

# Light AI

Light AI plays **Clash Royale** and **Null's Royale** for you on the **MuMu Player 12** emulator on Windows.
It reads the battle live from memory, picks the moves with an AI model, and plays them with simulated touches.

**[Get for Windows](https://github.com/axiomgitt/LightAI)** ·
[Join our Discord](https://discord.gg/ZP8ZmDzBfM) ·
[Free weights](https://huggingface.co/axiomgitt/clash-royale-graveyard-ai)

https://github.com/user-attachments/assets/713ac6e5-97d5-4ff8-b46c-deefc5f345d6

<p align="center">
  <em>Light AI showcase (15 seconds): the app during a match next to the game, Models & Bridges, and Setup &
  settings.</em>
</p>

<p align="center">
  <img width="80%" alt="Light AI next to Clash Royale in MuMu" src="docs/light_ai_mumu.png" />
  <br>
  <em>Light AI on the left, MuMu with Clash Royale on the right. The window shows the match, the cards the model
  may play next, your elixir, the session log and the configuration panel. The board shows the name and health of each
  unit.</em>
</p>

> **For learning and research only.** Do not use it on Ladder or in online matchmaking. Use it in Training Camp,
> in Friendly Battles with people who agree, or on a private test server. Light AI does not check the battle type
> for you. [Supercell does not allow bots](https://supercell.com/en/safe-and-fair-play/): they are against the rules
> and can get your account banned.

## Contents

- [What it does](#what-it-does)
- [Requirements](#requirements)
- [Install](#install)
- [Models](#models)
- [The two games](#the-two-games)
- [Using Light AI](#using-light-ai)
- [Language](#language)
- [On your phone](#on-your-phone)
- [Recordings and privacy](#recordings-and-privacy)
- [Problems](#problems)
- [Project layout](#project-layout)
- [Tests](#tests)
- [Contributors](#contributors)
- [Licence and credits](#licence-and-credits)
- [Research purpose and disclaimer](#research-purpose-and-disclaimer)

## What it does

- **Plays for you:** reads the board, both hands, elixir, towers and timers, then places cards and uses abilities.
- **One-click models:** *Models & Bridges* downloads a model from its author's page and sets up the right bridge for it.
- **Any deck support:** some models play any deck, others are made for one deck (see [Models](#models)).
- **Match history:** record, win rate, best deck, matches, decks and models views, with filters.
- **Deck copy:** copies a popular deck from RoyaleAPI into the game's own copy-deck screen.
- **Phone control:** optional. Watch and control Light AI from your phone's browser.
- **Three languages:** English, Spanish and Chinese.
- **Updates:** Light AI tells you when a new version is out, and one click installs it.
- **Local recordings:** every battle is saved on your PC. Sharing them is optional and off by default.

<p align="center">
  <img width="32%" alt="Light AI compact mode panel" src="docs/capture_compact.png" />
  <br>
  <em>Compact mode. It shows the score and time, the cards the model may play next, your elixir, the estimated
  enemy elixir and hand, the next cards, and the STOP button.</em>
</p>

## Requirements

- Windows PC with **MuMu Player 12**.
- The game open in MuMu. Set the screen to **900x2000**, **1080x2400** or **720x1600**.
- About **2 GB** of free disk space. Put the folder **outside OneDrive**.
- Internet access to download models and updates.

## Install

1. Download **`LightAI-Setup-….exe`** from the [latest release](https://github.com/axiomgitt/LightAI/releases/latest)
   (open the link, then **Assets**). The Setup is in the Releases, not in the files of this page.
   It brings everything Light AI needs, Python included, and can copy your models, battles and settings from an
   older Light AI folder. Windows may say *unknown publisher* because the Setup is not signed: **More info**, then
   **Run anyway**.
2. Install **MuMu Player 12** and open Clash Royale in it.
3. Start **Light AI**, open **Models & Bridges** and click **Install** on a model.
4. Click **Check MuMu**, then **PLAY**.

**Updates:** new versions are installed from Light AI itself, see *Setup & settings > App & updates*.
Your models, battles and settings are kept.

<details>
<summary>Without the Setup (run from the source files)</summary>

1. Install **Python 3.12 (64-bit)** and tick *Add python.exe to PATH*. Light AI does not work with another version.
2. Download this repository, put the folder **outside OneDrive** (it needs about 2 GB), and run `install.bat` once.
   It must end with *Installation complete*. Then start Light AI with `.venv\Scripts\python.exe agent\light_app.py`.
3. `LightAI.exe` is not in the repository: it comes with the Setup, in the releases.

</details>

## Models

Want to know which model plays best? Open the [TowerBench leaderboard](https://ofthevalley.cc/towerbench/).

Models are not included. **Models & Bridges** downloads them in one click from the authors' pages below, and checks
each file before installing it. **Uninstall** moves a model to the Recycle Bin.
If `modele/` is empty, Light AI downloads CRYPtonite v0.6 (66 MB, by crip-torium, non-commercial use only)
by itself when it starts.

For any other model, use **+ Import model** or put the file in `modele/`. Light AI finds the right bridge by itself.

| Model | Where | Deck |
| --- | --- | --- |
| Light (Graveyard) | [huggingface.co/axiomgitt/clash-royale-graveyard-ai](https://huggingface.co/axiomgitt/clash-royale-graveyard-ai) | Graveyard |
| GolemSmash v1 / v2 / v3 | [huggingface.co/willyy5/GolemSmash](https://huggingface.co/willyy5/GolemSmash) | Golem, Hero Mini P.E.K.K.A, Phoenix, Bomber, Fireball, Evo Zap, Evo Elite Barbarians, Night Witch. Made for this deck only |
| Plan C (Entity V2) | by Superbaaaaber, install it from *Models & Bridges* | Graveyard Poison |
| Kylmaro Plan C | Plan C trained further, install it from *Models & Bridges* | Evo Furnace / Hero E-Wiz |
| Buttercup by B) | [huggingface.co/beeahk/buttercup-clash-royale-ai-model](https://huggingface.co/beeahk/buttercup-clash-royale-ai-model) | Elite Barbarians / Battle Ram |
| Mastermind v1 | [github.com/Mr-Badass2/mastermind-v1](https://github.com/Mr-Badass2/mastermind-v1) | Any deck |
| Hog 2.6 Specialist v0.2 (v0.1 too) | [github.com/riccont/crai](https://github.com/riccont/crai), Mastermind v1 trained further | Hog Rider, Hero Musketeer, Evo Cannon, Fireball, The Log, Evo Skeletons, Ice Golem, Ice Spirit. Made for this deck only |
| CRYPtonite v0.6 (v0.5 too) | [huggingface.co/crip-torium/CRYPtonite](https://huggingface.co/crip-torium/CRYPtonite), non-commercial use only | Any deck |
| cr-rl / PPO | [github.com/Superbaaaaber/cr-rl-public](https://github.com/Superbaaaaber/cr-rl-public) (releases) | General |

**GolemSmash** follows the rules of its author: always plain taps, and its own deck. From v3 on, its author asks for
ADB + root; Rootless works too, the choice is yours. Your settings for the other models do not change.

A model marked *old format* was made for another version of the network and cannot be loaded.

<p align="center">
  <img width="75%" alt="GolemSmash model in Light AI next to MuMu" src="docs/light_ai_mumu_golemsmash.png" />
  <br>
  <em>The GolemSmash model playing its own Golem deck. The window shows the model file, the trained deck and the
  match record. MuMu on the right shows the battle history of the game.</em>
</p>

## The two games

| | Clash Royale | Null's Royale |
| --- | --- | --- |
| Reader | **Rootless** (default): reads MuMu's memory from Windows, read only. No root. ADB is only used to find the window of a lost connection and for the deck copy. | `nulls_reader` inside MuMu, read only. Needs root and ADB. |
| Other reader | `cr_reader` (turn Rootless off): needs root and ADB | Frida probe, developer fallback: this one loads code into the game |
| Touches | MuMu's own input library | ADB |
| Game versions | Rootless: 16.635 (`160635010`, `160635013`) and 17.456 (`172612006`, `172701002`), x86_64. `cr_reader` (root): 17.456 (`172612006`, `172701002`) only | 16.635 |

Settings has two touch options, *Humanized touches* (on by default) and *Mixed curved drags*.
Turn them off for plain, exact taps.

<p align="center">
  <img width="28%" alt="Clash Royale board in MuMu with health bars and unit levels" src="docs/capture_jeu.png" />
  <br>
  <em>The board view from MuMu: towers and units with health bars and level badges, and the hand and elixir bar
  at the bottom.</em>
</p>

## Using Light AI

- **Models & Bridges:** install, import or remove models, and see which model plays which deck.
- **Match history:** see your record, win rate and best deck. The **Matches**, **Decks** and **Models** views have
  filters for deck type and game mode (Trophy Road, Classic Challenge).
- **Deck copy:** loads the popular decks from RoyaleAPI. You can also paste a deck link. **Copy to MuMu** opens the
  game's own copy screen, and you confirm it in the game. It needs MuMu's ADB, even in Rootless mode.
- **Setup & settings:** connection to MuMu, AI settings, gems, emotes, trophies and medals stop rules, touches,
  battle replays, updates, language and phone.
- **PLAY / STOP:** starts and stops a session on the chosen world (Clash Royale or Null's Royale).

<p align="center">
  <img width="75%" alt="Light AI compact mode next to Clash Royale" src="docs/light_ai_compact_showcase.png" />
  <br>
  <em>Compact mode next to the game. On the left: the score, the timer, the next card choices, both elixir counts
  and the enemy hand. On the right: the name and health of each unit on the board, and the hand.</em>
</p>

## Language

*Setup & settings > Language*: English, Español or 中文 (Simplified Chinese). The texts are in `agent/ui/lang/`; a
text without a translation stays in English.

## On your phone

Optional, off by default. Watch the game and control Light AI from your phone's browser, without installing anything
on the phone.

1. Install [Tailscale](https://tailscale.com) on the PC and on the phone, and sign in with the same account on both.
   It is free for personal use, encrypted, and works at home and away.
2. *Setup & settings > Phone*: turn on **Use Light AI from the phone**.
3. If the firewall shows *Closed* or *Too open*, press the button next to it and answer **Yes** to Windows.
4. Scan the code with the phone's camera, or type the address and the key.

The PC and MuMu must stay on. Nothing is opened to the Internet and no server of ours is used.

Everything that is not needed is off or stays on the PC:

- **Who can enter:** only the devices of your own Tailscale that have the key. Without Tailscale, turn on
  **Allow my home Wi-Fi**: the devices on the same Wi-Fi as the PC can then reach the page too, with the key.
  It is not encrypted there, so only at home, never on a public Wi-Fi.
- **Touching the game:** off. Turn on **Allow touching the game** to tap the game from the phone. A finger on the
  game can do everything you can, also spend gems. During a battle played by the AI your touches are not sent:
  the game has one finger, and the AI is using it.
- **What the phone can do:** watch, PLAY and STOP, choose an installed model, see the history, change how a session
  is played and when it stops. Gems, sharing your battles, installing or deleting models, copying decks, the
  connection to MuMu, updates and the phone page's own settings are only on the PC.
- **The key:** never show it, nor the code. **Change the key** disconnects every phone. A phone enters again after
  30 days.

The button adds one Windows rule, *Light AI (phone)*: ports 8790 to 8799, only for the devices chosen above, for the
program that runs Light AI (if you run Light AI from the source code, that program is Python itself). It also
switches off the rules Windows made for LightAI.exe with its own question: *Allow access* lets every address in on
every port, and *Cancel* blocks the phone. To remove our rule later, run this in a terminal opened as administrator:

```
netsh advfirewall firewall delete rule name="Light AI (phone)"
```

## Recordings and privacy

Every battle Light AI plays is recorded in `recordings/replays.db`, on your PC only: what was on the board, your
cards, the opponent's cards once they have landed, and the result. No account id or player name is written.
Battles are only sent while **Share my battles** is on (see below).
It takes about 0.5 MB per battle. You can delete the file at any time when Light AI is closed.

```
.venv\Scripts\python.exe agent\recordings.py list
```

### Players online

While it is open, Light AI sends a small signal every 10 minutes, to know how many people use it: a random number
(a new one each time it opens), its version, if the AI is playing, and if you share your battles (yes or no).
It goes to `presence.ofthevalley.cc`, run by the Light AI team. No name, no account, and the IP address is not
stored. The number of players shows next to *System status*.
Turn it off with *Setup & settings > App & updates > Count me*: you are no longer counted, the number is still shown.

### Share my battles

It is up to you: the switch is in *Setup & settings > Battle replays*, and you can change it at any time.
While it is on, **every battle recorded on this PC is sent**: the old ones, the next ones, and the ones you played
yourself while it was recording. They go to `telemetry.ofthevalley.cc`, run by the Light AI team, and are used to
train and improve Clash Royale AI models.

- **Sent:** what happened on the board, the decks and cards of both players, their trophies or medals when known,
  the result, the game mode and arena, the day (not the time), the AI model, the versions of Light AI and the game,
  and a few technical numbers (AI settings, speed, cards placed).
- **Not sent:** names, clans, account numbers, and battles played with a private model. The IP address is not stored.
- Each battle is sent once it is finished. **Battles already sent cannot be taken back.**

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
| Cards are not placed | Check the screen size (see [Requirements](#requirements)). |
| Antivirus alert | `LightAI.exe` is not signed and reads another program's memory. You can run `agent/light_app.py` from source instead (`pip install pywebview`). |

## Project layout

| Folder | What is in it |
| --- | --- |
| `agent/` | Light AI app, bridges and model adapters, the window UI, the phone page and the tests |
| `probe/` | Read-only C memory readers (`cr_reader`, `nulls_reader`) and their notes |
| `cr_ai/`, `buttercup/`, `native_runner/`, `third_party/` | Model code and code from other authors, with their own licences |
| `outils/` | Build scripts and the Setup installer (Inno Setup) |
| `docs/` | Screenshots and help pages |
| `reports/` | Version changelogs (`CHANGELOG_v*.md`) |
| `telemetry_server/` | Server for the optional battle sharing and the online count |
| `tools/` | Helper scripts for adapting model files (for example, FirstLight checkpoints to Null's Royale 16.635) |
| `modele/` | Your model files (only a short `README.txt` is in the repository) |
| `licenses/` | Licence texts of third-party parts |

## Tests

Run this from the project root, after `install.bat`:

```
cd agent
..\.venv\Scripts\python.exe -m unittest test_light_addons test_online_count test_light_bridge test_live_view test_rootless test_stop_and_recovery test_audit_fixes test_rematch test_v4_view test_v150_addons test_golemsmash_rules test_planc test_model_catalog test_mastermind test_cryptonite test_ui_window test_replay_telemetry test_updater test_local_side test_gem_limit test_i18n test_phone
```

## Contributors

<a href="https://github.com/axiomgitt/LightAI/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=axiomgitt/LightAI" alt="Contributors" />
</a>

## Licence and credits

MIT for Light AI's own code. See [CREDITS.md](CREDITS.md) for the other parts, which keep their own licences.
Buttercup by B) · GolemSmash by willyy5 · cr-rl-public · Plan C by Superbaaaaber · FirstLight CR · Mastermind v1 by
Mr-Badass2 · Hog 2.6 Specialist by riccont · CRYPtonite by crip-torium (CC BY-NC 4.0) · CRForge · TowerBench.

Clash Royale, its card names and its artwork belong to Supercell.

## Research purpose and disclaimer

Light AI is an independent experimental research project. It tests neural networks, computer vision, machine learning and
game-state analysis. It shows what AI gameplay research can do. It is not meant to give you a competitive advantage
in public matchmaking.

Light AI is not affiliated with, endorsed by or sponsored by Supercell. Clash Royale and all its trademarks and
property belong to their owners. Light AI has no permission from Supercell. You must make sure that your use
follows the terms, policies and laws that apply to you.

Light AI is for learning and research only.
