# Light AI v1.6.3

**New model: CRYPtonite v0.6**
- The same model trained further by crip-torium. Install it from *Models & Bridges*; v0.5 stays available. Non-commercial use only (CC BY-NC 4.0).

**The AI reads the enemy better**
- Plan C, cr-rl and Buttercup no longer count the shots of an enemy unit (Witch, Princess...) as new cards, and they see evolved and hero cards.
- Plan C and cr-rl count the elixir of enemy abilities and of the enemy Elixir Collector. When the AI joins a battle already under way, the units on the board no longer count as just paid.
- CRYPtonite, GolemSmash and Mastermind recognise the enemy Mirror, Zap and evolved Goblin Cage.
- FirstLight V4 models count the enemy Mirror and what it cost.
- Mastermind forgets a card that never landed, and keeps its memory of the battle after a short cut of the reader.
- The Inferno Tower correction against an X-Bow never picks a tile the game refuses.
- Barbarian King: its 7 elixir are counted by Plan C and cr-rl. Light tells you when your deck has a card the model does not know.

**Gems**
- PLAY pressed on a challenge that is over (*Restart 100*): with a gem budget, the bot now pays the entry and plays. It used to wait without a word unless *Start the first battle too* was on.
- The log says when the number of matches is too small for a whole challenge, when Auto-play is off, and when the series ends because all its matches are played.

**Settings**
- Changed during a session, these now apply at once or from the next battle: gem limit, auto-play, number of matches, stop rules, recording. This also works while the AI is still starting. For the others, Light tells you they apply at the next PLAY.
- Auto-play switched off, or fewer matches asked, between two battles: no new battle starts.
- A stop rule switched off then on again keeps the count of the session.
- The Bridge filter no longer changes the model you chose. Each game keeps its own model.
- The "Safe mode" switch did nothing: removed.

**Light AI window**
- When PLAY cannot start, or when the AI stops by itself, the reason shows on every page.
- The enemy hand no longer shows a card too early after the game refused one.
- Enemy heroes: only the hero itself is listed, no longer its shots or its skeletons. Ice Wizard, Electro Wizard and Goblinstein now appear.
- Clash Royale and Null's Royale wins are counted apart. "Current session" starts from zero at each PLAY.
- An update works with the RoyaleAPI window open, tells you when it failed, and shows what is new first.

**Battles**
- *History*: draws are counted in the lists by deck, mode and model.
- *Show unit names* and *Show touch trails* draw on the MuMu window Light plays on when several are open.
- Recorded battles note the enemy Miner and evolved Electro Dragon, and where Arrows were aimed.
- Null's Royale: when the first cards are all ignored by the game, Light changes the way it touches the screen.
- The automatic stop rules on trophies stop after the right battle. On Clash Royale the change is worked out from the trophies the game gives, no longer only read on the end screen; your current trophies are filled in by themselves; challenges and friendly battles are not counted. A number that cannot be read (Null's Royale, medals) counts as a usual win or loss instead of being ignored.
- The models think faster, with the same choices: CRYPtonite about 45 ms instead of 78, cr-rl 48 instead of 99, and Mastermind, GolemSmash, Buttercup and SF-Net gain too. Their threads no longer spin between two decisions, which leaves the processor to the game.
- Light tells you when MuMu runs slowly on your PC: that is when cards get lost.
- A short lag of MuMu no longer counts as a lost card. Abilities no longer look like lost cards in the "plays" count.

**Players online**
- The signal also says if you share your battles (yes or no). No name, no account. *Count me* turns it off.
