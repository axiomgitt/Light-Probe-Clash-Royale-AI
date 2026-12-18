# Light AI v1.3.1

## New

- SF-Net bridge: Light AI can run the SF-Net model by Clash AI, on Clash Royale and Null's Royale. Its code is shared with its author's agreement; the weights are not included.
- SF-Net was trained with information a human player does not see: the exact enemy elixir, and enemy cards just before they land. Only the SF-Net bridge uses them.
- Readers: unit state, level, heading and status, ability timers, and cards on their way.

## Fixed

- Cards played on the last row behind the King tower were refused (all models).
- The model list could show a different model than the one playing.
- The model picked through the Bridge list is now remembered for each game.
- Defence report: a card played just before an attack now counts.

## How to update

1. Replace the files with the new ones.
2. Coming from v1.2.0 or older: run `install.bat` once (it installs `onnxruntime`, needed by GolemSmash).
3. Start `LightAI.exe` and click **Prepare probe (MuMu)**: the readers have changed.

Read-only probe, ADB taps only, local friendly battles / private test server.
