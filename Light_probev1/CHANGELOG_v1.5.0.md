# Light AI v1.5.0

## New

- **Check setup** (Play page and Setup & settings): one click checks MuMu, the screen size, root, the Android and game versions, the Rootless reader and touch, the model, PyTorch / ONNX, and the end-screen reading. Each problem comes with a plain fix. It only reads: nothing is changed. **Copy report** gives a text to paste on Discord, with no account, device or Windows user names in it.
- **Session stop rules** (Setup & settings > Session · stop rules): stop the session when the trophies (or Path of Legends medals, or league steps) drop by N from the session best or from the start, rise by N, reach a target, or could go under a floor with one more loss. The +/- number is read on the end screen with Windows' own OCR, before Play Again is tapped, in Rootless and ADB modes. Friendly battles are not counted. In ADB mode the total is also put right at every match with the exact trophies the game gives. **Test read** checks the reading on the end screen shown now. The current number is kept up to date after every match; floor and target need it filled in once.
- **Emotes** (off by default): *Few* sends the 2nd emote of the 2nd row of your emote menu 2 to 4 times a match (put a nice one there), *Friendly* about ten polite emotes (good luck, well played, thanks, good game, wow). Never while a card is about to be played, never the same one twice in a row in *Friendly*, and no mocking phrase. *Random* sends about ten pictures drawn from the first page of your emote menu, all different before one comes back. The emote button position can be changed, and **Test emote** tries it.
- **Two new models: Plan C** (by Superbaaaaber, Graveyard Poison) and **Kylmaro Plan C** (the same model trained further, Evo Furnace / Hero E-Wiz). Install them from *Models & Bridges*. They use their own timing: the *Mode* setting does not apply.
- `result.json` now keeps the opponent's deck (`opponent_deck`, `opponent_deck_forms`): the whole deck on Null's Royale, the cards seen so far on Clash Royale.

## Fixed

- A card is no longer tapped on a tile the game will refuse: the tap is skipped and logged as `[GUARD]`. A tile next to a legal one is still played, because the game moves it there. After 4 refusals in a row the guard turns itself off for that match.
- After waiting for the right moment to play, the board is read again, so the AI plays on what is there now and not on what was there before the wait.
- V4 models: the play delay chosen by the model (`execute_offset_ticks`) is now respected.

### FirstLight V4 models (Light v7, General...): they now see the game as in their training

- **The opponent**: the model never learned which cards the opponent had played. It thought the opponent had "between 0 and 10 elixir" for the whole battle. It now follows their elixir, their cards, their cycle and their evolutions.
- **Double and triple elixir**: the model was told "x1" until the end.
- **Destroyed towers** stay in its view, marked as destroyed.
- It places two-tile-wide buildings on the exact spot it chose, and uses its own timing for abilities too.
- Other models (SF-Net, GolemSmash, Buttercup, cr-rl) do not go through this. `LIGHT_V4_VIEW=0` gives the old view, to compare.

### Rootless: the same information as with root (Clash Royale 172612006, x86_64)

- **The opponent's cards and abilities** are read as soon as the game knows them, about half a second before they land, as in root mode. Until now Rootless only saw what was on the board, so it missed instant spells (Zap...) and counted some units as cards. A card that landed also stays readable for 2 more seconds, which root mode does not do.
- **The opponent's ability timers** are read from the game instead of estimated.
- **Trophies of both players and the arena / game mode** are read, so the trophy count of the session is put right at every match, as in root mode.
- **Card level and real elixir cost** of our deck come from the game.
- **Faster taps**: about 45 ms per card instead of 93 ms, the same timing as root. If the game loses 2 cards out of 12, the touches slow down by themselves. `LIGHT_IPC_TIMING=safe` forces the old timing.
- On another game version these extra readings are off and Rootless works as before.

### GolemSmash: ready for v3 (update by its author, willyy5)

- **New adapter**: fresher board at each decision, exact placements for some situations, better proof that a card was played, and a warning in the log when another deck is played.
- **The rules of its author apply when GolemSmash is picked, and only then.** Every GolemSmash uses plain taps on the centre of the tile. From v3 on, it plays with ADB + root only: the Rootless switch is shown off and locked. The settings of the other models are not changed.
- GolemSmash v1 and v2 can still be played with or without root.
- Its deck: Golem, Hero Mini P.E.K.K.A, Phoenix, Bomber, Fireball, Evo Zap, Evo Elite Barbarians, Night Witch. The app shows it and compares it with your active deck.

### All models

- Decisions follow the game's own clock, and the rest between two gestures goes from 250 to 60 ms (SF-Net keeps its own rhythm).
- **Null's Royale**: taps are one row higher, because cards landed one tile too close to our King. Light AI now checks where its cards land and corrects the row by itself. The outer columns, evolutions at the start and towers with an unknown id are fixed too, and one doubtful sign is no longer enough to switch sides.
- **Next battle**: a long opponent search is waited out (up to 30 minutes) instead of ending the series, and the Trophy Road screen is closed.
- Evolved Mortar, Tesla, Furnace, Goblin Cage, Goblin Drill, Electro Giant, Goblin Barrel, Mirror, Zap and Giant Snowball, and the Berserker, Tombstone and Barbarian Barrel heroes, are recognised as their card. The evolved Mortar was taken for another card.
- What a unit leaves behind (the bomb of a Balloon, Giant Skeleton, Mighty Miner or Bomb Tower, the skeletons of a Skeleton Barrel...) is no longer counted as a new card of the opponent.
- **Start the first battle too** (off by default): PLAY also taps Battle on the home page, in the game mode selected in the game. Nothing is tapped on another page.
- The chest won after a battle is opened in one go, and the reward inside (card, gold...) is recognised: the automatic next match could stay stuck on it.
- **Duels** (best of three, one deck per round): in Rootless mode and with root, Light now reads the deck of the current round, waits while decks are chosen and goes on with the next one, with the battle clock restarted for each round. The end of a round no longer slows the touches down. You choose the deck of each round yourself.
- An animation Light does not know (new event...) no longer blocks the automatic next match: after the OK of the end screen it is tapped on the empty left edge of the screen, 8 times at most, where no button is. Its picture is kept in `agent/runs/unknown_screens` on your PC.
- An event window over the end screen ("Naughty or nice?") is now closed, so it no longer blocks the automatic next match.
- **Training Camp** is recognised and named in the match history. Emotes stay off there: the quit button is where the emote button usually is.
- Two abilities used at once need two payments: one payment no longer confirms both (reported by willyy5).
- `result.json` says how many cards landed on the tile asked, and crashes are written to `bridge.log`.

## Credits

Plan C by Superbaaaaber, GolemSmash update by willyy5. Thanks!
