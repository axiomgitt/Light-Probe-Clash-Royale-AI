# Light AI v1.6.4

**Light AI in Spanish** (thanks to tacosandtypescript-debug)
- *Setup & settings > Language*: English or Español. A text without a translation stays in English.

**Light AI on your phone** (thanks to tacosandtypescript-debug; optional, off by default)
- *Setup & settings > Phone*: turn it on and scan the code. The phone's browser shows the game live, the score and the elixir, PLAY / STOP, the models, the history and the settings of a session.
- Only your own devices can enter: through Tailscale (free, encrypted, at home and away), with a key. The home Wi-Fi can be allowed too: it is off by default, because the page is not encrypted there.
- Touching the game from the phone is off by default. When it is on, touches are not sent during a battle played by the AI.
- Gems, sharing your battles, installing or deleting models, the connection to MuMu and updates stay on the PC.
- One click sets the Windows firewall for Light AI alone, as narrow as possible, and switches off wider rules that Windows made by itself.

**New models: Hog 2.6 Specialist v0.2 and v0.1** (by riccont)
- Mastermind v1 trained further for one deck: Hog Rider, Hero Musketeer, Evo Cannon, Fireball, The Log, Evo Skeletons, Ice Golem, Ice Spirit. Install them in one click from *Models & Bridges*; v0.2 is the better one.
- Light says when your deck in the game is another one. For other decks, use Mastermind v1.
- According to their author, they like to wait for the other side to play first.

**Security: PyTorch 2.16**
- Light AI used PyTorch 2.5.1, which has two known flaws (CVE-2025-32434 and CVE-2026-24747): a model file prepared by someone with bad intentions could run code on the PC. It now comes with PyTorch 2.16.0. The models installed from *Models & Bridges* were checked before and are not concerned. Thanks to the player who reported it.
- This version needs the full **LightAI-Setup**. If you use the zip, run `install.bat` again: *Check setup* says when PyTorch is too old.
- Still, only import models from a source you trust.

**Rewards of a challenge**
- When a classic or grand challenge is over and Light pays the next entry, the game first shows the rewards that were not collected, one by one. Light stayed on the first one and the series ended. It now taps *Next* on each reward, turns the cards over, then starts the next battle. It needs a gem limit, as before.

**Internet cuts**
- When the Internet is cut, the game opens a window with one button (*Try again*, *Retry login*, *Reload game*...). Light never managed to tap it: the AI stayed in front of it, then the series ended. It is now found and tapped, in all the languages of the game.
- During a battle, Light looks for this window after 6 seconds without news from the game, so that the AI is back before the end of the battle.
- A longer cut no longer ends the series: Light waits for up to 30 minutes, and several cuts in the same battle are no longer counted as failures.
- When the battle was over before the connection came back, the next one starts by itself on the Trophy Road and in ranked. For a challenge, a friendly battle or 2v2, Light stops and says why: the Battle button of the home page would start another mode.
- When your account is opened on another device, Light does not take it back.
- During a maintenance break, Light tries again from time to time.
