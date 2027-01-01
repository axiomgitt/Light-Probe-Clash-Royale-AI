"""Shareable battle screenshots. Raw captures and capture sidecars stay private."""
import io,json,re
from pathlib import Path
import numpy as np
from PIL import Image,ImageDraw,ImageFont
from .match_modes import OPPONENT_NAME

PRIVACY_VERSION='battle-screenshots/1'

def screenshot_candidates(game):
    """Only closed recordings, after intro and before the result transition."""
    game=Path(game)
    try:result=json.loads((game/'result.json').read_text())
    except (OSError,ValueError):return [],'Recording is not closed.'
    last=result.get('last_tick')
    if type(last) is not int:return [],'No verified last battle tick.'
    candidates=[]
    for path in sorted(game.glob('frame-t*.png')):
        match=re.fullmatch(r'frame-t(\d{5,8})\.png',path.name)
        if match and 160<=int(match[1])<last-100:candidates.append((int(match[1]),path))
    return candidates,None

def anonymize_battle_png(path):
    """Fail closed for unreviewed layouts/non-battle HUDs; never return original bytes."""
    with Image.open(path) as source:
        if source.size!=(1080,1920):raise ValueError('Unreviewed screenshot dimensions')
        pixels=np.asarray(source.convert('RGB'))
        # The pinned full-screen battle HUD has an elixir bar here. Results,
        # lobbies and menus must not be exported with the battle-only mask.
        strip=pixels[1840:1915,180:1050].astype(np.int16)
        purple=(strip[:,:,0]>strip[:,:,1]*1.3)&(strip[:,:,2]>strip[:,:,1]*1.3)&(strip[:,:,0]>80)&(strip[:,:,2]>80)
        if purple.mean()<.10:raise ValueError('Battle HUD is not verified')
        # Fresh pixels discard PNG text, EXIF and any embedded source metadata.
        out=Image.new('RGB',source.size);out.paste(source.convert('RGB'))
    draw=ImageDraw.Draw(out)
    # Opaque replacement of the entire identity header, including clan/badges.
    draw.rectangle((0,0,1079,199),fill=(20,24,31))
    font=ImageFont.load_default(size=38)
    draw.text((35,67),OPPONENT_NAME,font=font,fill='white')
    buffer=io.BytesIO();out.save(buffer,format='PNG',compress_level=4)
    return buffer.getvalue()

def add_screenshots(archive,game,prefix=''):
    candidates,reason=screenshot_candidates(game);frames=[];withheld=0
    for tick,path in candidates:
        try:png=anonymize_battle_png(path)
        except (OSError,ValueError):withheld+=1;continue
        name=f'screenshots/frame-{len(frames)+1:04}.png'
        archive.writestr(prefix+name,png)
        frames.append(dict(file=name,battle_seconds=round(tick*.05,3)))
    report=dict(format=PRIVACY_VERSION,opponent_name=OPPONENT_NAME,name_source='display_alias',
        images=frames,count=len(frames),unverified_frames_withheld=withheld,
        exclusions='Intro, result, lobby, unverified layouts and final five seconds are excluded.',
        redaction='Opaque full-width identity header; image metadata removed.',reason=reason)
    archive.writestr(prefix+'screenshots/index.json',json.dumps(report,indent=2))
    return report
