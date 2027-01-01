# Light AI v1.6.0

**A real Setup**
- `LightAI-Setup-1.6.0.exe` installs Light AI with everything it needs: no Python to install, no `install.bat`, no download during the installation.
- It can copy your models, battles and settings from your old Light AI folder. The old folder is not changed.
- It does not need administrator rights.

**Updates**
- Light AI tells you when there is a new version. One click installs it and opens Light AI again. Models, battles and settings are kept.
- *Setup & settings > App & updates* can also install new versions automatically. It is off by default.

**Share your battles (optional, off by default)**
- You can send your recorded battles, old ones included, to help train better AI models. Light AI asks once, explains what is sent, and you can stop at any time.
- Never sent: names, clans, account numbers, and battles played with a private model.

**Players online**
- The number of people using Light AI right now shows next to *System status*.
- To count them, every 10 minutes Light AI sends a random number, its version and if the AI is playing. No name, no account, no IP address stored. Turn it off in *Setup & settings > App & updates*.

**Challenges and tournaments**
- New setting: *Gems the bot may spend*, for one PLAY. It is 0 by default: Light AI never spends a gem unless you allow it.
- With a limit, Light AI reads the price of the entry twice before it pays, never goes over the limit, and stops when a price is not clear.
- It can also restart a challenge that is over, from the *Restart* button of the Battle page. Works in the 21 languages of the game.
- The *Restart* button was used and paid for in real challenges. The other paid entries were tested on drawn screens only: start with a small limit.
- Menu taps never land on a button that shows a gem or a green price.

**New model: CRYPtonite v0.5**
- By crip-torium, plays any deck. Install it from *Models & Bridges*. Free for non-commercial use only (CC BY-NC 4.0).
- On Clash Royale it is told when each unit and tower hits next, as in its training.

**Settings**
- *Setup & settings* is now sorted in 8 categories, with the expert options apart. Nothing was removed.

**GolemSmash v3**
- It can now play in Rootless mode. Its author recommends ADB + root: the choice is yours.

**Fixed**
- Challenges: after the last defeat, the *Battle* button turns into *Restart 10 gems* at the same place. A tap at that moment could buy a new entry, even with a gem limit of 0. Light AI now waits for the button to settle, looks again just before the tap, and stops if the number of gems changes.
- Rootless: after some restarts of MuMu, Light AI said "Clash Royale was not found in MuMu" although the game was open. It now looks in all of the game's memory.
- Rootless: in some battles (seen in the Crown Series) the opponent's cards, elixir and towers could be taken for yours, and a defeat counted as a win. Light AI now proves which side is yours. When it cannot, the battle is not counted.
- A settings file that is damaged or open in two windows no longer loses your choices.
