"""Replay review cues from Light AI's acting-seat outcome value, not calibrated odds."""
from collections import deque
import math
import numbers


def value_to_win_pct(value):
    """Light AI's value (-1 loss .. 1 win, acting seat) as a whole-number live estimate 0..100, or None when unusable.
    Same conversion as analyze(): own=(clip(value,-1,1)+1)/2. An estimate for the Play screen, not calibrated odds."""
    if isinstance(value,bool) or not isinstance(value,numbers.Real):return None
    try:value=float(value)
    except (OverflowError,TypeError,ValueError):return None
    if not math.isfinite(value):return None
    return round((max(-1.,min(1.,value))+1.)/2.*100)


def decision_win_pct(decision):
    """value_to_win_pct for a decision event, or None. A local WAIT skip (no model call) carries a placeholder 0.0 value,
    so it never counts as an estimate."""
    if not isinstance(decision,dict) or decision.get('local_wait_skip'):return None
    return value_to_win_pct(decision.get('value'))


def analyze(events,window_seconds=20,minimum_rise=.40,smooth_seconds=3):
    window_ticks=round(window_seconds*20)
    smooth_ticks=max(0,round(smooth_seconds*20))
    smooth_window=deque();smooth_sum=0.0
    recent=deque();samples=[];swings=[];last_flag=-window_ticks;last_tick=None
    for event in events:
        if not isinstance(event,dict) or event.get('kind')!='decision':continue
        decision=event.get('decision')
        if not isinstance(decision,dict) or decision.get('local_wait_skip'):continue
        tick=event.get('tick');value=decision.get('value')
        if type(tick) is not int or tick<0 or isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):continue
        if last_tick is not None and tick<=last_tick:continue
        last_tick=tick
        own=(max(-1.,min(1.,float(value)))+1)/2
        opponent=1-own
        samples.append(dict(tick=tick,at_seconds=round(tick*.05,3),raw_value=float(value),own=own,opponent=opponent))
        if smooth_ticks>0:
            smooth_window.append((tick,opponent));smooth_sum+=opponent
            while smooth_window and tick-smooth_window[0][0]>smooth_ticks:smooth_sum-=smooth_window.popleft()[1]
            smoothed=smooth_sum/len(smooth_window)
        else:
            smoothed=opponent
        while recent and tick-recent[0][0]>window_ticks:recent.popleft()
        if recent:
            start_tick,start_probability=min(recent,key=lambda row:row[1])
            rise=smoothed-start_probability
            if rise+1e-9>=minimum_rise and tick-last_flag>=window_ticks:
                swings.append(dict(start_tick=start_tick,end_tick=tick,start_seconds=round(start_tick*.05,3),
                    at_seconds=round(tick*.05,3),opponent_from=round(start_probability,4),opponent_to=round(smoothed,4),
                    rise_points=round(rise*100,2)))
                last_flag=tick
                recent.clear()  # one cue for this swing, not one per decision
        recent.append((tick,smoothed))
    return dict(version=2,status='available' if samples else 'unavailable',source='value_head',
        calibrated=False,perspective='acting_player',conversion='own=(clip(value,-1,1)+1)/2; opponent=1-own',
        note='Model estimates, not calibrated win probabilities. Flags identify moments to review, not proven mistakes.',
        rule=dict(minimum_rise_points=round(minimum_rise*100,2),window_seconds=window_seconds,smooth_seconds=smooth_seconds),
        flagged=bool(swings),count=len(swings),swings=swings,samples=samples)


def summary(analysis):
    return {key:value for key,value in analysis.items() if key!='samples'}
