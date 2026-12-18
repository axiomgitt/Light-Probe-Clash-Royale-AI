"""Portable, local AI-analysis exports of captured in-game battles."""
import argparse
import gzip
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile

import numpy as np

from .match_modes import identity
from .high_level import sanitize_high_level_meta
from .win_swing import analyze as analyze_swings,summary as swing_summary
from .replay_privacy import OPPONENT_NAME,add_screenshots

REPLAY_LABEL = 'Friendly Battles'

README = """# Light AI battle analysis

Replay files use the owner's custom label "Friendly Battles" for organization.
This label does not identify the in-game mode. Each summary separately preserves
actual_game_mode, actual_game_mode_label and mode_evidence. User-confirmed modes
are identified as such; missing mode evidence remains Unknown mode.

Read summary.md first. summary.json contains results, provenance and coverage.
decisions.jsonl contains named hands, elixir, tower HP, visible entities,
opponent play history, policy choices and placement confirmation.
frames.jsonl contains captured battlefield frames. events.jsonl contains the
recorded decisions, commands and confirmation events.
metadata.json describes the exact policy observation schema.
trajectory.npz contains the original exact observations, legal masks and actions
when the recording captured them.
When screenshots are requested, screenshots/index.json lists anonymized battle
images. Their identity header is replaced with Light AI Opponent; image metadata,
intro/result/lobby screens, unverified layouts and the final five seconds are omitted.
Raw screenshots and capture sidecars are never copied into this archive.
win-chance.json contains model-estimated own/opponent win chances and swing
timestamps. A flag means the opponent estimate rose by at least 20 percentage
points within 30 seconds. These are uncalibrated review cues, not proven errors.

Ticks are 50 milliseconds. Elixir in decisions.jsonl uses ordinary 0-10 units.
Coordinates and timer units are described in metadata.json. Opponent elixir is
an estimate. Command receipt and visible deployment can occur at different times.
A confirmed WAIT label records a decision to wait. It sends no game input.
Partial recordings and missing inputs are identified in each summary.

Suggested analysis request

Analyze these Light AI battles, especially the losses. Identify long waits at
full elixir, legal affordable cards the model could have played, action
probabilities relative to the play threshold, missing evo/hero history entries,
and selected cards whose placement was never confirmed. Distinguish observed
facts from hypotheses. Cite battle IDs and ticks for each finding. Assess
observation encoding, policy timing and input execution. Explain coverage gaps
and any additional evidence needed before assigning a cause to a loss.
"""

def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def timeline(folder):
    path = folder / "timeline.jsonl.gz"
    if path.exists():
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            for line in stream:
                yield json.loads(line)


def named_decisions(folder, metadata):
    path = folder / "trajectory.npz"
    if not read_json(folder/"replay.json").get("trajectory") or not path.exists():
        return
    schema = metadata["schema"]
    fields = schema["header_fields"]
    names = metadata["vocabulary"]["names"]
    columns = {}
    for index, field in enumerate(fields):
        columns.setdefault(field, []).append(index)
    details = {event["tick"]: event["decision"] for event in timeline(folder)
               if event["kind"] == "decision"}
    def name(value):
        return names[int(value)] if 0 <= value < len(names) else None
    with np.load(path, allow_pickle=False) as data:
        ticks = data["tick"]
        observations = data["obs"]
        policy_actions = data["policy_action"]
        actions = data["effective_action"] if "effective_action" in data else policy_actions
        confirmations = data["action_confirmed"]
        labels = data["action"]
        masks = data["mask_bits"]
        action_count = int(data["n_actions"])
        for index, tick in enumerate(ticks):
            raw = observations[index]
            def values(field):
                return [int(raw[i]) for i in columns.get(field, [])]
            def scalar(field):
                items = values(field)
                return items[0] if items else None
            hand = [dict(card=name(card), cost=cost, form=form) for card, cost, form in
                    zip(values("hand_card"), values("hand_cost"), values("hand_form"))]
            action = int(actions[index])
            choice = dict(kind="WAIT", flat_action=action)
            if 1 <= action <= 2304:
                slot, tile = divmod(action-1, 576)
                row, col = divmod(tile, 18)
                choice.update(kind="PLAY", slot=slot, card=hand[slot]["card"],
                              form=hand[slot]["form"], row=row, col=col)
            elif action > 2304:
                choice.update(kind="ABILITY", slot=action-2305)
            choice.update(details.get(int(tick), {}))
            entities = []
            for entity in range(scalar("entity_count") or 0):
                start = schema["header_ints"] + entity*schema["entity_ints"]
                row = {field: int(raw[start+i]) for i, field in enumerate(schema["entity_fields"])}
                row["name"] = name(row["row"])
                entities.append(row)
            plays = []
            for play in zip(*(values("enemy_play_"+field) for field in
                              ("card", "cast", "form", "ticks", "x", "y", "flags"))):
                card, cast, form, age, x, y, flags = play
                if card >= 0:
                    plays.append(dict(card=name(card), cast=name(cast), form=form,
                                      age_ticks=age, x=x, y=y, flags=flags))
            mask = np.unpackbits(masks[index], count=action_count).astype(bool)
            yield dict(tick=int(tick), time_seconds=round(int(tick)*.05, 3),
                       own_elixir=scalar("elixir")/10000,
                       estimated_opponent_elixir=scalar("enemy_elixir")/10000,
                       hand=hand, towers={field: int(raw[i]) for i, field in enumerate(fields)
                                          if field.endswith("_hp") and field.startswith(("own_", "enemy_"))},
                       opponent_recent_plays=plays, entities=entities, decision=choice, policy_action=int(policy_actions[index]),
                       legal_action_count=int(mask.sum()), chosen_action_legal=bool(mask[action]),
                       placement_confirmed=None if action == 0 else bool(confirmations[index]),
                       action_label=int(labels[index]))


def add_battle(archive, folder, prefix="", battle_label=None,include_screenshots=False):
    folder = Path(folder)
    report = read_json(folder/"replay.json")
    metadata = read_json(folder/"metadata.json")
    label = read_json(folder/"label.json") if (folder/"label.json").exists() else {}
    result = report.get("result") or {}
    chances=read_json(folder/'win-chance.json') if (folder/'win-chance.json').exists() else analyze_swings(timeline(folder))
    model = report.get("model") or {}
    original_manifest = folder.parent/"manifest.json"
    manifest=read_json(original_manifest) if original_manifest.exists() else {}
    mode=identity(manifest,report)
    display_label=REPLAY_LABEL if battle_label is None else battle_label
    if not isinstance(display_label,str) or not 1<=len(display_label)<=80 or any(ord(c)<32 for c in display_label):
        raise ValueError('Replay labels must be a short single line.')
    summary = dict(format="royalmind-ai-analysis/1",
                   opponent_name=OPPONENT_NAME,opponent_name_source='display_alias',
                   battle_label=display_label,label_source='owner_custom_label',
                   actual_game_mode=mode['id'],actual_game_mode_label=mode['label'],mode_evidence=mode['evidence'],trophy_change=report.get('trophy_change'),
                   own_side=report.get("own_side"),
                   outcome=label.get("outcome", result.get("outcome", "unknown")),
                   score=label.get("score"),
                   crowns=dict(own=result.get("own_crowns"), opponent=result.get("enemy_crowns")),
                   own_deck=label.get("own_deck", report.get("own_deck")),
                   opponent_deck=label.get("opponent_deck"),
                   opponent_cards_observed=report.get("opponent_cards_observed", {}),
                   capture=label.get("capture", "Complete" if result.get("reason") == "Match finished" else "Partial"),
                   source_events_sha256=report.get("source_events_sha256"),
                   source_game_version=report.get("source_game_version"),
                   model={key: model[key] for key in ("name", "checkpoint_sha256", "release_id", "play_rule") if key in model},
                   frames=report.get("counts", {}).get("frames", 0),
                   decisions=0, confirmed_placements=result.get("confirmed"),
                   sent_placements=result.get("inputs"),
                   training_ready=report.get("training_ready", False),
                   engine_replay_complete=report.get("engine_replay_complete", False),
                   limitations=report.get("limitations", []))
    summary['win_chance']=swing_summary(chances)
    raw_hl=report.get('high_level') if isinstance(report.get('high_level'),dict) else (result.get('high_level') if isinstance(result.get('high_level'),dict) else {})
    hl=sanitize_high_level_meta(dict(raw_hl,mode=mode['id'],outcome=summary['outcome']))
    summary['replay_label']=hl['replay_label']
    summary['high_level']=hl
    if isinstance(label.get('review'),dict):
        # Preserve the review flag without exporting arbitrary private notes/paths.
        summary['review']=dict(status=label['review'].get('status'),training_candidate=bool(label['review'].get('training_candidate')))
    if include_screenshots:
        images=add_screenshots(archive,folder.parent,prefix)
        summary['screenshots']=dict(count=images['count'],privacy=images['format'])
    if report.get("trajectory") and (folder/"trajectory.npz").exists():
        with np.load(folder/"trajectory.npz", allow_pickle=False) as data:
            names = metadata["vocabulary"]["names"]
            summary["own_deck_cards"] = [names[int(card)] for card in data["deck"][0] if 0 <= card < len(names)]
    if not summary["score"] and result.get("own_crowns") is not None:
        summary["score"] = f'{result["own_crowns"]}-{result["enemy_crowns"]}'
    longest = 0.
    wait_start = None
    with archive.open(prefix+"decisions.jsonl", "w") as stream:
        for row in named_decisions(folder, metadata):
            stream.write((json.dumps(row)+"\n").encode("utf-8"))
            summary["decisions"] += 1
            if row["own_elixir"] >= 9.5 and row["decision"]["kind"] == "WAIT":
                if wait_start is None:
                    wait_start = row["tick"]
                longest = max(longest, (row["tick"]-wait_start)*.05)
            else:
                wait_start = None
    summary["longest_observed_wait_at_9_5_or_more_elixir_seconds"] = round(longest, 3) if summary["decisions"] else None
    archive.writestr(prefix+"summary.json", json.dumps(summary, indent=2))
    hl_line = ''
    if hl.get('high_level_opponent') or hl.get('high_level_loss'):
        bits = []
        if hl.get('opponent_rank') is not None:
            bits.append(f'rank #{hl["opponent_rank"]}')
        if hl.get('pre_match_medals') is not None:
            bits.append(f'{hl["pre_match_medals"]} medals')
        if hl.get('gc_wins') is not None:
            gc_rec = f'{hl["gc_wins"]}-{hl["gc_losses"]}' if hl.get('gc_losses') is not None else f'{hl["gc_wins"]}W'
            bits.append(f'GC {gc_rec}')
        if hl.get('high_level_loss'):
            bits.append('training loss')
        detail = f' ({", ".join(bits)})' if bits else ''
        hl_line = f'High-level match flag: {hl["replay_label"]}{detail}.\n\n'
    text = (f'# {summary["battle_label"]}\n\n'
            f'Opponent display alias: {OPPONENT_NAME}. Original player names are not exported.\n\n'
            f'Replay label chosen by the owner. Recorded game mode: {summary["actual_game_mode_label"]} ({summary["actual_game_mode"]}).\n\n'
            f'{hl_line}'
            f'Outcome {summary["outcome"]}, score {summary["score"] or "unknown"}.\n\n'
            f'Opponent deck {summary["opponent_deck"] or "see observed cards in summary.json"}.\n\n'
            f'{summary["frames"]} captured frames and {summary["decisions"]} exact policy inputs.\n'
            f'Confirmed placements {summary["confirmed_placements"]}.\n\n'
            f'Estimated win-chance swings against you: {chances["count"] if chances["status"]=="available" else "unavailable"}.\n'
            'Model estimates are uncalibrated. A flag is a review cue, not a proven mistake.\n\n'
            f'Longest observed WAIT interval at 9.5 or more elixir {str(round(longest, 3))+" seconds" if summary["decisions"] else "unavailable"}.\n'
            'This interval measures recorded decisions. Gaps between recordings can hide intervening state.\n\n'
            'Coverage details and source hashes are in summary.json.\n')
    archive.writestr(prefix+"summary.md", text)
    archive.writestr(prefix+'win-chance.json',json.dumps(chances,indent=2))
    archive.write(folder/"metadata.json", prefix+"metadata.json")
    if report.get("trajectory") and (folder/"trajectory.npz").exists():
        archive.write(folder/"trajectory.npz", prefix+"trajectory.npz")
    for source, target in (("frames.jsonl.gz", "frames.jsonl"), ("timeline.jsonl.gz", "events.jsonl")):
        if (folder/source).exists():
            with gzip.open(folder/source, "rb") as data, archive.open(prefix+target, "w") as dest:
                shutil.copyfileobj(data, dest)
    return summary


def export_bundle(folders, destination, battle_label=None,include_screenshots=False):
    """Write a complete archive atomically. Source recordings stay in place."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    folders = [Path(folder) for folder in folders]
    if not folders:
        raise ValueError("No saved recordings were found.")
    handle, temporary = tempfile.mkstemp(prefix=destination.stem+"-", suffix=".tmp", dir=destination.parent)
    os.close(handle)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.writestr("README.md", README)
            summaries = []
            for index, folder in enumerate(folders, 1):
                prefix = f"battle-{index:03}/" if len(folders) > 1 else ""
                summaries.append(add_battle(archive, folder, prefix, battle_label,include_screenshots))
            archive.writestr("index.json", json.dumps(summaries, indent=2))
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return dict(path=str(destination.resolve()), battles=len(folders))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument('--screenshots',action='store_true',help='Include anonymized battle screenshots only')
    args = parser.parse_args()
    print(json.dumps(export_bundle(args.folders, args.out,include_screenshots=args.screenshots)))


if __name__ == "__main__":
    main()

