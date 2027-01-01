# Light AI v1.3.3

## New

- **Compact mode, new design.** During a match it shows the AI's cards, both players' elixir, the enemy's hand and next card, and a "Stop after this match" switch. Cards are grey while the AI waits and light up when it is about to play. The window is a bit bigger (400x760).
- **GolemSmash v2.** `golemsmash_v2.onnx` works, and so does the first GolemSmash. v2 knows the Barbarian King.
- **Deck copy page.** Light loads the 20 popular decks from RoyaleAPI. You can also paste a deck link. "Copy to MuMu" opens the game's own copy screen: you confirm it in the game.
- **RoyaleAPI window.** The blue button copies the deck link, so you can paste it in Light. The orange button sends the deck to MuMu.
- **New history page.** A summary at the top (record, win rate, best deck), three views (matches, decks, models), and filters by deck type and game mode (Trophy Road, Classic Challenge).

## Fixed

- **Evolved Archer Queen:** the AI never used her ability. It does now.
- **Barbarian King:** the AI never used his ability. It does now, at his real cost of 3 elixir. A deck with two champions works too.
- **Stop after 3 losses:** it also counted losses from earlier sessions, so the AI could stop after its first loss. It now counts only the current session.
- **Enemy hand:** a missed play no longer shifts the whole hand.
- **Reader:** if Clash Royale was restarted after the reader started, Light now restarts the reader. Before, the AI stayed on "waiting for a battle" even during a match.
- **Reader:** it stopped reading for 0.1 to 1 s several times per match ("battle manager revalidating"), because the game is often 1 or 2 ticks ahead of the server. It now accepts this small lead. Light restarts the reader on MuMu when a newer one comes with it.
- **Autoplay:** if Light starts while the end screen (Play Again / OK) is showing, it now taps Play Again. Before, it waited forever.
- **History:** crowns were sometimes reversed.
- **Display errors** in compact mode are written to the log instead of failing silently.

## Improved

- The history page loads faster (about 0.4 s instead of 1.1 s).
- The reader also reads the game mode (read only).

## Good to know

- Tested in real matches: GolemSmash v2, and the evolved Archer Queen and Barbarian King abilities.
- Not tested in a real match yet: stop after 3 losses, the enemy hand and grey cards in compact mode, compact mode on Null's Royale.
- Other AIs (not GolemSmash v2) don't know the Barbarian King. They use his ability as if it were the Skeleton King's.
- Path of Legends is not recognized in the history yet.
- Models are not on GitHub. Get `golemsmash_v2.onnx` from huggingface.co/willyy5/GolemSmash and put it in `modele/`.

## How to update

Replace the files with the new ones (keep your `modele/` folder), then start `LightAI.exe` again.

Files in this update:

- `LightAI.exe`
- `agent/light_app.py`, `agent/light_bridge.py`, `agent/light_launcher.py`
- `agent/sfnet_adapter.py`, `agent/golemsmash_adapter.py`
- `agent/live_view.py`, `agent/test_live_view.py` (new)
- `agent/ui/index.html`
- `probe/cr_reader.c`, `probe/out/cr_reader`
- `docs/` (new screenshots)
