# Credits and licences

Light AI's own code is under the MIT licence (`LICENSE`). These parts come from other people and keep their own terms:

| Part | From | Licence |
| --- | --- | --- |
| `native_runner/` | FirstLight CR, github.com/Jaasssoooonnnnn/FirstLight_CR (modified) | Apache-2.0 (`native_runner/LICENSE`) |
| `cr_ai/` | cr-rl-public, github.com/Superbaaaaber/cr-rl-public | MIT (`cr_ai/LICENSE`) |
| `buttercup/` | **Buttercup by B)** | Buttercup Attribution License (`buttercup/LICENSE`) |
| `third_party/golemsmash/`, `agent/golemsmash_adapter.py`, `agent/golemsmash_micro_v2.py`, `agent/pig_answers.py` and their tables | GolemSmash by willyy5 | MIT |
| `agent/planc_net/` | Plan C (Entity V2) interface package by Superbaaaaber | MIT (`agent/planc_net/LICENSE`, `licenses/PlanC-MIT.txt`). The author's current repository, github.com/Superbaaaaber/Attention-is-all-you-in-ClashRoyale-need, now uses another licence, "MIT + NO CLAUDE" (MITNC-1.0): read it before you reuse that version. The weights are not included. |
| `third_party/mastermind/` | Mastermind v1, github.com/Mr-Badass2/mastermind-v1 (unchanged) | GNU AGPL-3.0-only (`third_party/mastermind/LICENSE`), also for `agent/mastermind_adapter.py`, `agent/mastermind_fast.py` and `agent/test_mastermind.py`, which only work with it. The weights are not included. |
| The models CRYPtonite v0.6 and v0.5 (`agent/cryptonite_adapter.py` plays it) | CRYPtonite by crip-torium, https://huggingface.co/crip-torium/CRYPtonite | CC BY-NC 4.0 (https://creativecommons.org/licenses/by-nc/4.0/): non-commercial use only. The weights are used unchanged. They are not included: Light AI downloads them from the author's page when you install the model. |
| Some card data in `agent/data/light_tables/` | CRForge, github.com/voonhous/crforge | Apache-2.0 (text in `native_runner/LICENSE`, notice in `agent/data/light_tables/NOTICE-crforge`) |

The pictures of the cards in the decks are not part of this repository: Light AI downloads each one once from [RoyaleAPI](https://royaleapi.com) when it is first shown, and keeps it on the PC (`agent/card_pictures.py`).

Clash Royale, its card names and its artwork belong to Supercell. Light AI is not affiliated with or endorsed by Supercell.
