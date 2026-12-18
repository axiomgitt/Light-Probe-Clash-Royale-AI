"""Private live-match recordings and exact policy-input trajectories.

These are NOT crforge engine replays. Missing commands/decks and observation
parity keep every export out of the active training dataset.
"""
import argparse,gzip,hashlib,json,os
from collections import Counter
from datetime import datetime,timezone
from pathlib import Path
import numpy as np
from .memory_policy import parse_snapshot
from .schema_tables import BASE_SCHEMA,resolve_schema
from .game_build import layout
from .replay_analysis import export_bundle,REPLAY_LABEL
from .high_level import sanitize_high_level_meta
from .match_modes import identity as mode_identity,OPPONENT_NAME
from .win_swing import analyze as analyze_swings,summary as swing_summary

from .autoplay import atomic_json

def _confirmation_row(identity, attempts, unique_row):
    """Use shared attempt identifiers when available. Older logs may omit either field."""
    if not attempts:
        return unique_row
    compatible = set()
    identified = False
    for previous, row in attempts.items():
        shared = [(a, b) for a, b in zip(identity, previous) if a is not None and b is not None]
        if all(a == b for a, b in shared):
            compatible.add(row)
            identified |= bool(shared)
    if len(compatible) == 1:
        row = next(iter(compatible))
        if identified or row == unique_row:
            return row
    return None

def export(folder,metadata_path=Path('runtime/frozen/metadata.json'),*,result_override=None):
    folder=Path(folder);source=folder/'events.jsonl';out=folder/'replay';out.mkdir(exist_ok=True)
    if metadata_path==Path('runtime/frozen/metadata.json') and (folder/'metadata.json').is_file():metadata_path=folder/'metadata.json'
    metadata=json.loads(Path(metadata_path).read_text());schema=metadata['schema'];width=schema['seat_ints'];actions=schema['actions']
    schema_id=resolve_schema(metadata)
    schema_kw={'schema':schema_id} if schema_id!=BASE_SCHEMA else {}
    manifest=json.loads((folder/'manifest.json').read_text()) if (folder/'manifest.json').exists() else {}
    result=(result_override if result_override is not None else
            json.loads((folder/'result.json').read_text()) if (folder/'result.json').exists() else {})
    own=None;counts=Counter();seen_commands=set();inputs=[];own_deck=None;enemy_cards={};observed_start=None;value_events=[]
    confirmed_rows = set()
    unique_rows = {}
    consumed_rows = {}
    frame_tmp=out/'frames.jsonl.gz.tmp';timeline_tmp=out/'timeline.jsonl.gz.tmp'
    with source.open(encoding='utf-8') as events,gzip.open(frame_tmp,'wt',encoding='utf-8') as frames,gzip.open(timeline_tmp,'wt',encoding='utf-8') as timeline:
      for line in events:
        try:event=json.loads(line)
        except ValueError:counts['invalid_event_lines']+=1;continue
        kind=event['kind'];counts['event_'+kind]+=1
        if kind=='decision':
            dec=event.get('decision')
            if isinstance(dec,dict):
                value_events.append(dict(kind=kind,tick=event.get('tick'),
                    decision={'value':dec.get('value'),'local_wait_skip':bool(dec.get('local_wait_skip'))}))
        if kind=='match_verified':own=event['own']
        if kind=='model_input':
            raw=np.asarray(event['observation'],dtype=np.int32);bits=np.asarray(event['mask_bits'],dtype=np.uint8)
            if raw.ndim!=1 or not schema['header_ints']<=len(raw)<=width or (len(raw)-schema['header_ints'])%schema['entity_ints']:
                raise ValueError('Recorded observation layout differs from metadata')
            if bits.shape!=((actions+7)//8,):raise ValueError('Recorded mask layout differs from metadata')
            action=int(event['policy_action']);mask=np.unpackbits(bits,count=actions)
            if not 0<=action<actions or not mask[action]:raise ValueError('Recorded policy action is masked')
            effective=int(event.get('effective_action',action))
            if not 0<=effective<actions or not mask[effective]:raise ValueError('Recorded effective action is masked')
            padded=np.zeros(width,dtype=np.int32);padded[:len(raw)]=raw
            tick = int(event['tick'])
            key = (tick, effective)
            unique_rows[key] = len(inputs) if key not in unique_rows else None
            inputs.append((tick,padded,bits,action,effective));continue
        if kind in ('input_consumed', 'ability_input_consumed', 'placement_confirmed', 'ability_confirmed'):
            attempt = event.get('action', {})
            flat_action = attempt.get('decision', {}).get('flat_action')
            if attempt.get('tick') is not None and flat_action is not None:
                key = (int(attempt['tick']), int(flat_action))
                identity = (attempt.get('number'), attempt.get('sent_at'))
                if kind in ('input_consumed', 'ability_input_consumed'):
                    # Consumption follows the model decision. Keep its row even if a later decision repeats the tick.
                    row = unique_rows.get(key)
                    if inputs and (inputs[-1][0], inputs[-1][4]) == key:
                        row = len(inputs) - 1
                    attempts = consumed_rows.setdefault(key, {})
                    if identity in attempts and attempts[identity] != row:
                        row = None
                    attempts[identity] = row
                else:
                    row = _confirmation_row(identity, consumed_rows.get(key), unique_rows.get(key))
                    if row is not None:
                        confirmed_rows.add(row)
        if kind in ('projectile_observation','valk_probe','clock_paused','clock_resumed','clock_recovery_read_retry','clock_recovery_timeout','decision','decision_discarded','pending_input_wait','card_selection_tap_sent','input_consumed','input_sent_unconfirmed','placement_confirmed','placement_unconfirmed','placement_cancelled_before_arena',
                    'ability_input_consumed','ability_sent_unconfirmed','ability_confirmed','stopped','error'):
            # Only game/model fields; no screenshots, addresses or account identity.
            item={k:v for k,v in event.items() if k!='details'}
            if 'action' in item:item['action']={k:v for k,v in item['action'].items() if k not in ('controller',)}
            timeline.write(json.dumps(item)+'\n')
        if kind!='observation' or own is None:continue
        snap=event['snapshot']
        try:s=parse_snapshot(snap,own,allowed_card_levels=tuple(range(1,17)),allow_any_deck=bool(manifest.get('record_only') or manifest.get('any_deck')),**schema_kw)
        except ValueError:counts['discarded_snapshots']+=1;continue
        if observed_start is None:observed_start=s['tick']
        if own_deck is None:
            own_deck=[dict(card_id=c['card_id'],level=s['deck_levels'][i],slot_form=c['slot_words'][1]) for i,c in enumerate(s['deck'])]
        entities=[]
        fields=('object_id','name','owner','x','y','card_id','hp','max_hp','shield','level','state','deploy_ms','target','target_x','target_y','attack_ms','load_ms')
        for u in s['entities']:entities.append({k:u[k] for k in fields if k in u})
        projectiles=[{key:p[key] for key in ('object_id','name','owner','x','y','level')} for p in s.get('projectiles',[])]
        frames.write(json.dumps(dict(tick=s['tick'],own=own,elixir=s['elixir'],hand_slots=s['hand_slots'],
            queue_slots=s['queue_slots'],evolution_progress=s['evolution_progress'],entities=entities,projectiles=projectiles,finalized=s['finalized']))+'\n');counts['frames']+=1
        queue=s.get('deployment_queue') or {}
        for c in queue.get('entries',[]):
            identity=(c.get('address'),c.get('command_tick_candidate'),c.get('vtable_offset'),c.get('card_id'),c.get('x'),c.get('y'))
            if identity in seen_commands:continue
            seen_commands.add(identity)
            if c.get('vtable_offset')!=layout(s.get('game_version',160635010),abi=s.get('abi') or 'x86_64')['deployment_vtable'] or c.get('owner') not in (0,1) or not c.get('card_id'):
                counts['unresolved_command_records']+=1;continue
            item=dict(kind='native_deployment_received',first_observed_tick=s['tick'],command_tick_candidate=c['command_tick_candidate'],
                side=c['owner'],card_id=c['card_id'],card=c['card_name'],x=c['x'],y=c['y'],execution_tick=None,form=None)
            timeline.write(json.dumps(item)+'\n');counts['native_deployment_commands']+=1
            if c['owner']!=own:enemy_cards[str(c['card_id'])]=c['card_name']
    os.replace(frame_tmp,out/'frames.jsonl.gz');os.replace(timeline_tmp,out/'timeline.jsonl.gz')
    trajectory=None
    if inputs:
        ticks=np.array([x[0] for x in inputs],dtype=np.int32);obs=np.stack([x[1] for x in inputs]);bits=np.stack([x[2] for x in inputs])
        policy=np.array([x[3] for x in inputs],dtype=np.int32)
        effective=np.array([x[4] for x in inputs],dtype=np.int32)
        verified=np.array([action == 0 or i in confirmed_rows for i, action in enumerate(effective)],dtype=np.bool_)
        labels=np.where(verified,effective,-1).astype(np.int32)
        deck_columns=[i for i,n in enumerate(schema['header_fields']) if n=='deck']
        tmp=out/'trajectory.npz.tmp'
        with tmp.open('wb') as f:
            np.savez_compressed(f,obs=obs,mask_bits=bits,action=labels,policy_action=policy,effective_action=effective,action_confirmed=verified,
                seat=np.full(len(inputs),own,dtype=np.int8),tick=ticks,n_actions=np.array(actions,dtype=np.int32),
                flags=np.zeros(len(inputs),dtype=np.int32),battle=np.zeros(len(inputs),dtype=np.int32),
                deck=obs[:,deck_columns].astype(np.int16),
                player_won=np.full(len(inputs),1 if result.get('outcome')=='win' else 0 if result.get('outcome')=='loss' else -1,dtype=np.int8))
        os.replace(tmp,out/'trajectory.npz');trajectory='trajectory.npz';counts['exact_policy_inputs']=len(inputs);counts['confirmed_action_labels']=int(verified.sum())
    atomic_json(out/'metadata.json',metadata)
    with source.open('rb') as f:source_hash=hashlib.file_digest(f,'sha256').hexdigest()
    mode=mode_identity(manifest)
    raw_hl=result.get('high_level') if isinstance(result.get('high_level'),dict) else {}
    hl=sanitize_high_level_meta(dict(raw_hl,mode=mode['id'],outcome=result.get('outcome')))
    report=dict(format='royalmind-live-replay/1',created_utc=datetime.now(timezone.utc).isoformat(),
        opponent_name=OPPONENT_NAME,opponent_name_source='display_alias',
        battle_label=REPLAY_LABEL,label_source='owner_custom_label',replay_label=hl['replay_label'],high_level=hl,
        actual_game_mode=mode['id'],actual_game_mode_label=mode['label'],mode_evidence=mode['evidence'],
        source_events_sha256=source_hash,source_game_version=manifest.get('game'),model=manifest.get('model'),
        observation_profiles=manifest.get('observation_profiles',[]),own_side=own,own_deck=own_deck,
        opponent_cards_observed=enemy_cards,observed_start_tick=observed_start,result=result,counts=dict(counts),
        frames='frames.jsonl.gz',timeline='timeline.jsonl.gz',trajectory=trajectory,
        trajectory_format='royalmind-live-trajectory/1',exact_policy_inputs=bool(inputs),
        training_ready=False,engine_replay_complete=False,training_touched=False,
        limitations=['Full opponent deck not recorded','Queue sampling can miss commands; spells/abilities incomplete',
                     'Command receipt time differs from execution time','Live observations and masks still differ from simulator',
                     'Only confirmed own actions get action labels; unconfirmed labels are -1',
                     'Historical captures without model_input events have no exact trajectory'])
    swings=analyze_swings(value_events)
    atomic_json(out/'win-chance.json',swings)
    report['win_chance']=swing_summary(swings)
    atomic_json(out/'replay.json',report)
    analysis=export_bundle([out],out/(REPLAY_LABEL+' - AI analysis.zip'))
    return dict(path=str(out/'replay.json'),frames=counts['frames'],exact_policy_inputs=counts['exact_policy_inputs'],
                training_ready=False,analysis_path=analysis['path'],battle_label=REPLAY_LABEL,
                replay_label=hl['replay_label'],high_level_opponent=hl['high_level_opponent'],
                high_level_loss=hl['high_level_loss'],top100=hl['top100'],
                actual_game_mode=mode['id'])

def main():
    p=argparse.ArgumentParser();p.add_argument('folders',type=Path,nargs='+');a=p.parse_args()
    for folder in a.folders:print(json.dumps(export(folder)),flush=True)

if __name__=='__main__':main()
