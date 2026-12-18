"""Resume automatique et export d'analyse de combat pour Light AI (inspire de ZilchAI `replay_analysis.py` + `win_swing.py`).

Genere dans chaque dossier de partie (`agent/runs/<session>/match_XX/`) :
- `summary.json` : metriques cles (resultat, elixir moyen, temps bloque a 10 d'elixir,
  taux de confirmation de poses, latences, bascules de partie / degats de tour, defense) ;
- `summary.md` : resume lisible en 1 coup d'oeil (humain ou IA) ;
- `export_match_zip()` : export ZIP portable de la partie.

Usage CLI :
    python battle_summary.py <dossier_match> [--zip]
"""
from __future__ import annotations

import json
import math
import statistics
import sys
import zipfile
from collections import Counter, deque
from pathlib import Path
from typing import Any

FULL_ELIXIR_THRESHOLD = 9.5
TOWER_SWING_HP = 500.0
TOWER_SWING_WINDOW_S = 20.0


def _clock_str(tick: int) -> str:
    spent = max(0, int(tick)) * 50 // 1000
    if spent < 180:
        left = 180 - spent
        return f"{left // 60}:{left % 60:02d}"
    left = max(0, 300 - spent)
    return f"OT {left // 60}:{left % 60:02d}"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _detect_tower_swings(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detecte les moments cles ou nos tours perdent >= 500 PV en <= 20 s (equivalent win_swing)."""
    window: deque[tuple[float, int, float]] = deque()
    swings: list[dict[str, Any]] = []
    last_flag_t = -999.0
    for r in rows:
        t = r.get("t")
        tick = r.get("tick")
        thp = r.get("tower_hp")
        if t is None or tick is None or not isinstance(thp, dict) or not thp:
            continue
        total_hp = sum(float(v or 0.0) for v in thp.values())
        t = float(t)
        tick = int(tick)
        while window and t - window[0][0] > TOWER_SWING_WINDOW_S:
            window.popleft()
        if window:
            start_t, start_tick, max_hp = max(window, key=lambda x: x[2])
            drop = max_hp - total_hp
            if drop >= TOWER_SWING_HP and t - last_flag_t >= TOWER_SWING_WINDOW_S:
                swings.append({
                    "start_tick": start_tick,
                    "end_tick": tick,
                    "clock": _clock_str(tick),
                    "hp_lost": round(drop),
                    "duration_s": round(t - start_t, 1),
                })
                last_flag_t = t
                window.clear()
        window.append((t, tick, total_hp))
    return swings


def analyze_match(match_dir: Path) -> dict[str, Any]:
    match_dir = Path(match_dir)
    decisions_path = match_dir / "decisions.jsonl"
    result_path = match_dir / "result.json"
    identity_path = match_dir / "identity.json"

    rows = _read_jsonl(decisions_path)
    result = json.loads(result_path.read_text("utf-8")) if result_path.is_file() else {}
    identity = json.loads(identity_path.read_text("utf-8")) if identity_path.is_file() else {}

    elixirs: list[float] = []
    inf_ms: list[float] = []
    asked_ms: list[float] = []
    obs_ms: list[float] = []
    modes: Counter[str] = Counter()
    plays_total = plays_confirmed = plays_retried = plays_failed = 0
    full_elixir_s = longest_full_s = cur_full_s = 0.0
    prev_t: float | None = None

    for r in rows:
        t = r.get("t")
        el = r.get("elixir")
        if isinstance(el, (int, float)) and math.isfinite(el):
            elixirs.append(float(el))
        if isinstance(r.get("inference_ms"), (int, float)):
            inf_ms.append(float(r["inference_ms"]))
            if "p_play" in r:                 # le modele a vraiment ete interroge (SF-Net saute des lectures)
                asked_ms.append(float(r["inference_ms"]))
        if isinstance(r.get("obs_ms"), (int, float)):
            obs_ms.append(float(r["obs_ms"]))

        played = False
        for act in r.get("actions") or ():
            if "PLAY_CARD" in str(act.get("kind") or ""):
                played = True
                plays_total += 1
                tr = act.get("touches") or {}
                if tr.get("mode"):
                    modes[str(tr["mode"])] += 1
                conf = tr.get("confirmed")
                if conf is True:
                    plays_confirmed += 1
                elif conf is False:
                    plays_failed += 1
                if tr.get("retried"):
                    plays_retried += 1

        if isinstance(t, (int, float)):
            dt = max(0.0, min(2.0, float(t) - prev_t)) if prev_t is not None else 0.0
            prev_t = float(t)
            if not played and isinstance(el, (int, float)) and float(el) >= FULL_ELIXIR_THRESHOLD:
                full_elixir_s += dt
                cur_full_s += dt
                if cur_full_s > longest_full_s:
                    longest_full_s = cur_full_s
            else:
                cur_full_s = 0.0

    # Rapport de defense (reutilise defense_report.py si disponible)
    defense = None
    try:
        import defense_report
        defense = defense_report.analyse(decisions_path)
    except Exception:
        defense = None

    # Les confirmations arrivent apres l'ecriture de decisions.jsonl : le total exact est dans result.json.
    if isinstance(result.get("confirmed_plays"), int):
        plays_confirmed = result["confirmed_plays"]
    if isinstance(result.get("failed_plays"), int):
        plays_failed = result["failed_plays"]

    inf_ms = asked_ms or inf_ms
    swings = _detect_tower_swings(rows)
    ticks = [int(r["tick"]) for r in rows if isinstance(r.get("tick"), int)]
    duration_s = round((max(ticks) - min(ticks)) * 0.05, 1) if len(ticks) >= 2 else None
    confirm_pct = round(100.0 * plays_confirmed / plays_total, 1) if plays_total else None

    return {
        "match": match_dir.name,
        "won": result.get("won"),
        "crowns": result.get("crowns"),
        "model": result.get("checkpoint") or identity.get("checkpoint"),
        "duration_s": duration_s,
        "decisions": len(rows),
        "plays": {
            "total": plays_total,
            "confirmed": plays_confirmed,
            "retried": plays_retried,
            "failed": plays_failed,
            "confirm_rate_pct": confirm_pct,
            "modes": dict(modes),
        },
        "elixir": {
            "mean": round(statistics.mean(elixirs), 2) if elixirs else None,
            "full_wait_s": round(full_elixir_s, 1),
            "longest_full_wait_s": round(longest_full_s, 1),
        },
        "latency_ms": {
            "inference_median": round(statistics.median(inf_ms), 1) if inf_ms else None,
            "obs_median": round(statistics.median(obs_ms), 1) if obs_ms else None,
        },
        "tower_swings": swings,
        "defense": defense,
    }


def render_markdown(s: dict[str, Any]) -> str:
    won = s.get("won")
    outcome = "VICTOIRE" if won is True else ("DEFAITE" if won is False else "INCONNU")
    lines = [
        f"# Resume de combat — {s.get('match')} ({outcome})",
        "",
        f"- **Couronnes** : `{s.get('crowns')}` | **Duree** : `{s.get('duration_s')} s` | **Decisions** : `{s.get('decisions')}`",
        f"- **Poses** : `{s['plays']['total']}` (confirmees : `{s['plays']['confirmed']}`, reessais : `{s['plays']['retried']}`, echecs : `{s['plays']['failed']}`, modes : `{s['plays']['modes']}`)",
        f"- **Elixir** : moyenne `{s['elixir']['mean']}` | attente a >= 9.5 elixir : **`{s['elixir']['full_wait_s']} s`** (plus longue serie : `{s['elixir']['longest_full_wait_s']} s`)",
        f"- **Latence mediane** : inference `{s['latency_ms']['inference_median']} ms` | sonde `{s['latency_ms']['obs_median']} ms`",
    ]
    swings = s.get("tower_swings") or []
    if swings:
        lines += ["", "## Moments de bascule (degats >= 500 PV en <= 20 s)"]
        for sw in swings:
            lines.append(f"- `{sw['clock']}` (tick {sw['start_tick']}->{sw['end_tick']}) : **-{sw['hp_lost']} PV** en {sw['duration_s']} s")
    defense = s.get("defense")
    if isinstance(defense, dict):
        lines += [
            "",
            "## Defense",
            f"- Attaques : `{defense.get('attacks')}` | sans reponse : `{defense.get('unanswered')}` | reaction mediane : `{defense.get('reaction_median_s')} s`",
            f"- PV perdus en attente (>= 4 elixir) : `{defense.get('hp_lost_while_waiting')}` / `{defense.get('tower_hp_lost')}`",
        ]
    lines.append("")
    return "\n".join(lines)


def write_summary(match_dir: Path) -> tuple[Path, Path]:
    match_dir = Path(match_dir)
    s = analyze_match(match_dir)
    json_path = match_dir / "summary.json"
    md_path = match_dir / "summary.md"
    json_path.write_text(json.dumps(s, indent=2, ensure_ascii=False), "utf-8")
    md_path.write_text(render_markdown(s), "utf-8")
    return (json_path, md_path)


def anonymize_screenshot(src_path: Path, dst_path: Path) -> Path:
    """Masque les bandeaux de pseudo (haut et bas) d'une capture de combat (inspire de replay_privacy.py)."""
    from PIL import Image, ImageDraw
    with Image.open(src_path) as img:
        out = img.convert("RGB")
        w, h = out.size
        draw = ImageDraw.Draw(out)
        # Bandeau pseudo adverse (haut gauche) et joueur local (bas gauche)
        draw.rectangle((0, int(h * 0.01), int(w * 0.55), int(h * 0.085)), fill=(16, 20, 28))
        draw.rectangle((0, int(h * 0.77), int(w * 0.48), int(h * 0.83)), fill=(16, 20, 28))
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        out.save(dst_path)
    return dst_path


def export_match_zip(match_dir: Path, out_zip: Path | None = None, *, anonymize_screenshots: bool = False) -> Path:
    match_dir = Path(match_dir)
    write_summary(match_dir)
    dest = Path(out_zip) if out_zip else match_dir.with_suffix(".zip")
    keep = ("summary.md", "summary.json", "result.json", "identity.json", "decisions.jsonl")
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in keep:
            fp = match_dir / name
            if fp.is_file():
                zf.write(fp, arcname=f"{match_dir.name}/{name}")
        if anonymize_screenshots:
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                for img_path in sorted(match_dir.glob("*.png")):
                    anon = Path(td) / img_path.name
                    try:
                        anonymize_screenshot(img_path, anon)
                        zf.write(anon, arcname=f"{match_dir.name}/screenshots/{img_path.name}")
                    except Exception:
                        pass
    return dest


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python battle_summary.py <match_dir> [--zip]")
        sys.exit(2)
    target = Path(sys.argv[1])
    jp, mp = write_summary(target)
    print(f"Written: {mp} & {jp}")
    if "--zip" in sys.argv[2:]:
        zp = export_match_zip(target)
        print(f"Exported: {zp}")
