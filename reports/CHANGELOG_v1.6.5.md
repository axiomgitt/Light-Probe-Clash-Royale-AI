# Light AI v1.6.5

**Internet cuts: the button is tapped at last**
- In Rootless mode, the default on Clash Royale, Light never looked for the window the game opens when the Internet is cut (*Try again*, *Retry login*, *Reload game*...). The AI stayed in front of it and the series ended. Light now finds this window in both modes and taps its button.
- When the battle goes on after the cut, the AI goes on with it. When the battle was over before the connection came back, the next one starts by itself on the Trophy Road and in ranked.
- Light also looks for this window while it waits for the first battle of a session. Before, nothing was done there for up to one hour.
- For a challenge, a friendly battle or 2v2 that was over when the connection came back, Light still stops and says why: the Battle button of the home page would start another mode. This guard now covers every way of reaching that button.
- ADB must be switched on in MuMu, also in Rootless mode: Light says so once when it cannot read the game's windows.

**A lighter window**
- During a session the window now refreshes once a second instead of four times. Measured in a battle, the window used up to one and a half times the processor the AI itself used. Minimised, it uses none, as before.

**A model that plays any deck for new players**
- With no model installed, Light AI now downloads CRYPtonite v0.6 by itself (66 MB, by crip-torium, from its author's page, non-commercial use only) instead of Light Probe v7, which needs a Graveyard deck.

**Light AI in Chinese**
- *Setup & settings > Language*: English, Español or 中文 (Simplified Chinese). A text without a translation stays in English.

**Graphics card (optional, off by default)**
- *Setup & settings > AI > Graphics card (AMD, Intel, NVIDIA)*: GolemSmash, CRYPtonite, Mastermind and the Hog 2.6 Specialist models can think on a graphics card of any brand, through DirectML. It needs a download of 25 MB. Light AI compares the card with the processor on the battle's own decisions and keeps the faster one, so switching it on does not make the AI think slower.
- Measured so far, the processor stays the faster one: CRYPtonite takes about 40 ms on the processor and 80 ms on a Radeon RX 5500 XT (150 ms on an RTX 3050 Ti), GolemSmash 13 ms against 105 ms. Only a part of Mastermind was faster on a card (11 ms against 15 ms). So for most PCs the option changes nothing, and it never slows the AI down.
- If the card fails during a battle, the AI goes on with the processor at once.
- The processor is fast enough to play. The game itself, in MuMu, uses far more of the PC than the AI.

**Fixes**
- Spanish: the message of a model that could not be installed was half in English.
