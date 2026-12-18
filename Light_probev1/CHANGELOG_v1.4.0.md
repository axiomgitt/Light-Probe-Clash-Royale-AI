# Light AI v1.4.0

## New

- **Rootless mode for Clash Royale** (on by default): no root and no ADB.
- Rootless now gives the AI the full view (rich ON): hero / champion ability, evolution counter, targets, unit effects, projectiles and spell zones. Game version 172612006 only; other versions keep the basic view.
- **Check MuMu** tests the reader and the touch control, and says what is wrong.
- The touch trails can be shown over MuMu.
- **Models & Bridges** installs and uninstalls models in one click (by ofthevalley, PR #8). Each file is checked before it is installed. With no model at all, Light Probe v7 is downloaded at the first start.
- Battles are recorded on your PC for analysis or training (`recordings/replays.db`): the board at each reading, your cards, the opponent's cards once they have landed, and the result. Nothing is sent. `python agent/recordings.py list` shows them.
- **Auto-play in all battle modes** (friendly, ranked, trophy road, classic, challenges) is faster and more reliable: Play Again / OK / Battle is tapped as soon as it shows (~1.5 s), the tap is checked and repeated up to 3 times if missed, rewards and chests are closed automatically before or after tapping, and friendly battles still leave your friend time to accept without ever tapping the home Battle button.
- README, credits and licences.

## Fixed

- Rootless: the reader was restarted about every second in the menu, and leaked a Windows handle each time.
- Rootless: "waiting for a battle" now says why when the battle cannot be read.
- Rootless: clear messages instead of Python errors when MuMu or the game is missing, or runs as administrator.
- Rootless: if MuMu restarts during a match, Light AI reconnects instead of crashing.
- Rootless: with several MuMu instances, reading and touches now use the same one.
- MuMu is now detected on Android 15.
- If the game closes, crashes or freezes during a match, Light AI stops playing after 30 seconds instead of retrying forever. It waits up to 90 seconds for the battle to come back and goes on if it does; otherwise it stops with a clear message.
- ADB mode: **Stop** now works while the probe is being prepared.
- ADB mode: with the probe check turned off, the app no longer says *Probe attested* when the probe does not answer.
- Deck copy: the message now says that it needs MuMu's ADB, even in Rootless mode.
- **Stop** lets the current touch finish, so a finger no longer stays pressed in MuMu.
- A destroyed King tower counts as 3 crowns.
- The default model is one that can be loaded. Old-format models are marked in the list.
- Two Light AI windows can be open: the second no longer shows the page of the first.
- After an update, the window no longer shows the old interface.
- Just after a play, the empty slot no longer shifts the other cards (Buttercup and cr-rl could tap the wrong one).
- Two cards played almost together are confirmed one by one.
- The elixir of an ability is set aside as soon as it is tapped, and SF-Net knows its price.
- GolemSmash uses the ability of the right unit when two are on the board.
- cr-rl counts its evolutions from the cards really played.
- Rootless: the evolution counter follows the cards in an evolution slot only, and no longer freezes (Light V4 read it wrong).
- Root / ADB mode: same evolution counter fix on Clash Royale (cr_reader rebuilt).
- SF-Net no longer freezes when the PC is busy (decisions of up to several seconds): one thread and a higher priority for the AI.
- SF-Net links each of our units to the right play after a hero ability (they were one play off).
- A play is confirmed by its own unit only: a Musketeer shot or another card's unit no longer frees its elixir too early.
- A Fireball landing no longer confirms a Cannon played just after it (nor a hero's shot its own card, in Rootless).
- A slow touch is no longer given up while the game shows the card on its way (ADB + root), and an ability's price no longer confirms the next card.
- A Clash Royale battle joined or resumed midway is always played on your own side.
- Rootless: an ability tap that failed is no longer counted as done.
- A match that is interrupted and then goes on keeps its first part in the log, the summary and the recording.
- "Stop after this match" also works when the match is interrupted.
- An evolved Archer Queen is no longer taken for a Skeleton King in the enemy's deck.
- An enemy hero counts as one card, and an evolved Cannon / Inferno Tower is recognised.
- The match summary shows the model name, the real decision time and the touches of that match only.
- The match summary shows the confirmed plays instead of 0.
- Barbarian King costs 7 elixir in Rootless (it was read as 0).
- Crowns are no longer reversed (ADB: during the match, Rootless: in the history).
- One unusable reading no longer ends the session: it is skipped.
- If the window closes or crashes, the AI stops too.
- Pressing **PLAY** just as a session ends no longer leaves an AI that **Stop** cannot reach.
- Between matches, Light AI only taps screens it recognises when the last match did not end normally.
- ADB mode: if ADB freezes or closes, the touch is dropped, and the match stops after 4 lost touches.
- Rootless: buildings and spells are recognised without rich view, one failed read no longer restarts the search, a slow PC gets up to 75 seconds to find the battle, and a draw is a draw.
- Null's: when both accounts are known, the side seen on screen is kept.
- **Prepare probe** works even when *Prepare probe on start* is off, and **PLAY** waits for it.
- Importing a model never replaces another one with the same name, and refuses files that are not models.
- An interrupted match is listed as *Ended*, and the match number restarts at each **PLAY**.
- Holding F5 no longer starts and stops the AI.
- Model errors are explained. Models are opened in safe mode, so a file cannot run code.
- `install.bat` checks for Python 3.12 and stops when the installation fails.

## How to update

Replace the files (keep your `modele/` folder), run `install.bat` again, then start `LightAI.exe`.
