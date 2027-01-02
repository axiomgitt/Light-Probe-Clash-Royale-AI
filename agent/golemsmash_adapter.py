# GolemSmash adapter for Light AI 1.4.0
from __future__ import annotations
import base64
import gzip
import hashlib
import json
import math
import os
import re
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import numpy as np

import cpu_threads
HERE = Path(__file__).resolve().parent
SONDE = HERE.parent
DEFAULT_MODEL = SONDE / 'third_party' / 'golemsmash' / 'model.onnx'
DATA = SONDE / 'native_runner' / 'data' / 'competitive'
TICK_MS = 50
(HAND, TILES, COLS, ROWS) = (4, 576, 18, 32)
FIRST_ABILITY = 1 + HAND * TILES
N_ACTIONS = FIRST_ABILITY + 2
(HEADER, ENT, MAX_ENT) = (224, 34, 200)
SEAT_INTS = HEADER + ENT * MAX_ENT
ELIXIR_SCALE = 10000
PLAY_DELAY_TICKS = 20
DECISION_TICKS = 5
DEFAULT_BEAT_TICKS = 5
START_COOLDOWN_TICKS = 90
LEVEL = 11
DEFAULT_LAG_TICKS = 2.6
DEFAULT_LAG_TICKS_ADB = 3.5
DEFAULT_SPELL_TILE_MODE = 'sample'
DEFAULT_AUTO_HP_SCALE = True
DEFAULT_SECTION_CLOCK = True
DEFAULT_SPEND_GUARD = True
DEFAULT_ABILITY_HOLD = True
DEFAULT_INSTANT_SPELL_CMD_FALLBACK = True
DEFAULT_MICRO_V2 = True
DEFAULT_MICRO_V2_BANDIT = True
DEFAULT_MICRO_V2_INITIATE_CORE = False
DEFAULT_MICRO_V2_INITIATE_BANDIT = False
DEFAULT_DONT_FREEZE_STEPS = 0
DEFAULT_DONT_FREEZE_ELIXIR = 7.0
DEFAULT_DONT_FREEZE_PROB = 0.8
INSTANT_SPELL_FALLBACK_CARDS = frozenset({'Zap', 'Clone'})
SPEND_GUARD_TIMEOUT_S = 2.2
SPEND_GUARD_TIMEOUT_TICKS = 44
SPEND_GUARD_ORPHAN_TICKS = 32
SPEND_GUARD_ORPHAN_TICKS_ADB = 40
SPEND_GUARD_PENDING_MAX_TICKS = 28
SPEND_GUARD_PENDING_MAX_TICKS_ADB = 36
ABILITY_HOLD_TIMEOUT_S = 1.6
ABILITY_HOLD_TIMEOUT_TICKS = 32
REGULATION_MS = 180000
OVERTIME_END_MS = 300000
H = dict(tick=0, result=1, elixir=2, elixir_reserved=3, crowns=4, crowns_enemy=5, hand_refill_ms=6, hand_card=7, hand_cost=11, hand_pending=15, next_card=19, deck=20, enemy_seen=28, towers=36, entity_count=48, entity_overflow=49, decision_ticks=50, play_delay_ticks=51, seat=52, pending_count=53, episode_step=54, time_ms=55, section=56, section_type=57, section_left_ms=58, full_bar_ms=59, overtime=60, play_open_in_ticks=61, last_refusal=62, last_run_refusal=63, illegal=64, pending=65, deck_slot=81, deck_evolution=89, hand_form=97, ability=101, last_ability_run_refusal=113, enemy_play_count=114, enemy_elixir=115, enemy_play=116, queue=188, deck_level=192, enemy_seen_evolution=200, enemy_seen_evolution_need=208)
E = {n: i for (i, n) in enumerate(('id', 'kind', 'side', 'row', 'x', 'y', 'hp', 'max_hp', 'shield', 'state', 'flags', 'level', 'dx', 'dy', 'target', 'target_x', 'target_y', 'deploy_ms', 'attack_ms', 'load_ms', 'speed_percent', 'hit_speed_percent', 'buff_count', 'buff_0', 'buff_ms_0', 'buff_1', 'buff_ms_1', 'buff_2', 'buff_ms_2', 'aim_x', 'aim_y', 'time_left_ms', 'radius', 'ability_ticks'))}
(F_ALIVE, F_HIDDEN, F_INVISIBLE, F_UNDERGROUND, F_AIR, F_BUILDING, F_KING, F_CLONE, F_AWAKE, F_NO_MOVE, F_NO_ATTACK, F_CHARGED) = (1 << i for i in range(12))
(ST_STANDING, ST_MOVING, ST_ATTACKING, ST_DASHING, ST_DEPLOYING, ST_JUMPING, ST_SPAWN_PATHFIND, ST_CASTING) = (0, 1, 2, 3, 4, 5, 6, 10)
ST_WAITING_TO_DEPLOY = 11
TAG_CHARGING = 1 << 3
TAG_NO_MOVE = 1 << 6
TAG_NO_ATTACK = 1 << 10
TAG_INACTIVE = 1 << 20
TAG_ACTIVATING = 1 << 21
TAG_ABILITY_CASTED = 1 << 49
TAG_CASTING_ABILITY = 1 << 50
TAG_ENEMY_PRIVATE_MASK = 1 << 28 | 1 << 58 | 1 << 59
RAW_DUMP_PUBLIC_KEYS = ('nativeObjectId', 'owner', 'kind', 'name', 'cardId', 'deckCardId', 'dataGlobalId', 'x', 'y', 'z', 'previousZ', 'headingX', 'headingY', 'targetX', 'targetY', 'hp', 'maxHp', 'shield', 'maxShield', 'levelRaw', 'stateRaw', 'tags', 'landTick', 'deploying', 'deployRemainingMs', 'deployTimeMs', 'zone', 'projectile', 'invisibleCount', 'visibilityState', 'lifetimeMs', 'activeEffects', 'evolutionDiamond', 'evoDiamond', 'hasEvolutionDiamond')
HIDDEN_LANDTICK_CARDS = frozenset({26000032, 27000013})
DASH_UNITS = frozenset({'Assassin', 'BossBandit', 'MegaKnight', 'MegaKnight_EV1', 'GoldenKnight'})
DASH_SPEED_5T: dict[str, float] = {'Assassin': 900.0, 'BossBandit': 900.0, 'MegaKnight': 650.0, 'MegaKnight_EV1': 650.0, 'GoldenKnight': 650.0}
RIVER_JUMPER_UNITS = frozenset({'HogRider', 'RoyalHog', 'RoyalHog_EV1', 'RamRider', 'Prince', 'DarkPrince'})
BLD_FP1 = frozenset({'RageBottle', 'RageBarbarianBottle', 'RageBarbarianBottleEvo', 'CloneBottle', 'HealBottle', 'InvisibilityBottle', 'DarkElixir_Bottle', 'VinesBottle', 'RoyalDelivery', 'SkeletonContainer', 'SkeletonContainerNew', 'MagicBomb', 'Musketeer_hero_DummyBuilding', 'GoblinHero_Flag_Building', 'Boost', 'BushSpawner'})
BLD_FP2 = frozenset({'Tesla', 'Tesla_EV1', 'GoblinDrill', 'GoblinDrill_EV1', 'BrokenCannon', 'GiantSkeletonBomb', 'BombTowerBomb', 'BalloonBomb', 'BalloonHero_Bomb', 'MightyMinerBomb', 'CommonBomb', 'ThrownBomb'})
S90_BUILDING_UNITS = frozenset({'BalloonBomb', 'BalloonHero_Bomb', 'BarbarianHut', 'BombTower', 'BombTowerBomb', 'Boost', 'BrokenCannon', 'BushSpawner', 'Cannon', 'Cannon_EV1', 'CloneBottle', 'CommonBomb', 'DarkElixirCollector', 'DarkElixir_Bottle', 'ElixirCollector', 'FirespiritHut', 'GiantSkeletonBomb', 'GoblinCage', 'GoblinCage_EV1_TEMPNAME', 'GoblinCannon', 'GoblinDrill', 'GoblinDrill_EV1', 'GoblinHero_Flag_Building', 'GoblinHut', 'GoblinHut_Rework', 'HealBottle', 'InfernoTower', 'InvisibilityBottle', 'MagicBomb', 'MightyMinerBomb', 'Mortar', 'Mortar_EV1', 'MusketeerTurret', 'Musketeer_hero_DummyBuilding', 'RageBarbarianBottle', 'RageBarbarianBottleEvo', 'RageBottle', 'RoyalDelivery', 'SkeletonContainer', 'SkeletonContainerNew', 'Tesla', 'Tesla_EV1', 'ThrownBomb', 'Tombstone', 'TombstoneHero', 'TombstoneHero_broken_visual_dummy', 'TombstoneHero_visual_dummy', 'VinesBottle', 'Xbow'})
S90_AREA_DURATION_MS: dict[str, int] = {'AngryBarbarian_EV1_RageAEO': 2000, 'BabyDragon_EV1_wind_aeo': 6000, 'BarbarianKing_Damage_AeO': 2000, 'BarbarianKing_Pull_AeO': 2000, 'BarbarianRage': 5500, 'BarbarianRageEvoAeO': 5500, 'BattleHealerHeal': 1000, 'BattleHealerSpawnHealArea': 1000, 'BlowDartPoisonAeO_baseDamage': 1000, 'BlowDartPoisonAeO_fullDamage': 1000, 'BlowDartPoisonAeO_midDamage': 1000, 'Cannon_EV1_barrage_aeo_JULIO': 1950, 'Cannon_EV1_barrage_aeo_fast': 1850, 'Cannon_EV1_barrage_aeo_slow': 2050, 'Cannon_EV1_barrage_flight_aeo_JULIO': 1200, 'Cannon_EV1_barrage_flight_aeo_fast': 1100, 'Cannon_EV1_barrage_flight_aeo_slow': 1300, 'Cannon_EV1_barrage_visualizer_JULIO': 1950, 'Cannon_EV1_barrage_visualizer_fast': 1850, 'Cannon_EV1_barrage_visualizer_slow': 2050, 'Clone': 1000, 'DarkMagicAOE': 4000, 'Deflect': 4000, 'DummySpawnLittlePrinceGuard': 1000, 'DummyZap_EV1_Visual': 1500, 'ESpirit_Lightning': 1500, 'Earthquake': 3000, 'ElectroGiant_EV1_Pulse_AEO': 550, 'FirecrackerFireworksBig_EV1': 3000, 'FirecrackerFireworksSmall_EV1': 2500, 'Freeze': 3500, 'FreezeIceGolemite': 1000, 'Ghost_EV1_Summon_Damage_Area': 250, 'Ghost_EV1_Summon_Spawn_Area': 1100, 'GlobalClone': 1000, 'GoblinCurse': 6000, 'GoblinCurseBase': 6000, 'GoblinMorphAOEFoe': 1000, 'GoblinMorphAOEFriend': 1000, 'Graveyard': 9000, 'Graveyard_rework': 9000, 'Heal': 2000, 'HealSpirit': 1000, 'IceGolemiteHero_Damage_AEO': 3000, 'IceGolemiteHero_Death_Aeo': 1000, 'IceGolemiteHero_Slow_AEO': 3000, 'IceSpiritsAOE_EV1': 3000, 'InvisibilityArea': 1000, 'Knight_hero_TauntAEO': 1100, 'Lightning': 1500, 'Morph_SkeletonsFoe_AOE': 1000, 'Morph_SkeletonsFriend_AOE': 1000, 'Poison': 8000, 'Princess_EV1_DeathFreeze': 3500, 'Princess_EV1_projectile_aeo': 5500, 'Rage': 4500, 'RoyalDeliveryArea': 2000, 'ShieldArea': 1000, 'SkeletonBalloonEvoDummyAeO': 600, 'SkeletonBalloonEvoDummyAeO_DEATH': 600, 'SkeletonBalloonEvoDummyAeO_EXTRA': 600, 'SkeletonKingGraveyard': 10000, 'SuspiciousBush_DummyAEO': 1000, 'Tesla_EV1_AppearStun': 1500, 'TombstoneHero_Monster_Death_AEO': 2000, 'Tornado': 1050, 'ValkyrieHero_AEO': 350, 'Valkyrie_MiniTornado_EV1': 500, 'Vines_AeO': 1400, 'WizardHero_MiniTornadoAEO': 500, 'Zap_EV1': 5000, 'Zap_EV1_SpawnAOE_medium': 400}
TUNNEL_TRAIL_UNITS = frozenset({'GoblinDrillDig', 'GoblinDrill_EV1_Dig', 'GoblinDrillDig_EV1', 'MinerDig'})

def _bld_footprint(name: str) -> int:
    if name in BLD_FP1:
        return 1
    if name in BLD_FP2:
        return 2
    return 3

def _fnv1a32(value: str) -> int:
    res = 2166136261
    for byte in value.encode('utf-8'):
        res = (res ^ byte) * 16777619 & 4294967295
    return res
S90_EXTRA_BUFFS: dict[str, tuple[int, int, bool, bool, bool, bool, bool, bool]] = {'electro_dragon_hit_buff': (-100, -100, True, False, False, True, True, False), 'ArcherQueen_EV1_Rapid_Buff': (-25, 280, False, False, False, False, False, True), 'ArcherQueen_EV1_Ranger_Rapid': (-25, 0, False, False, False, False, False, True), 'BarbarianKing_Pull_Landing_Stun_Buff': (-100, -100, True, False, False, True, True, False), 'BarbarianKing_Rage_Buff': (130, 130, False, False, False, False, False, False), 'BarbarianKing_Stun': (-100, -100, True, False, False, True, True, False), 'BarbarianKing_Stun_special_no_reset': (-100, 0, True, False, False, True, False, False), 'GoblinDemolisher_ResetTargetBuff_1': (0, 0, False, False, False, False, False, False), 'GoblinDemolisher_ResetTargetBuff_2': (0, 0, False, False, False, False, False, False), 'IceGolemiteHero_Slow_Buff_Large': (-30, -30, False, True, False, False, False, False), 'IceGolemiteHero_Slow_Buff_Medium': (-30, -30, False, True, False, False, False, False), 'IceGolemiteHero_Slow_Buff_Small': (-30, -30, False, True, False, False, False, False), 'IceGolemiteHero_Slow_Buff_Tower': (-30, -30, False, True, False, False, False, False), 'IceWizardHeroCold': (-30, -30, False, True, False, False, False, False), 'IceWizardHeroSlow': (-30, -30, False, True, False, False, False, False), 'IceWizardHero_FreezeBuff_dummy': (-100, -100, True, False, False, True, True, False), 'Valkyrie_MiniTornado_EV1_BUFF': (0, 0, False, False, False, False, False, False), **{f'Vines_Trap_Snare_{sz}{suf}': (-100, -100, True, False, False, True, True, False) for sz in ('Base', 'Small', 'Medium', 'Large', 'XLarge', 'XXLarge', 'No_Effect') for suf in (('', '_1', '_2', '_3') if sz in ('Small', 'Medium', 'Large', 'XLarge', 'XXLarge') else ('_1', '_2', '_3'))}}
ENEMY_ABILITY_META: dict[str, tuple[float, int]] = {'ArcherQueen': (1.0, 1), 'ArcherQueen_EV1': (1.0, 1), 'BalloonHero': (2.0, 1), 'BarbLogBarbarianHero': (1.0, 1), 'BarbarianKing': (3.0, 1), 'BerserkerHero': (3.0, 1), 'BerserkerHero_BearForm': (3.0, 1), 'BossBandit': (1.0, 2), 'BowlerHero': (2.0, 1), 'DarkPrinceHero': (3.0, 1), 'DarkPrinceHero_Walking': (3.0, 1), 'ElectroWizardHero': (2.0, 1), 'EliteArcherHero': (2.0, 1), 'GiantHero': (2.0, 1), 'GoblinHero_Flag_Building': (1.0, 1), 'GoldenKnight': (1.0, 1), 'IceGolemiteHero': (2.0, 1), 'IceWizardHero': (2.0, 1), 'KnightHero': (2.0, 1), 'LittlePrince': (3.0, 1), 'MegaMinionHero': (2.0, 1), 'MightyMiner': (1.0, 1), 'MiniPekkaHero': (1.0, 1), 'Monk': (1.0, 1), 'MusketeerHero': (3.0, 1), 'SkeletonKing': (2.0, 1), 'TombstoneHero_Monster_Passive': (5.0, 1), 'ValkyrieHero': (3.0, 1), 'WizardHero': (1.0, 1), 'WizardHero_air': (1.0, 1), 'goblinstein_doctor': (2.0, 1)}
ENEMY_ABILITY_SELF_BUFFS: dict[str, frozenset[str]] = {'ArcherQueen': frozenset({'ArcherQueenRapid'}), 'ArcherQueen_EV1': frozenset({'ArcherQueen_EV1_Rapid_Buff'}), 'BerserkerHero': frozenset({'BerserkerHero_buff'}), 'BerserkerHero_BearForm': frozenset({'BerserkerHero_buff'}), 'BossBandit': frozenset({'BossBandit_ability_buff'}), 'BowlerHero': frozenset({'BowlerHero_ability_buff'}), 'ElectroWizardHero': frozenset({'ElectroWizardHero_Ability_Buff'}), 'EliteArcherHero': frozenset({'EliteArcherHero_Ability_Buff'}), 'GoldenKnight': frozenset({'GoldenKnightCharge'}), 'KnightHero': frozenset({'Knight_hero_AbilitySelfBuff'}), 'MegaMinionHero': frozenset({'MegaMinion_hero_Damage_Buff'}), 'MiniPekkaHero': frozenset({'MiniPekkaHero_buff_for_tag'}), 'Monk': frozenset({'ShieldBoostMonk'}), 'ValkyrieHero': frozenset({'ValkyrieHero_Charge'}), 'WizardHero': frozenset({'WizardHeroAbilityBuff'}), 'WizardHero_air': frozenset({'WizardHeroAbilityBuff'}), 'goblinstein_doctor': frozenset({'goblinstein_doctor_aura'})}
ENEMY_ABILITY_SPAWN_TO_CASTERS: dict[str, tuple[str, ...]] = {'IceWizardHero_FreezeAeo': ('IceWizardHero',), 'IceWizardHero_FreezeAeo_Dummy': ('IceWizardHero',), 'SkeletonKingGraveyard': ('SkeletonKing',), 'MightyMinerBomb': ('MightyMiner',), 'Deflect': ('Monk',), 'Knight_hero_TauntAEO': ('KnightHero',), 'MusketeerTurret': ('MusketeerHero',), 'Musketeer_hero_DummyBuilding': ('MusketeerHero',), 'DummySpawnLittlePrinceGuard': ('LittlePrince',), 'LittlePrinceGuard': ('LittlePrince',), 'Guardian': ('LittlePrince',), 'BarbarianKing_Damage_AeO': ('BarbarianKing',), 'BarbarianKing_Pull_AeO': ('BarbarianKing',), 'GiantHero_LandingAEO': ('GiantHero',), 'IceGolemiteHero_Damage_AEO': ('IceGolemiteHero',), 'IceGolemiteHero_Slow_AEO': ('IceGolemiteHero',), 'BalloonHero_Skeletrooper_Projectile': ('BalloonHero',), 'BalloonHero_Targeted_Skeletrooper_Projectile': ('BalloonHero',), 'BalloonHeroBombExplosion': ('BalloonHero',), 'BarbLogHeroProjectileReRolling': ('BarbLogBarbarianHero',), 'BarbLogBarbarianHeroNaked': ('BarbLogBarbarianHero',), 'DarkPrinceHero_Mount': ('DarkPrinceHero', 'DarkPrinceHero_Walking'), 'DarkPrinceHero_Walking': ('DarkPrinceHero',), 'TombstoneHero_Monster_Active': ('TombstoneHero_Monster_Passive',), 'Goblin_dummy': ('GoblinHero_Flag_Building',), 'EliteArcherHero_Dummy': ('EliteArcherHero',)}
ENEMY_ABILITY_CLOAK_CASTERS = frozenset({'ArcherQueen', 'ArcherQueen_EV1', 'BossBandit'})
ENEMY_ABILITY_FORM_CASTERS = frozenset({'WizardHero_air', 'BerserkerHero_BearForm', 'DarkPrinceHero_Walking'})
ENEMY_ABILITY_VICTIM_BUFF_TO_CASTERS: dict[str, tuple[str, ...]] = {'IceWizardHero_FreezeBuff': ('IceWizardHero',), 'IceWizardHero_FreezeBuff_dummy': ('IceWizardHero',), 'GiantHero_Slap_Stun': ('GiantHero',), 'BarbarianKing_Pull_Landing_Stun_Buff': ('BarbarianKing',), 'BarbarianKing_Stun': ('BarbarianKing',)}
REWORKED_TROOP = frozenset({'FirespiritHut'})
REMAPPED_S90_UNITS = frozenset({'BarbarianKing', 'BossBandit'})
VARIANT_CARD = {26000104: 28000025, 26000105: 28000025}
VARIANT_UNITS = {'MergeMaiden_Normal': 26000104, 'MergeMaiden_Mounted': 26000105}
TOWER_TROOP_NAMES: dict[int, str] = {159000000: 'PrincessTower', 159000001: 'Cannoneer', 159000002: 'DaggerDuchess', 159000004: 'ChefTower'}
TOWER_NAME_SET = frozenset(TOWER_TROOP_NAMES.values())
S90_TOWER_U32_GIDS: dict[int, tuple[str, str]] = {35000000: ('king', 'KingTower'), 35000001: ('princess', 'PrincessTower'), 1485117103: ('princess', 'Cannoneer'), 2545895475: ('princess', 'DaggerDuchess'), 3191249505: ('princess', 'ChefTower')}
S90_FORM_TO_BASE: dict[int, int] = {13000000: 26000000, 13000001: 26000001, 13000003: 26000003, 13000004: 26000004, 13000007: 26000007, 13000008: 26000008, 13000010: 26000010, 13000011: 26000011, 13000012: 26000012, 13000013: 26000013, 13000014: 26000014, 13000015: 26000015, 13000017: 26000017, 13000022: 26000022, 13000024: 26000024, 13000026: 26000026, 13000030: 26000030, 13000035: 26000035, 13000036: 26000036, 13000037: 26000037, 13000040: 26000040, 13000043: 26000043, 13000044: 26000044, 13000045: 26000045, 13000047: 26000047, 13000049: 26000049, 13000050: 26000050, 13000055: 26000055, 13000056: 26000056, 13000058: 26000058, 13000059: 26000059, 13000060: 26000060, 13000063: 26000063, 13000064: 26000064, 13000069: 26000072, 13000075: 26000085, 13000081: 28000004, 13000083: 28000006, 13000085: 28000008, 13000094: 28000017, 13000096: 27000000, 13000098: 27000002, 13000102: 27000006, 13000106: 27000010, 13000107: 27000012, 13000108: 27000013, 203000000: 26000000, 203000002: 26000002, 203000003: 26000003, 203000006: 26000006, 203000011: 26000011, 203000014: 26000014, 203000017: 26000017, 203000018: 26000018, 203000023: 26000023, 203000027: 26000027, 203000034: 26000034, 203000038: 26000038, 203000039: 26000039, 203000042: 26000042, 203000062: 26000062, 203000076: 26000102, 203000088: 27000009, 203000107: 28000015}
S90_HIDE_HEALTHBAR = frozenset({'MergeMaiden_Normal', 'MergeMaiden_Mounted', 'RageBarbarianEvoGhost', 'DarkPrince_Small', 'Furnace_EV1', 'Furnace_rework_EV1', 'TombstoneHero', 'SkeletonArmy_EV1_General', 'SkeletonArmy_EV1_General_Base', 'SkeletonArmy_EV1_Soldier', 'SkeletonArmy_EV1_Spectral'})
S90_NEVER_SHOW_BAR = frozenset({'RageBarbarianEvoGhost', 'SkeletonArmy_EV1_Spectral', 'GoblinHero_Flag_Building', 'TombstoneHero_broken_visual_dummy', 'TombstoneHero_visual_dummy'})
S90_EXTRA_PROJECTILES = frozenset({'AngryBarbarian_EV1_RangedProjectile', 'ArcherQueen_EV1_Arrow', 'ArcherQueen_EV1_Ranger_Arrow', 'Archer_EV1_Arrow', 'Archer_EV1_ArrowDoubleDamage', 'AxeMan_EV1_Projectile_Normal', 'AxeMan_EV1_Projectile_Strong1', 'AxeMan_EV1_Projectile_Strong2', 'BabyDragon_evo_projectile', 'BabyGoblin_Projectile', 'BalloonHero_Skeletrooper_Projectile', 'BalloonHero_Targeted_Skeletrooper_Projectile', 'BarbLogHeroProjectile', 'BarbLogHeroProjectileReRolling', 'BarbLogHeroProjectileRolling', 'BlowdartGoblinEvoProjectile', 'BlowdartGoblinEvoProjectile_Special', 'BombSkeletonProjectile_2_EV1', 'BombSkeletonProjectile_EV1', 'BombTower_BetterAimProjectile', 'BowlerHeroProjectile', 'BowlerHero_SiegeProjectile', 'BowlerHero_SiegeProjectile_CloseRange', 'Cannon_EV1_barrage_projectile', 'CannoneerProjectile', 'CannoneerProjectile_AoE', 'ChefTower_pancake_projectile', 'ChefTower_spatula_projectile', 'DarkPrinceHero_Mount_Spawn_Damage', 'EV1_Witch_Projectile', 'EliteArcherHero_Ability_Power_Shot_Projectile_Middle', 'EliteArcherHero_Ability_Triple_Shot_Projectile', 'EliteArcherHero_arrow_projectile', 'Furnace_EV1_Spawn_Spirit_Projectile', 'Furnace_Evolution_Projectile', 'Furnace_Rework_LongRange_Projectile', 'Furnace_Rework_Projectile', 'GiantBuffProjectile', 'GiantBuffProjectile_1', 'GiantBuffProjectile_2', 'GiantBuffProjectile_3', 'Gift_Delivery_Projectile', 'GoblinBarrelSpell_EV1', 'GoblinBarrelSpell_EV1_Decoy', 'GoblinDemolisherDeathProjectile', 'GoblinDemolisherDeathProjectile_1', 'GoblinDemolisherDeathProjectile_2', 'GoblinDemolisherProjectile', 'GoblinDemolisherProjectile_1', 'GoblinMachineRocketProjectile', 'GoblinQueenProjectile', 'GoblinQueenSecondaryTowerProjectile', 'GoblinRocketSpell', 'HealSpiritProjectile_1', 'HealSpiritProjectile_2', 'HealSpiritProjectile_L', 'Hunter_EV1_bear_trap_projectile', 'Hunter_EV1_shotgun_projectile', 'IceSpiritsProjectile_EV1', 'IceWizardHeroProjectile', 'LittlePrinceProjectile', 'MegaKnight_EV1_appear', 'MegaMinionHeroProjectile', 'MegaMinionSpit_DoubleDamage', 'MergeMaidenProjectile_Mounted', 'MinionGiant_Projectile', 'MinionHorde_EV1_spit', 'MusketeerTurret_KnockBack', 'MusketeerTurret_Projectile', 'Musketeer_EV1_normal_projectile', 'Musketeer_EV1_snipe_projectile', 'Princess_EV1_FreezeProjectile', 'Princess_EV1_FreezeProjectileDeco', 'Princess_EV1_Projectile', 'Princess_EV1_ProjectileDeco', 'SnowballSpell_EV1', 'SnowballSpell_EV1_Rolling', 'SnowballSpell_EV1_Rolling_after_first_capture', 'SpearGoblinGiantProjectile', 'SpearGoblinGiant_Sparkies_ZapMachineProjectile', 'ThreeMusketeer_Rework_Projectile', 'TowerKnifeThrowerProjectile', 'VineSpellBottle', 'WallbreakerBarrelExplosion_EV1', 'WallbreakerMiniProjectile', 'WallbreakerProjectile_EV1', 'WizardHeroAbilityProjectile', 'Wizard_EV1_Projectile', 'Wizard_hero_ground_projectile', 'buffed_bola', 'electro_dragon_ev1_lightning_1', 'electro_dragon_ev1_lightning_1_continued', 'electro_dragon_ev1_lightning_2', 'prj_goblinstein_doctor'})
EXCLUDED_PRIMARY_CARRIERS = frozenset({'BarbLogBarbarianHero', 'TombstoneHero_Monster_Passive', 'GoblinHero_Flag_Building'})
CARD_PRIMARY_EXTRAS: dict[str, tuple[str, ...]] = {'BarbarianKing': ('BarbarianKing',), 'ArcherQueen': ('ArcherQueen', 'ArcherQueen_EV1', 'ArcherQueen_EV1_Ranger'), 'MergeMaiden': ('MergeMaiden_Mounted', 'MergeMaiden_Normal'), 'Goblins': ('Goblin_Stab', 'GoblinHero'), 'Miner': ('Miner', 'MinerDig'), 'GoblinDrill': ('GoblinDrill', 'GoblinDrillDig', 'GoblinDrill_EV1', 'GoblinDrill_EV1_Dig', 'GoblinDrillDig_EV1'), 'FirespiritHut': ('Furnace_rework', 'Furnace_rework_EV1', 'FirespiritHut', 'FirespiritHut_EV1', 'Furnace_EV1'), 'Rage': ('RageBottle', 'Rage'), 'Log': ('LogProjectile', 'LogProjectileRolling'), 'BarbLog': ('BarbLogProjectile', 'BarbLogProjectileRolling', 'BarbLogHeroProjectile', 'BarbLogHeroProjectileRolling'), 'RoyalDelivery': ('RoyalDeliveryArea', 'RoyalDeliveryProjectile', 'RoyalDelivery'), 'GoblinCurse': ('GoblinCurse', 'GoblinCurseBase'), 'Vines': ('Vines_AeO', 'VineSpellBottle'), 'GoblinBarrel': ('GoblinBarrelSpell', 'GoblinBarrelSpell_EV1', 'GoblinBarrelSpell_EV1_Decoy'), 'Snowball': ('SnowballSpell', 'SnowballSpell_EV1', 'SnowballSpell_EV1_Rolling'), 'Zap': ('Zap', 'Zap_EV1'), 'Graveyard': ('Graveyard', 'Graveyard_rework'), 'SkeletonArmy': ('Skeleton', 'SkeletonArmy_EV1_Soldier', 'SkeletonArmy_EV1_General', 'SkeletonArmy_EV1_Spectral'), 'Giant': ('Giant', 'Giant_EV1', 'GiantHero'), 'IceWizard': ('IceWizard', 'IceWizardHero', 'IceWizardColdHero'), 'ThreeMusketeers': ('ThreeMusketeer_Rework_Character_1', 'ThreeMusketeer_Rework_Character_2', 'ThreeMusketeer_Rework_Character_3'), 'ElectroWizard': ('ElectroWizard', 'ElectroWizardHero'), 'AngryBarbarians': ('AngryBarbarian', 'AngryBarbarian_EV1', 'AngryBarbarian_EV1_2'), 'Tombstone': ('Tombstone', 'TombstoneHero')}
(KIND_CHAR, KIND_TOWER, KIND_PROJ, KIND_AREA) = (1, 2, 3, 4)
(PLAY_TROOP, PLAY_AREA, PLAY_LAUNCHED, PLAY_THROWN, PLAY_TUNNEL) = (1, 2, 3, 4, 5)
(PF_CARD, PF_POINT, PF_MIRROR, PF_DIAMOND) = (1, 2, 4, 8)
(AB_ABSENT, AB_READY, AB_DEPLOYING, AB_NO_CHARGES, AB_COOLDOWN, AB_NO_ELIXIR, AB_CASTING) = (1, 2, 3, 6, 8, 9, 10)
VALID_AB_BUTTON_STATES = frozenset({AB_ABSENT, AB_READY, AB_DEPLOYING, AB_NO_CHARGES, AB_COOLDOWN, AB_NO_ELIXIR, AB_CASTING})
MIRROR_ID = 28000006
THROWN_CARDS = {'Log', 'BarbLog', 'RoyalDelivery', 'Tornado'}
TUNNEL_CARDS = {'Miner', 'GoblinDrill'}
COLLECTOR_UNIT = 'ElixirCollector'
GOLEM_PIECE_GIFT = {'ElixirGolem1': 1.0, 'ElixirGolem2': 0.5, 'ElixirGolem4': 0.5}
_TABLES: dict | None = None

def _tables() -> dict:
    global _TABLES
    if _TABLES is not None:
        return _TABLES
    t: dict[str, Any] = {'cost': {}, 'name': {}, 'play_kind': {}, 'evo_form': {}, 'evo_need': {}, 'hero_form': {}, 'hero_carrier': {}, 'champ_unit': {}, 'hit_ms': {}, 'range_u': {}, 'range_by_unit': {}, 'hide_bar': set(), 'buff': {}, 'buff_by_name': {}, 'place_spec': {}, 'primary': {}, 'proj_names': set(S90_EXTRA_PROJECTILES), 'area_names': set(), 'collect_ms': 15000}
    try:
        specs = json.loads(gzip.open(DATA / 'card_specs.json.gz', 'rb').read())['specs']
    except Exception:
        specs = []
    try:
        proj_reg = (json.loads(gzip.open(DATA / 'projectiles.json.gz', 'rb').read()).get('global_id_registry') or {}).get('projectile_entries') or {}
        t['proj_names'].update((str(k) for k in proj_reg.keys()))
    except Exception:
        pass
    for c in specs:
        (cid, name, a) = (int(c['card_id']), c['name'], c.get('attributes') or {})
        t['name'][cid] = name
        kind_eff = 'troop' if name in REWORKED_TROOP else str(c.get('kind') or 'troop')
        sad = bool(a.get('SpellAsDeploy'))
        is_bld = kind_eff == 'building' and (not sad or name == 'GoblinDrill')
        fp = _bld_footprint(name) if is_bld else 1
        t['place_spec'][name] = (bool(a.get('CanDeployOnEnemySide')), bool(a.get('CanPlaceOnBuildings')), bool(a.get('CanPlaceOnWater')), bool(a.get('FullLaneDeploy')), int(a.get('DeployWTileMargin') or 0), fp, is_bld)
        if c.get('elixir_cost') is not None:
            t['cost'][cid] = float(c['elixir_cost'])
        if c.get('hit_speed_ms'):
            t['hit_ms'][cid] = int(c['hit_speed_ms'])
        forms = [str(f) for f in c.get('summoned_forms') or () if f]
        summons_unit = bool(c.get('kind') != 'spell' or a.get('SummonCharacter') or forms or (a.get('TypeOfSpell') == 'Troop'))
        if name in TUNNEL_CARDS:
            t['play_kind'][cid] = PLAY_TUNNEL
        elif summons_unit:
            t['play_kind'][cid] = PLAY_TROOP
        elif sad or name in THROWN_CARDS:
            t['play_kind'][cid] = PLAY_THROWN
        elif a.get('Projectile'):
            t['play_kind'][cid] = PLAY_LAUNCHED
        else:
            t['play_kind'][cid] = PLAY_AREA
        if a.get('Projectile'):
            t['proj_names'].add(str(a['Projectile']))
        if a.get('AreaEffectObject'):
            t['area_names'].add(str(a['AreaEffectObject']))
        prim: set[str] = set(forms)
        for pk_key in ('SummonCharacter', 'SummonCharacterSecond', 'Projectile', 'AreaEffectObject'):
            if a.get(pk_key):
                prim.add(str(a[pk_key]))
        for u_nm in a.get('SummonCharactersList') or ():
            if u_nm:
                prim.add(str(u_nm))
        if not prim and c.get('kind') in ('troop', 'building'):
            prim.add(name)
        if name in CARD_PRIMARY_EXTRAS:
            prim.update(CARD_PRIMARY_EXTRAS[name])
        if c.get('range_tiles') is not None:
            try:
                ru = float(c['range_tiles']) * 1000.0
                if ru > 0:
                    t['range_u'][cid] = ru
                    for u_nm in prim:
                        t['range_by_unit'].setdefault(u_nm, ru)
            except (TypeError, ValueError):
                pass
        evo = c.get('evolution') or {}
        if evo.get('evolution_form_id'):
            t['evo_form'][cid] = evo['evolution_form_id']
            t['evo_need'][cid] = int(evo.get('cycle_required') or 1)
            prim.add(str(evo['evolution_form_id']))
            reu = a.get('resolved_evolution_unit') or {}
            if reu.get('name'):
                prim.add(str(reu['name']))
            if reu.get('HideHealthbar'):
                t['hide_bar'].add(evo['evolution_form_id'])
        hf = a.get('resolved_hero_form') or {}
        if hf.get('form_id'):
            t['hero_form'][cid] = hf['form_id']
            t['hero_carrier'][cid] = hf.get('ability_carrier')
            carrier = hf.get('ability_carrier')
            if carrier and carrier not in EXCLUDED_PRIMARY_CARRIERS and (c.get('kind') != 'spell'):
                prim.add(str(carrier))
            if (hf.get('ability_carrier_definition') or {}).get('HideHealthbar'):
                t['hide_bar'].add(carrier)
        elif c.get('ability_ids'):
            champ_u = a.get('SummonCharacter') or (forms[0] if forms else name)
            if champ_u:
                t['champ_unit'][cid] = str(champ_u)
        t['primary'][cid] = prim
        for f in a.get('resolved_summoned_forms') or ():
            d = f.get('definition') or {}
            if d.get('HideHealthbar'):
                t['hide_bar'].add(f.get('name'))
            if f.get('name') == COLLECTOR_UNIT and d.get('ManaGenerateTimeMs'):
                t['collect_ms'] = int(d['ManaGenerateTimeMs'])
    try:
        effects = json.loads(gzip.open(DATA / 'effects.json.gz', 'rb').read())['effects']
    except Exception:
        effects = []
    for ef in effects:
        ev = ef.get('mechanic_evidence') or {}
        vals: dict[str, int] = {}
        for lst in ev.values():
            for s in lst:
                m = re.match('BUFF\\.resolved_record\\.(SpeedMultiplier|HitSpeedMultiplier)=(-?\\d+)', s)
                if m:
                    vals[m.group(1)] = int(m.group(2))
        lock = 'incapacitate' in ev or 'stun' in ev or 'freeze' in ev or ('movement_lock' in ev) or ('attack_lock' in ev)
        b_info = {'name': ef['effect_name'], 'speed': vals.get('SpeedMultiplier', 0), 'hit': vals.get('HitSpeedMultiplier', 0), 'lock': lock, 'slow': 'slow' in ev, 'clone': 'clone' in ev, 'no_move': 'movement_lock' in ev or 'incapacitate' in ev, 'no_attack': 'attack_lock' in ev or 'incapacitate' in ev, 'invisible': 'invisible' in ev or 'invisibility' in ev or 'cloak' in ev}
        t['buff'][int(ef['buff_global_id'])] = b_info
        t['buff_by_name'][str(ef['effect_name'])] = b_info
    for (bname, (spd, hit, lock, slow, clone, no_move, no_atk, invis)) in S90_EXTRA_BUFFS.items():
        b_info = {'name': bname, 'speed': spd, 'hit': hit, 'lock': lock, 'slow': slow, 'clone': clone, 'no_move': no_move, 'no_attack': no_atk, 'invisible': invis}
        t['buff'].setdefault(_fnv1a32('Buff' + bname), b_info)
        t['buff_by_name'].setdefault(bname, b_info)
    t['hide_bar'].update(S90_HIDE_HEALTHBAR)
    t['hide_bar'].discard(None)
    t['no_bar'] = set(S90_NEVER_SHOW_BAR)
    t['name'].setdefault(26000108, 'BarbarianKing')
    t['cost'].setdefault(26000108, 7.0)
    t['hit_ms'].setdefault(26000108, 1400)
    t['play_kind'].setdefault(26000108, PLAY_TROOP)
    t['place_spec'].setdefault('BarbarianKing', (False, False, False, False, 0, 1, False))
    t['primary'].setdefault(26000108, set(CARD_PRIMARY_EXTRAS['BarbarianKing']))
    t['champ_unit'].setdefault(26000108, 'BarbarianKing')
    t['range_u'].setdefault(26000108, 1600.0)
    t['range_by_unit'].setdefault('BarbarianKing', 1600.0)
    t['hide_bar'].add('BarbarianKing')
    t['evo_form'].setdefault(26000072, 'ArcherQueen_EV1')
    t['evo_need'].setdefault(26000072, 1)
    t['primary'].setdefault(26000072, set()).update(CARD_PRIMARY_EXTRAS['ArcherQueen'])
    t['hide_bar'].add('ArcherQueen_EV1')
    t['range_by_unit'].setdefault('MergeMaiden_Mounted', 5500.0)
    t['range_by_unit'].setdefault('MergeMaiden_Normal', 1200.0)
    t['area_names'].difference_update(t['proj_names'])
    _TABLES = t
    return t

def _build_arena_static_masks() -> tuple[np.ndarray, np.ndarray]:
    water = np.zeros((ROWS, COLS), dtype=bool)
    not_place = np.zeros((ROWS, COLS), dtype=bool)
    for r in (15, 16):
        for c in range(COLS):
            if c not in (3, 14):
                water[r, c] = True
    for r in (0, 31):
        for c in range(COLS):
            if c < 6 or c >= 12:
                not_place[r, c] = True
    for r in (1, 2, 3, 4, 27, 28, 29, 30):
        for c in (7, 8, 9, 10):
            not_place[r, c] = True
    for r in (14, 17):
        not_place[r, 0] = True
        not_place[r, 17] = True
    return (water, not_place)
(_WATER_MASK, _NP_MASK) = _build_arena_static_masks()
_TOWER_GEOM = {(0, 0): (9000, 3000, 2, 18, 16), (0, 1): (3500, 6500, 3, 11, 21), (0, 2): (14500, 6500, 3, 11, 21), (1, 0): (9000, 29000, 2, 18, 16), (1, 1): (3500, 25500, 3, 11, 21), (1, 2): (14500, 25500, 3, 11, 21)}
_PLACE_MASK_CACHE: dict[tuple, np.ndarray] = {}

def _c_div(a: int, b: int) -> int:
    return int(a / b)

def _mark_box(grid: np.ndarray, x: int, y: int, w: int, h: int) -> None:
    if w <= 0 or h <= 0:
        return
    r0 = max(0, _c_div(y - 500 * h, 1000))
    r1 = min(ROWS, _c_div(y + 500 * h, 1000))
    c0 = max(0, _c_div(x - 500 * w, 1000))
    c1 = min(COLS, _c_div(x + 500 * w, 1000))
    if r0 < r1 and c0 < c1:
        grid[r0:r1, c0:c1] = False

def _crforge_place_mask(spec: tuple[bool, bool, bool, bool, int, int, bool], tower_state: int, seat: int, extra_buildings: tuple[tuple[int, int, int], ...]=()) -> np.ndarray:
    (enemy_ok, on_buildings, on_water, full_lane, margin, fp, is_building) = spec
    use_blds = () if on_buildings else extra_buildings
    cache_key = (spec, tower_state, seat) if not use_blds else None
    if cache_key is not None and cache_key in _PLACE_MASK_CACHE:
        return _PLACE_MASK_CACHE[cache_key]
    alive = {(0, 0): True, (1, 0): True, (1, 1): not bool(tower_state & 1), (1, 2): not bool(tower_state & 2), (0, 1): not bool(tower_state & 4), (0, 2): not bool(tower_state & 8)}
    grid = np.ones((ROWS, COLS), dtype=bool)
    for ((side, slot), (tx, ty, tfp, ndw, ndh)) in _TOWER_GEOM.items():
        if not alive[side, slot]:
            continue
        enemy = side == 1
        if on_buildings:
            if enemy and (not enemy_ok):
                _mark_box(grid, tx, ty, ndw, ndh)
        elif enemy and (not enemy_ok):
            _mark_box(grid, tx, ty, ndw, ndh)
        else:
            _mark_box(grid, tx, ty, tfp, tfp)
    for (bx, by, bfp) in use_blds:
        _mark_box(grid, bx, by, bfp, bfp)
    if full_lane:
        whole = grid.all(axis=1)
        grid[~whole, :] = False
    ok = grid
    if not on_water:
        ok = ok & ~_WATER_MASK
    if not on_buildings:
        ok = ok & ~_NP_MASK
    if not is_building or fp <= 1:
        lands = ok.copy()
        if margin > 0:
            lands[:, :margin] = False
            lands[:, COLS - margin:] = False
        flat = lands.reshape(-1)
    else:
        lands = np.zeros((ROWS, COLS), dtype=bool)
        half = 500 * fp
        even = fp & 1 == 0
        r_shift = 1 if even and seat == 1 else 0
        c_shift = 1 if even and seat == 0 else 0
        for r in range(ROWS):
            sy = (r + r_shift) * 1000 if even else r * 1000 + 500
            if sy - half < -999:
                continue
            (ylo, yhi) = (_c_div(sy - half, 1000), _c_div(sy + half, 1000))
            if ylo < 0 or yhi > ROWS or ylo >= yhi:
                continue
            for c in range(COLS):
                sx = (c + c_shift) * 1000 if even else c * 1000 + 500
                (xlo, xhi) = (_c_div(sx - half, 1000), _c_div(sx + half, 1000))
                if xlo < margin or xhi > COLS - margin or xlo >= xhi:
                    continue
                if ok[ylo:yhi, xlo:xhi].all():
                    lands[r, c] = True
        flat = lands.reshape(-1)
    if cache_key is not None:
        _PLACE_MASK_CACHE[cache_key] = flat
    return flat

@dataclass
class GolemSmashLoaded:
    sess: Any
    metadata: dict
    names: list[str]
    buff_names: list[str]
    deck: list[str]
    deck_slots: list[int]
    checkpoint_sha256: str
    device: str = 'cpu'
    level: int = LEVEL
    is_golemsmash: bool = True

def is_golemsmash_checkpoint(path: str | Path) -> bool:
    p = Path(path)
    return p.suffix.lower() == '.onnx' and p.is_file()

def load_golemsmash(path: str | Path=DEFAULT_MODEL, device: str='cpu') -> GolemSmashLoaded:
    import onnxruntime as ort
    p = Path(path)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    so = ort.SessionOptions()
    so.intra_op_num_threads = cpu_threads.count()
    so.inter_op_num_threads = 1
    so.add_session_config_entry("session.intra_op.allow_spinning", "0")
    sess = ort.InferenceSession(str(p), sess_options=so, providers=['CPUExecutionProvider'])
    import onnx_card
    sess = onnx_card.faster(p.name, sess, p, so.intra_op_num_threads)      # the graphics card instead, only when asked for and faster
    meta = sess.get_modelmeta().custom_metadata_map
    md = json.loads(meta['crforge.metadata'])
    sc = md['schema']
    if (sc['version'], sc['seat_ints'], sc['actions']) != (4, SEAT_INTS, N_ACTIONS):
        raise ValueError(f"unsupported crforge schema: {sc['version']} {sc['seat_ints']} {sc['actions']}")
    lvl = int(meta.get('crforge.level') or LEVEL)
    return GolemSmashLoaded(sess=sess, metadata=md, names=list(md['vocabulary']['names']), buff_names=list(md['vocabulary']['buff_names']), deck=(meta.get('crforge.deck') or '').split(','), deck_slots=[int(x) for x in (meta.get('crforge.deck_slots') or '').split(',') if x != ''], checkpoint_sha256=sha, device=device, level=lvl)

def _xy(pos: Any) -> tuple[float, float]:
    if pos is None:
        return (0.0, 0.0)
    if hasattr(pos, 'x'):
        return (float(pos.x), float(pos.y))
    return (float(pos[0]), float(pos[1]))

def _val(x: Any) -> str:
    return str(getattr(x, 'value', x) or '').lower()

def _slot_flags(param: Any) -> int:
    v = int(param) if isinstance(param, int) else 0
    return v & 3 | (2 if v & 1048576 else 0) | (1 if v & 524288 else 0)

def _king_max_hp(level: int) -> int:
    steps = max(0, int(level) - 1)
    mult = 100
    for step in range(steps):
        pct = 100 + (10 if step >= 8 else 7)
        mult = pct * mult // 100
    return 2400 * mult // 100

def _tower_mult(level: int) -> int:
    steps = max(0, int(level) - 1)
    mult = 100
    for step in range(steps):
        pct = 100 + (10 if step >= 8 else 8)
        mult = pct * mult // 100
    return mult

def _card_mult(level: int) -> int:
    steps = max(0, int(level) - 1)
    mult = 100
    for _ in range(steps):
        mult = 110 * mult // 100
    return mult

def _infer_king_level(king_max_hp: int) -> int | None:
    (best_lvl, best_diff) = (None, 25)
    for lvl in range(1, 20):
        diff = abs(_king_max_hp(lvl) - int(king_max_hp))
        if diff < best_diff:
            (best_lvl, best_diff) = (lvl, diff)
    return best_lvl

def _scale_hp(val: int, scale: float) -> int:
    if val <= 0 or scale == 1.0:
        return int(val)
    return max(1, int(round(val * scale)))

def with_public_fields(raw, rich):
    if not rich or raw.get('tick') is None or raw['tick'] != rich.get('tick'):
        return raw
    extra = {(o['nativeObjectId'], o['owner']): o for o in rich.get('objects') or () if isinstance(o, dict) and o.get('nativeObjectId') and (o.get('owner') is not None)}
    result = []
    for o in raw.get('objects') or ():
        if not isinstance(o, dict):
            result.append(o)
            continue
        e = extra.get((o.get('nativeObjectId'), o.get('owner')), {})
        item = dict(o)
        for key in ('deploying', 'deployRemainingMs', 'deployTimeMs'):
            if e.get(key) is not None and item.get(key) is None:
                item[key] = e[key]
        if isinstance(e.get('zone'), dict):
            zone = dict(o.get('zone') or {})
            for key in ('radius', 'lifetimeMs'):
                if e['zone'].get(key) is not None:
                    zone.setdefault(key, e['zone'][key])
            if zone:
                item['zone'] = zone
        result.append(item)
    return {**raw, 'objects': result}

class GolemSmashSession:
    decision_ticks = DECISION_TICKS

    def __init__(self, loaded: GolemSmashLoaded, owner: int, temperature: float=0.25, sample: bool=True, lag_ticks: float | None=None, spell_tile_mode: str | None=None, auto_hp_scale: bool | None=None, section_clock: bool | None=None, spend_guard: bool | None=None, ability_hold: bool | None=None) -> None:
        import name_maps
        from cr_ai.env import masks as M_cr
        from cr_ai.env import tables as T_cr
        self.L = loaded
        self.owner = int(owner)
        self.temperature = float(temperature)
        self.sample = bool(sample)
        if lag_ticks is None:
            default_lag = DEFAULT_LAG_TICKS_ADB if os.environ.get('LIGHT_FAST_TAP') == '0' else DEFAULT_LAG_TICKS
            try:
                lag_ticks = float(os.environ.get('GOLEMSMASH_LAG_TICKS', str(default_lag)))
            except ValueError:
                lag_ticks = default_lag
        self.lag_ticks = max(0.0, float(lag_ticks))
        mode = (spell_tile_mode if spell_tile_mode is not None else os.environ.get('GOLEMSMASH_SPELL_TILE_MODE', DEFAULT_SPELL_TILE_MODE)).strip().lower()
        self.spell_tile_mode = mode if mode in ('sample', 'local_argmax', 'argmax') else DEFAULT_SPELL_TILE_MODE

        def _env_bool(arg: bool | None, env_keys: str | tuple[str, ...], default: bool) -> bool:
            if arg is not None:
                return bool(arg)
            keys = (env_keys,) if isinstance(env_keys, str) else env_keys
            for key in keys:
                raw = os.environ.get(key)
                if raw is not None:
                    return raw.strip().lower() not in ('0', 'false', 'no', 'off')
            return default
        self.auto_hp_scale = _env_bool(auto_hp_scale, 'GOLEMSMASH_AUTO_HP_SCALE', DEFAULT_AUTO_HP_SCALE)
        self.section_clock = _env_bool(section_clock, ('GOLEMSMASH_SECTION_CLOCK', 'LIGHT_GS_SECTION_CLOCK'), DEFAULT_SECTION_CLOCK)
        self.spend_guard = _env_bool(spend_guard, ('GOLEMSMASH_SPEND_GUARD', 'LIGHT_GS_SPEND_GUARD'), DEFAULT_SPEND_GUARD)
        self.ability_hold = _env_bool(ability_hold, 'GOLEMSMASH_ABILITY_HOLD', DEFAULT_ABILITY_HOLD)
        self.instant_spell_cmd_fallback = _env_bool(None, 'GOLEMSMASH_INSTANT_SPELL_CMD_FALLBACK', DEFAULT_INSTANT_SPELL_CMD_FALLBACK)
        self.enable_micro_v2 = _env_bool(None, ('LIGHT_GS_MICRO_V2', 'GOLEMSMASH_MICRO_V2'), DEFAULT_MICRO_V2)
        self.micro_v2_bandit = _env_bool(None, ('LIGHT_GS_MICRO_V2_BANDIT', 'GOLEMSMASH_MICRO_V2_BANDIT'), DEFAULT_MICRO_V2_BANDIT)
        self.micro_v2_initiate_core = _env_bool(None, ('LIGHT_GS_MICRO_V2_INITIATE_CORE', 'GOLEMSMASH_MICRO_V2_INITIATE_CORE'), DEFAULT_MICRO_V2_INITIATE_CORE)
        self.micro_v2_initiate_bandit = _env_bool(None, ('LIGHT_GS_MICRO_V2_INITIATE_BANDIT', 'GOLEMSMASH_MICRO_V2_INITIATE_BANDIT'), DEFAULT_MICRO_V2_INITIATE_BANDIT)
        raw_df = os.environ.get('LIGHT_GS_DONT_FREEZE_STEPS')
        if raw_df is None:
            raw_df = os.environ.get('GOLEMSMASH_DONT_FREEZE_STEPS')
        try:
            self.dont_freeze_steps = max(0, int(raw_df)) if raw_df is not None else int(DEFAULT_DONT_FREEZE_STEPS)
        except ValueError:
            self.dont_freeze_steps = int(DEFAULT_DONT_FREEZE_STEPS)
        self.dont_freeze_elixir = float(DEFAULT_DONT_FREEZE_ELIXIR)
        self.dont_freeze_prob = float(DEFAULT_DONT_FREEZE_PROB)
        raw_beat = os.environ.get('LIGHT_GS_BEAT_TICKS')
        if raw_beat is None:
            raw_beat = os.environ.get('GOLEMSMASH_BEAT_TICKS')
        try:
            beat_val = int(raw_beat) if raw_beat is not None else int(DEFAULT_BEAT_TICKS)
        except ValueError:
            beat_val = int(DEFAULT_BEAT_TICKS)
        self.decision_ticks = max(1, min(DECISION_TICKS, beat_val))
        self._golem_vid = loaded.names.index('Golem') if 'Golem' in loaded.names else -1
        self._micro_v2 = None
        self._micro_v2_base = None
        self._micro_v2_stats = None
        if self.enable_micro_v2:
            try:
                from golemsmash_micro_v2 import MicroRefinerV2, MicroRefinerV2Cfg, MicroRefinerV2Stats
                from pig_answers import PigAnswers
                default_mlat = 3.0 if os.environ.get('LIGHT_FAST_TAP') == '0' else 2.0
                try:
                    mlat = float(os.environ.get('GOLEMSMASH_MICRO_LATENCY_TICKS', str(default_mlat)))
                except ValueError:
                    mlat = default_mlat
                y_lat = max(0.0, float(mlat) - float(self.lag_ticks))
                base_ref = MicroRefinerV2(loaded.names, MicroRefinerV2Cfg(enable_bomber_bandit=bool(self.micro_v2_bandit), enable_bomber_bandit_king=True, initiate_mp_hogs=bool(self.micro_v2_initiate_core), initiate_bomber_sb=bool(self.micro_v2_initiate_core), initiate_fb_aq=bool(self.micro_v2_initiate_core), initiate_bomber_bandit=bool(self.micro_v2_bandit and self.micro_v2_initiate_bandit), extra_latency_y_ticks=y_lat, extra_latency_hog_age_ticks=max(0.0, float(mlat))))
                self._micro_v2_base = base_ref
                self._micro_v2 = PigAnswers(base_ref, loaded.names, order=('MiniPekka', 'Bomber'), latency=int(round(max(0.0, float(mlat)))), start=False)
                self._micro_v2_stats = MicroRefinerV2Stats()
            except Exception as _exc:
                print(f'[GolemSmash] micro_v2 init failed (falling back to pure neural): {_exc}', flush=True)
        adb_mode = os.environ.get('LIGHT_FAST_TAP') == '0'
        self._guard_orphan_ticks = SPEND_GUARD_ORPHAN_TICKS_ADB if adb_mode else SPEND_GUARD_ORPHAN_TICKS
        self._guard_pending_max_ticks = SPEND_GUARD_PENDING_MAX_TICKS_ADB if adb_mode else SPEND_GUARD_PENDING_MAX_TICKS
        self._track_actions = os.environ.get('GS_OBSERVE_ONLY', '0').strip().lower() not in ('1', 'true', 'yes', 'on')
        self._target_king_hp = _king_max_hp(loaded.level)
        self._hp_scale = 1.0
        self._hp_scale_king = 1.0
        self._hp_scale_princess = 1.0
        self.rng = np.random.default_rng()
        self.vocab = {n: i for (i, n) in enumerate(loaded.names)}
        self.buff_vocab = {n: i for (i, n) in enumerate(loaded.buff_names)}
        self.nm = name_maps
        (self.place_flat, self.card_cls) = M_cr.all_masks()
        self._cr_card_id = T_cr.card_id
        self.T = _tables()
        self._form_unit_card: dict[str, int] | None = None
        self.card_costs = self.T['cost']
        self._name_to_cid: dict[str, int] = {nm: cid for (cid, nm) in self.T['name'].items()}
        self.raw: dict | None = None
        self.rich: dict | None = None
        self.blocked_cells: tuple = ()
        self.dump_path: Path | None = None
        self._reset()

    def _reset(self) -> None:
        if getattr(self, '_micro_v2', None) is not None:
            self._micro_v2.reset_episode()
        self._df_tw_hist: deque[int] = deque(maxlen=5)
        self._df_streak: int = 0
        self._df_last_cid: int = -1
        self._df_triggers: int = 0
        self._last_df_fired: bool = False
        self._last_micro_v2_changed: bool = False
        self._last_neural_act: int = 0
        self.seat_ids: dict[Any, int] = {}
        self.prev_pos: dict[Any, tuple[int, int, int]] = {}
        self._pos_hist: dict[Any, deque[tuple[int, int, int]]] = {}
        self.enemy_seen: list[int] = []
        self.enemy_seen_card: list[int] = []
        self.enemy_evo: dict[int, dict] = {}
        self.enemy_plays: list[dict] = []
        self.enemy_play_total = 0
        self.enemy_seen_eids: set[int] = set()
        self.enemy_elixir = 5.0
        self._enemy_elixir_tick: int | None = None
        self.collectors: dict[int, int] = {}
        self.own_golem_pieces: dict[int, str] = {}
        self.damaged: set[int] = set()
        self.king_awake: set[int] = set()
        self._tower_max_hp: dict[tuple[int, int], int] = {}
        self._tower_ever_seen: set[tuple[int, int]] = set()
        self._tesla_idle_since: dict[int, int] = {}
        self._tunnel_active: set[int] = set()
        self._tunnel_surfaced: set[int] = set()
        self._slot_ab_src: list[int | None] = [None, None]
        self.unknown_names: dict[str, int] = {}
        self.play_by_oid: dict[Any, dict] = {}
        self.skipped_enemy: dict[str, int] = {}
        self.evo_source = 'none'
        self.own_evo: dict[int, dict] = {}
        self.rich = None
        self.blocked_cells = ()
        self.hand_slots_prev: dict[int, tuple] = {}
        self.last_shield: dict[int, float] = {}
        self.hand_prev: list[Any] = [None] * 4
        self.last_refill_tick = -10000
        self._last_pend_exec: dict[int, int] = {}
        self.last_tick: int | None = None
        self._first_obs_tick: int | None = None
        self.steps = 0
        self.last_play_tick = -999
        self._last_played_card_name: str | None = None
        self._enemy_phoenix_eggs: dict[int, tuple[int, int, int]] = {}
        self._recent_phoenix_eggs: list[tuple[int, int, int]] = []
        self._last_evo_skel_alive_tick: int = -999
        self._enemy_cmd_done: set[tuple[int, int]] = set()
        self._cmds_in_flight: dict[tuple[Any, int, int], Any] = {}
        self._enemy_tunnel_play: dict[int, dict[str, Any]] = {}
        self._enemy_play_events: list[list[Any]] = []
        self._pending_abilities: dict[int, dict[str, Any]] = {}
        self._last_ab_charges: dict[int, int] = {}
        self._last_ab_src_charges: dict[int, int] = {}
        self._ability_ran_tick: dict[int, int] = {}
        self._last_enemy_card_cost: float | None = None
        self._enemy_ab_uses: dict[int, int] = {}
        self._enemy_ab_last_tick: dict[int, int] = {}
        self._enemy_ab_signal_active: dict[int, bool] = {}
        self._enemy_ab_family_last_tick: dict[str, int] = {}
        self._enemy_prev_xy: dict[int, tuple[int, int]] = {}
        self._seen_ab_trigger_oids: set[int] = set()
        self._area_first_seen: dict[int, int] = {}
        self._guard_cards: list[dict[str, Any]] = []
        self._guard_abilities: dict[int, dict[str, Any]] = {}
        self._guard_last_bal: tuple[int, float] | None = None
        self._guard_reserved = 0.0
        self._guard_events: list[list[Any]] = []
        self._guard_failed_taps = 0
        self._guard_last_failed: dict[str, Any] | None = None
        self._guard_info: dict[str, Any] = {}
        self._prev_start: float | None = None
        self._frame_gap: dict[str, Any] = {'ticks': None, 'ms': None}
        self._frame_timing: dict[str, float] = {}
        self._dump_failed = False
        self._obs_buf: list[str] = []
        self._raw_buf: list[str] = []
        self._raw_casting_prev: dict[int, bool] = {}
        self._level_changes: dict[int, tuple[int, str | None, int, int]] = {}
        self._enemy_ab_prev_charges: dict[int, int] = {}

    def start_episode(self, obs: Any, initial_elixir: dict[int, float] | None=None) -> None:
        self._flush_dumps()
        self._reset()
        if initial_elixir:
            self.enemy_elixir = float(initial_elixir.get(1 - self.owner, 5.0))
            if obs is not None and getattr(obs, 'tick', None) is not None:
                self._enemy_elixir_tick = int(obs.tick)

    def end_episode(self) -> None:
        self._flush_dumps()
        self._reset()

    def _own_evo_counts(self, hand_raw: dict, deck_raw: list) -> dict[int, dict]:
        slots = {int(d.get('deckSlot', i)): d for (i, d) in enumerate(deck_raw)}
        for (ds, d) in slots.items():
            param = int(d.get('cardParameter') or 0)
            if _slot_flags(param) & 1 and ds not in self.own_evo and d.get('cardId'):
                self.own_evo[ds] = {'progress': 0, 'need': int(self.T['evo_need'].get(int(d['cardId']), 1) or 1)}
        now = {k: (int(h.get('deckSlot', -1)), h.get('cardId')) for (k, h) in hand_raw.items()}
        for (k, (ds, cid)) in self.hand_slots_prev.items():
            cur = now.get(k)
            if cur is None or not cur[1]:
                now[k] = (ds, cid)
                continue
            if cid is not None and cur[1] != cid and (ds in self.own_evo):
                st = self.own_evo[ds]
                st['progress'] = 0 if st['progress'] >= st['need'] else st['progress'] + 1
        self.hand_slots_prev = now
        return {ds: {'progress': st['progress'], 'ready': st['progress'] >= st['need']} for (ds, st) in self.own_evo.items()}

    def _card_of_form_unit(self, unit: str | None) -> int | None:
        if unit == 'electro_dragon_ev1':
            unit = 'ElectroDragon_EV1'
        if not unit or not re.fullmatch('[A-Za-z]+(_EV1(_\\d+)?|Hero|_hero)', unit):
            return None
        if self._form_unit_card is None:
            m: dict[str, int] = {}
            for c in self.card_costs:
                for key in ('evo_form', 'hero_carrier', 'hero_form'):
                    v = self.T[key].get(c)
                    if v:
                        m.setdefault(v, c)
                base = self.nm.card_unit(self._card_name(c))
                if base:
                    m.setdefault('@' + base, c)
            self._form_unit_card = m
        m = self._form_unit_card
        if unit in m:
            return m[unit]
        base = unit.split('_EV1')[0]
        for suf in ('Hero', '_hero'):
            if base.endswith(suf):
                base = base[:-len(suf)]
        return m.get('@' + base)

    def _normalize_card_id(self, card_id: Any) -> int | None:
        if card_id is None:
            return None
        try:
            cid = int(card_id)
        except (TypeError, ValueError):
            return None
        if cid in self.T['name']:
            return cid
        if cid in S90_FORM_TO_BASE:
            return S90_FORM_TO_BASE[cid]
        if cid // 1000000 in (13, 203):
            low = cid % 1000000
            for base_prefix in (26000000, 27000000, 28000000):
                cand = base_prefix + low
                if cand in self.T['name']:
                    return cand
        return cid

    def _real_card_id(self, ent: Any, ro: dict | None=None, unit: str | None=None) -> int | None:
        variant = VARIANT_UNITS.get(unit)
        if isinstance(ro, Mapping):
            for key in ('commandCardId', 'deckCardId'):
                raw_cid = self._normalize_card_id(ro.get(key))
                if raw_cid is not None and raw_cid in self.card_costs:
                    if variant and raw_cid == 26000000:
                        continue
                    if variant and raw_cid == VARIANT_CARD[variant]:
                        return variant
                    return raw_cid
        cid = self._normalize_card_id(getattr(ent, 'card_id', None))
        if variant and (cid not in self.card_costs or cid in (26000000, VARIANT_CARD[variant])):
            return variant
        if unit and unit in self._name_to_cid:
            ucid = self._name_to_cid[unit]
            if cid is None or cid not in self.card_costs or unit in REMAPPED_S90_UNITS:
                return ucid
        return cid

    def _resolve_obj_kind(self, ent: Any, ro: Mapping[str, Any] | None=None, name: str | None=None) -> int:
        ek = str(getattr(ent, 'entity_kind', ''))
        if ek == 'tower':
            return KIND_TOWER
        if name:
            if name in self.T['proj_names']:
                return KIND_PROJ
            if name in self.T['area_names'] and (not (getattr(ent, 'max_hitpoints', None) or 0)):
                return KIND_AREA
        if ek in ('troop', 'building'):
            return KIND_CHAR
        mhp = getattr(ent, 'max_hitpoints', None)
        if mhp is not None and float(mhp) > 0.0:
            return KIND_CHAR
        if ek == 'projectile' or (isinstance(ro, Mapping) and isinstance(ro.get('projectile'), Mapping)) or getattr(ent, 'projectile_state', None) is not None:
            return KIND_PROJ
        return KIND_AREA

    def _card_of_primary_object(self, unit: str | None, obj_kind: int) -> int | None:
        if not unit:
            return None
        ucid = self._name_to_cid.get(unit)
        if ucid is not None and ucid != MIRROR_ID and self._is_card_primary_object(ucid, unit, obj_kind):
            return ucid
        fcid = self._card_of_form_unit(unit) if obj_kind == KIND_CHAR else None
        if fcid is not None and fcid != MIRROR_ID and self._is_card_primary_object(fcid, unit, obj_kind):
            return fcid
        for (kcid, prim) in self.T['primary'].items():
            if kcid != MIRROR_ID and unit in prim and self._is_card_primary_object(kcid, unit, obj_kind):
                return kcid
        return None

    def _is_card_primary_object(self, cid: int, unit: str | None, obj_kind: int) -> bool:
        if cid == MIRROR_ID:
            return bool(unit) and self._card_of_primary_object(unit, obj_kind) is not None
        if unit in ('SkeletonArmy_EV1_Spectral', 'GoblinHero_Flag_Building', 'Goblin_dummy', 'RoyalDeliveryProjectile'):
            return False
        T = self.T
        pk = T['play_kind'].get(cid, PLAY_TROOP)
        card = self._card_name(cid)
        if not card:
            return False
        if pk in (PLAY_TROOP, PLAY_TUNNEL):
            if card == 'Rage':
                return unit == 'RageBottle' and obj_kind == KIND_CHAR or (unit == 'Rage' and obj_kind == KIND_AREA)
            if obj_kind != KIND_CHAR:
                return False
            if not unit:
                return pk == PLAY_TUNNEL
        elif pk == PLAY_LAUNCHED:
            if obj_kind != KIND_PROJ:
                return False
        elif pk == PLAY_THROWN:
            if card in ('Log', 'BarbLog'):
                if obj_kind != KIND_PROJ:
                    return False
            elif obj_kind not in (KIND_PROJ, KIND_AREA):
                return False
        elif obj_kind not in (KIND_AREA, KIND_PROJ):
            return False
        if not unit:
            return False
        prim = T['primary'].get(cid)
        unit_norm = 'ElectroDragon_EV1' if unit == 'electro_dragon_ev1' else unit
        if not prim:
            return unit_norm == card
        if unit_norm in prim:
            return True
        stripped = re.sub('(_EV1(_\\d+)?(_TEMPNAME)?|Hero|_hero)$', '', unit_norm)
        return stripped in prim

    def _s90_tower_info(self, ent: Any, ro: Mapping[str, Any] | None=None) -> tuple[str, str] | None:
        for raw_gid in (getattr(ent, 'native_data_global_id', None), ro.get('dataGlobalId') if isinstance(ro, Mapping) else None):
            if raw_gid is not None:
                try:
                    u32 = int(raw_gid) & 4294967295
                    if u32 in S90_TOWER_U32_GIDS:
                        return S90_TOWER_U32_GIDS[u32]
                except (TypeError, ValueError):
                    pass
        rn = ro.get('name') if isinstance(ro, Mapping) else None
        if rn == 'KingTower':
            return ('king', 'KingTower')
        if isinstance(rn, str) and rn in TOWER_NAME_SET:
            return ('princess', rn)
        for raw_cid in (getattr(ent, 'tower_troop_id', None), getattr(ent, 'card_id', None)):
            if raw_cid is not None:
                try:
                    ci = int(raw_cid)
                    if ci in TOWER_TROOP_NAMES and (getattr(ent, 'max_hitpoints', None) or 0) > 0:
                        (wx, wy) = _xy(getattr(ent, 'position', None))
                        if (abs(wx - 3500) <= 700 or abs(wx - 14500) <= 700) and (5000 <= wy <= 8000 or 24000 <= wy <= 27000):
                            return ('princess', TOWER_TROOP_NAMES[ci])
                except (TypeError, ValueError):
                    pass
        return None

    def _promote_s90_towers(self, obs: Any, raw_objs: Mapping[int, Any]) -> tuple[list[Any], set[int]]:
        eff_towers: list[Any] = list(getattr(obs, 'towers', ()) or ())
        tower_eids: set[int] = {int(getattr(t, 'entity_id', 0) or 0) for t in eff_towers}
        occupied: set[tuple[int, str]] = set()
        for t in eff_towers:
            (wx, _) = _xy(getattr(t, 'position', None))
            tk = 'king' if getattr(t, 'tower_kind', '') == 'king' else 'princess_left' if wx < 9000 else 'princess_right'
            occupied.add((int(t.owner), tk))
        for e in getattr(obs, 'entities', ()) or ():
            oid = int(getattr(e, 'entity_id', 0) or 0)
            if oid in tower_eids:
                continue
            own = getattr(e, 'owner', None)
            mhp = getattr(e, 'max_hitpoints', None)
            if own is None or not mhp or int(mhp) <= 0:
                continue
            info = self._s90_tower_info(e, raw_objs.get(oid))
            if info is None:
                continue
            (tk_base, tname) = info
            (wx, wy) = _xy(getattr(e, 'position', None))
            if tk_base == 'king':
                if not (abs(wx - 9000) <= 700 and (wy <= 4500 or wy >= 27500)):
                    continue
                tk = 'king'
            else:
                if not ((abs(wx - 3500) <= 700 or abs(wx - 14500) <= 700) and (5000 <= wy <= 8000 or 24000 <= wy <= 27000)):
                    continue
                tk = 'princess_left' if wx < 9000 else 'princess_right'
            slot_key = (int(own), tk)
            if slot_key in occupied:
                continue
            eff_towers.append(SimpleNamespace(entity_id=getattr(e, 'entity_id', oid), owner=int(own), tower_kind=tk, position=getattr(e, 'position', None), hitpoints=int(getattr(e, 'hitpoints', 0) or 0), max_hitpoints=int(mhp), shield=int(getattr(e, 'shield', 0) or 0), visible_target=getattr(e, 'visible_target', None), attack_state=getattr(e, 'attack_state', None), effect_states=getattr(e, 'effect_states', ()), movement_runtime=getattr(e, 'movement_runtime', None), native_data_global_id=getattr(e, 'native_data_global_id', None), card_id=getattr(e, 'card_id', None), tower_troop_id=getattr(e, 'tower_troop_id', None), _promoted_name=tname))
            tower_eids.add(oid)
            occupied.add(slot_key)
        return (eff_towers, tower_eids)

    def _is_tower_down(self, tw: dict, side: int, slot: int, total_crowns: int) -> bool:
        t = tw.get((side, slot))
        if t is not None:
            return int(t.hitpoints) <= 0
        if (side, slot) in self._tower_ever_seen:
            return True
        return total_crowns >= (3 if slot == 0 else 1)

    def _idle_tower_target(self, ent: Any, eff_towers: list[Any]) -> Any | None:
        own = getattr(ent, 'owner', None)
        if own is None:
            return None
        opp = 1 - int(own)
        opp_alive = [t for t in eff_towers if int(t.owner) == opp and int(t.hitpoints) > 0]
        if not opp_alive:
            return None
        opp_king = next((t for t in opp_alive if getattr(t, 'tower_kind', '') == 'king'), None)
        opp_p_left = next((t for t in opp_alive if getattr(t, 'tower_kind', '') != 'king' and _xy(t.position)[0] < 9000), None)
        opp_p_right = next((t for t in opp_alive if getattr(t, 'tower_kind', '') != 'king' and _xy(t.position)[0] >= 9000), None)
        if getattr(ent, 'tower_kind', '') == 'king':
            return opp_p_right or opp_p_left or opp_king
        (my_wx, _) = _xy(getattr(ent, 'position', None))
        same_lane = opp_p_left if my_wx < 9000 else opp_p_right
        return same_lane or opp_king

    def _tower_row_name(self, ent: Any, ro: Mapping[str, Any], eff_towers: list[Any], raw_objs: Mapping[int, Any]) -> str:
        if getattr(ent, 'tower_kind', '') == 'king':
            return 'KingTower'
        pnm = getattr(ent, '_promoted_name', None)
        if isinstance(pnm, str) and pnm in TOWER_NAME_SET and (pnm in self.vocab):
            return pnm
        info = self._s90_tower_info(ent, ro)
        if info is not None and info[1] in TOWER_NAME_SET and (info[1] in self.vocab):
            return info[1]
        rn = ro.get('name') if isinstance(ro, Mapping) else None
        if isinstance(rn, str) and rn in TOWER_NAME_SET and (rn in self.vocab):
            return rn
        tt_id = getattr(ent, 'tower_troop_id', None)
        if tt_id is not None:
            try:
                tti = int(tt_id)
                if tti != 159000000:
                    nm = TOWER_TROOP_NAMES.get(tti)
                    if nm and nm in self.vocab:
                        return nm
            except (TypeError, ValueError):
                pass
        owner = getattr(ent, 'owner', None)
        if owner is not None:
            for t in eff_towers:
                if getattr(t, 'owner', None) == owner and getattr(t, 'tower_kind', '') == 'king':
                    ktt = getattr(t, 'tower_troop_id', None)
                    if ktt is not None and int(ktt) == 159000004 and ('ChefTower' in self.vocab):
                        return 'ChefTower'
            for obj in raw_objs.values():
                if isinstance(obj, Mapping) and obj.get('owner') == owner:
                    ocid = obj.get('cardId')
                    if ocid is not None:
                        try:
                            oci = int(ocid)
                            if oci != 159000000:
                                nm = TOWER_TROOP_NAMES.get(oci)
                                if nm and nm in self.vocab:
                                    return nm
                        except (TypeError, ValueError):
                            pass
        return 'PrincessTower'

    def _card_name(self, card_id: Any) -> str | None:
        cid = self._normalize_card_id(card_id)
        if cid is None:
            return None
        nm = self.nm.card_name(cid)
        if nm:
            return nm
        return self.T['name'].get(cid)

    def _entity_name(self, ent: Any, ro: dict | None=None, *, allow_card_fallback: bool=False) -> str | None:
        name = self.nm.entity_unit_name(ent)
        rn = (ro or {}).get('name')
        if isinstance(rn, str) and rn in self.vocab and (rn != name):
            name = rn
        elif name not in self.vocab and isinstance(rn, str) and rn:
            self.unknown_names[rn] = self.unknown_names.get(rn, 0) + 1
        if name is None and allow_card_fallback:
            name = self._card_name(getattr(ent, 'card_id', None))
        return name

    def _is_spell_card(self, card_id: Any) -> bool:
        if card_id is None:
            return False
        try:
            return self.T['play_kind'].get(int(card_id)) in (PLAY_AREA, PLAY_LAUNCHED, PLAY_THROWN)
        except (TypeError, ValueError):
            return False

    def _play_form(self, cid: int, unit: str | None, raw_cid: Any=None) -> tuple[int, str]:
        T = self.T
        card = self._card_name(cid) or ''
        rcid_i = None
        if raw_cid is not None:
            try:
                rcid_i = int(raw_cid)
            except (TypeError, ValueError):
                rcid_i = None
        evo = T['evo_form'].get(cid)
        is_evo_cid = rcid_i is not None and (rcid_i in S90_FORM_TO_BASE and rcid_i // 1000000 == 13)
        is_hero_cid = rcid_i is not None and (rcid_i in S90_FORM_TO_BASE and rcid_i // 1000000 == 203)
        if is_evo_cid or (unit and (evo and unit == evo or '_EV1' in unit or unit == 'electro_dragon_ev1' or unit.startswith('EV1_'))):
            cast = evo if evo and evo in self.vocab else f'{card}_EV1' if f'{card}_EV1' in self.vocab else unit if unit and unit in self.vocab else card
            return (1, cast)
        hero = T['hero_carrier'].get(cid)
        if is_hero_cid or (unit and (hero and unit == hero or unit.endswith('Hero') or unit.endswith('_hero'))):
            if is_hero_cid or hero or T['hero_form'].get(cid):
                cast = T['hero_form'].get(cid) or (f'{card}Hero' if f'{card}Hero' in self.vocab else card)
                return (2, cast)
        return (0, card)

    def _vid(self, name: str | None) -> int:
        return self.vocab.get(name, -1) if name else -1

    def _card_vid(self, card_id: Any) -> int:
        return self._vid(self._card_name(card_id)) if card_id is not None else -1

    def _frame(self, x: float, y: float) -> tuple[int, int]:
        if self.owner == 0:
            return (int(round(18000 - x)), int(round(y)))
        return (int(round(x)), int(round(32000 - y)))

    def _sid(self, key: Any) -> int:
        if key is None:
            return -1
        if key not in self.seat_ids:
            self.seat_ids[key] = len(self.seat_ids)
        return self.seat_ids[key]

    def _raw_player(self) -> dict:
        for pl in (self.raw or {}).get('players') or ():
            if int(pl.get('owner', -1)) == self.owner:
                return pl
        return {}

    def _raw_objects(self) -> dict[int, dict]:
        out = {}
        for it in (self.raw or {}).get('objects') or ():
            oid = int(it.get('nativeObjectId', 0) or 0)
            if oid > 0:
                out[oid] = it
        return out

    def _elapsed_ms(self, tick: int) -> int:
        return max(0, int(tick) - int(self.section_clock)) * TICK_MS

    def _bar_ms(self, tick: int) -> int:
        elapsed = self._elapsed_ms(tick)
        if elapsed >= 240000:
            return 9300 if self.section_clock else 9333
        if elapsed >= 120000:
            return 14000
        return 28000

    def _refill_cooldown_ms(self, tick: int) -> int:
        elapsed = self._elapsed_ms(tick)
        return 1000 if elapsed < 120000 else 500 if elapsed < 240000 else 350

    def _enemy_gain(self, amount: float) -> None:
        total = self.enemy_elixir + amount
        for pl in self.enemy_plays:
            if pl.get('hidden') and total > 10.0:
                pl['saved'] = min(pl['owed'], pl['saved'] + total - 10.0)
        self.enemy_elixir = min(10.0, total)

    def _reveal_tunnels(self, alive: Mapping[int, Any], tick: int) -> None:
        for pl in self.enemy_plays:
            if not pl.get('hidden') or (pl['point_tick'] is None and (pl['oid'] in alive or tick - pl['tick'] <= 140)):
                continue
            (vid, deck_cid) = pl.pop('hidden')
            if vid >= 0 and deck_cid not in self.enemy_seen_card and (len(self.enemy_seen) < 8):
                self.enemy_seen.append(vid)
                self.enemy_seen_card.append(deck_cid)
            self.enemy_elixir = max(0.0, min(10.0, self.enemy_elixir - pl['owed'] + pl['saved']))

    def _track_enemy(self, obs: Any, tick: int) -> None:
        T = self.T
        prev_e_tick = self.last_tick if self.last_tick is not None else self._enemy_elixir_tick
        if prev_e_tick is not None and tick > prev_e_tick:
            self._enemy_gain((tick - prev_e_tick) * TICK_MS * 10.0 / self._bar_ms(tick))
        self._enemy_elixir_tick = None
        alive = {int(getattr(e, 'entity_id', 0) or 0): e for e in obs.entities}
        for (oid, last) in list(self.collectors.items()):
            if oid in alive:
                while tick - last >= T['collect_ms'] // TICK_MS:
                    last += T['collect_ms'] // TICK_MS
                    self._enemy_gain(1.0)
                self.collectors[oid] = last
            else:
                self._enemy_gain(1.0)
                del self.collectors[oid]
        for (oid, unit) in list(self.own_golem_pieces.items()):
            if oid not in alive:
                self._enemy_gain(GOLEM_PIECE_GIFT.get(unit, 0.0))
                del self.own_golem_pieces[oid]
        for (oid, (ex, ey, _)) in list(self._enemy_phoenix_eggs.items()):
            if oid not in alive:
                self._recent_phoenix_eggs.append((ex, ey, tick))
                del self._enemy_phoenix_eggs[oid]
        self._recent_phoenix_eggs = [eg for eg in self._recent_phoenix_eggs if tick - eg[2] <= 20]
        self._enemy_play_events = []
        raw_now = self._raw_objects()
        alive_seen_evo_skels = {oid_s for (oid_s, e_s) in alive.items() if oid_s in self.enemy_seen_eids and getattr(e_s, 'owner', None) is not None and (int(getattr(e_s, 'owner', -1)) != self.owner) and (isinstance(raw_now.get(oid_s), Mapping) and raw_now[oid_s].get('name') == 'Skeleton_EV1' or self.nm.entity_unit_name(e_s) == 'Skeleton_EV1')}
        if alive_seen_evo_skels:
            self._last_evo_skel_alive_tick = tick
        for (oid, e) in alive.items():
            own = getattr(e, 'owner', None)
            ro = raw_now.get(oid) or {}
            unit = self.nm.entity_unit_name(e)
            rn = ro.get('name') if isinstance(ro, Mapping) else None
            if isinstance(rn, str) and rn == '':
                unit = ''
            elif isinstance(rn, str) and (rn in self.vocab or rn in VARIANT_UNITS or rn in TUNNEL_TRAIL_UNITS or (rn in ('GoblinHero', 'GoblinHero_Flag_Building', 'Goblin_dummy', 'electro_dragon_ev1'))):
                unit = rn
            if unit is None:
                unit = self._card_name(getattr(e, 'card_id', None))
            if own is not None and int(own) == self.owner:
                if unit in GOLEM_PIECE_GIFT:
                    self.own_golem_pieces.setdefault(oid, unit)
                continue
            if own is None:
                continue
            (x_cur, y_cur) = self._frame(*_xy(getattr(e, 'position', None)))
            if unit == 'PhoenixEgg':
                self._enemy_phoenix_eggs[oid] = (x_cur, y_cur, tick)
            if oid in self.enemy_seen_eids:
                pl = self.play_by_oid.get(oid)
                if pl is not None:
                    if pl['kind'] == PLAY_TUNNEL and pl['point_tick'] is None and self._tunnel_emerged(e, ro, unit):
                        (pl['x'], pl['y']) = (x_cur, y_cur)
                        pl['flags'] |= PF_POINT
                        pl['point_tick'] = tick
                    if pl['form'] == 0 and (tick - pl['tick'] < 40 or (pl['kind'] == PLAY_TUNNEL and pl['point_tick'] == tick)) and unit and (not pl['flags'] & PF_MIRROR):
                        (form, cast) = self._play_form(pl['card_id'], unit)
                        if form:
                            (pl['form'], pl['cast']) = (form, self._vid(cast))
                            if form == 1:
                                self.enemy_evo[pl['card_id']] = {'progress': 0, 'need': T['evo_need'].get(pl['card_id'], 1)}
                                pl['flags'] &= ~PF_DIAMOND
                continue
            if unit == COLLECTOR_UNIT:
                self.collectors[oid] = tick
            obj_kind = self._resolve_obj_kind(e, ro, unit)
            if obj_kind == KIND_TOWER or self._s90_tower_info(e, ro) is not None:
                self.enemy_seen_eids.add(oid)
                continue
            cid = self._real_card_id(e, ro, unit)
            if cid is None and (not unit):
                continue
            if unit in VARIANT_UNITS and (not self._deploying_now(e, ro)):
                continue
            if unit == 'GoblinHero' and (not self._deploying_now(e, ro)):
                if not any((other.get('name') == unit and other.get('owner') == own and self._deploying_now(alive.get(i), other) for (i, other) in raw_now.items())):
                    continue
            self.enemy_seen_eids.add(oid)
            if cid is None or int(cid) not in self.card_costs:
                alt = self._card_of_form_unit(unit) if obj_kind == KIND_CHAR else None
                if alt is not None and self._is_card_primary_object(alt, unit, obj_kind):
                    cid = alt
                else:
                    self.skipped_enemy[f'{cid}:{unit}'] = self.skipped_enemy.get(f'{cid}:{unit}', 0) + 1
                    continue
            cid = int(cid)
            card = self._card_name(cid)
            if not self._is_card_primary_object(cid, unit, obj_kind):
                continue
            if obj_kind == KIND_CHAR and getattr(e, 'effect_states', None) and self._buffs(e)[3] & F_CLONE:
                continue
            if card == 'Phoenix' and self._recent_phoenix_eggs:
                matched_egg = next((i for (i, (ex, ey, _)) in enumerate(self._recent_phoenix_eggs) if (x_cur - ex) ** 2 + (y_cur - ey) ** 2 <= 1200 ** 2), None)
                if matched_egg is not None:
                    self._recent_phoenix_eggs.pop(matched_egg)
                    continue
            if unit == 'Skeleton_EV1':
                _evo_deploy_ms = int(ro.get('deployRemainingMs') or 0) if isinstance(ro, Mapping) else 0
                _evo_deploying = bool(ro.get('deploying')) if isinstance(ro, Mapping) else False
                if alive_seen_evo_skels - {oid} or (tick - self._last_evo_skel_alive_tick <= 20 and (not _evo_deploying) and (_evo_deploy_ms <= 0)):
                    self.skipped_enemy['evo_clone:Skeleton_EV1'] = self.skipped_enemy.get('evo_clone:Skeleton_EV1', 0) + 1
                    self._last_evo_skel_alive_tick = tick
                    continue
                self._last_evo_skel_alive_tick = tick
            deck_id = VARIANT_CARD.get(cid, cid)
            pk = T['play_kind'].get(cid, PLAY_TROOP)
            if pk == PLAY_TUNNEL:
                prev_tun = self._enemy_tunnel_play.get(cid)
                if prev_tun is not None and prev_tun['point_tick'] is None and (tick - prev_tun['tick'] <= 140):
                    self.play_by_oid[oid] = prev_tun
                    if self._tunnel_emerged(e, ro, unit):
                        (prev_tun['x'], prev_tun['y']) = (x_cur, y_cur)
                        prev_tun['flags'] |= PF_POINT
                        prev_tun['point_tick'] = tick
                        (form_t, cast_t) = self._play_form(cid, unit)
                        if form_t and prev_tun['form'] == 0:
                            (prev_tun['form'], prev_tun['cast']) = (form_t, self._vid(cast_t))
                            if form_t == 1 and (not prev_tun['flags'] & PF_MIRROR):
                                self.enemy_evo[cid] = {'progress': 0, 'need': T['evo_need'].get(cid, 1)}
                                prev_tun['flags'] &= ~PF_DIAMOND
                    continue
            raw_cid_hint = (ro.get('commandCardId') if isinstance(ro, Mapping) else None) or (ro.get('deckCardId') if isinstance(ro, Mapping) else None) or getattr(e, 'card_id', None)
            ent_lvl = int(getattr(e, 'level', 0) or ro.get('levelRaw') or 0) if isinstance(ro, Mapping) else int(getattr(e, 'level', 0) or 0)
            dedup_ticks = 70 if card in ('RoyalDelivery', 'Void') else 60 if card in ('Snowball', 'Vines') else 45 if card in ('Zap', 'Log', 'BarbLog', 'Lightning') else 30
            if ent_lvl > 0 and any(p['card_id'] == MIRROR_ID and p.get('cast_cid') == cid and p.get('level') == ent_lvl and tick - p['tick'] < 30 for p in self.enemy_plays):
                continue                      # the other units of a card played with Mirror
            prev_same = next((p for p in reversed(self.enemy_plays) if p['card_id'] == deck_id and tick - p['tick'] < dedup_ticks and (tick - p['tick'] < 30 or p['x'] < 0 or (x_cur - p['x']) ** 2 + (y_cur - p['y']) ** 2 <= 1800 ** 2)), None)
            is_mirror_repeat = False
            if prev_same is not None:
                prev_lvl = int(prev_same.get('level') or 0)
                if raw_cid_hint == MIRROR_ID or (ent_lvl > 0 and prev_lvl > 0 and (ent_lvl != prev_lvl) and (tick - prev_same['tick'] >= 8)):
                    is_mirror_repeat = True
                else:
                    pts = prev_same.get('pts')
                    if pts is not None and (not (unit or '').endswith('_Ranger')) and (tick - int(prev_same.get('seen_tick', prev_same['tick'])) <= 10) and (prev_same['x'] >= 0):
                        pts.append((x_cur, y_cur))
                        if len(pts) == 1:
                            (prev_same['x'], prev_same['y']) = (x_cur, y_cur)
                        else:
                            cx = sum((pt[0] for pt in pts)) / len(pts)
                            cy = sum((pt[1] for pt in pts)) / len(pts)
                            prev_same['x'] = max(500, min(17500, int(cx // 1000) * 1000 + 500))
                            prev_same['y'] = max(500, min(31500, int(cy // 1000) * 1000 + 500))
                    continue
            elif raw_cid_hint == MIRROR_ID and cid != MIRROR_ID:
                is_mirror_repeat = True
            if not is_mirror_repeat and cid != MIRROR_ID and (raw_cid_hint != MIRROR_ID):
                prev_idx = next((idx for idx in range(len(self.enemy_plays) - 1, -1, -1) if self.enemy_plays[idx]['card_id'] == deck_id and (not self.enemy_plays[idx]['flags'] & PF_MIRROR)), None)
                if prev_idx is not None:
                    prev_pl = self.enemy_plays[prev_idx]
                    dt_cyc = tick - prev_pl['tick']
                    prev_lvl = int(prev_pl.get('level') or 0)
                    between = self.enemy_plays[prev_idx + 1:]
                    had_mirror = any((bp['flags'] & PF_MIRROR or bp['card_id'] == MIRROR_ID for bp in between))
                    other_distinct = len({bp['card_id'] for bp in between if bp['card_id'] != deck_id and bp['card_id'] != MIRROR_ID})
                    if other_distinct == 0 and (not had_mirror) and (ent_lvl > 0) and (prev_lvl > 0) and (ent_lvl != prev_lvl) and (dt_cyc >= 8):
                        is_mirror_repeat = True
                    elif not had_mirror and (dt_cyc < 200 and other_distinct < 3 or (dt_cyc < 300 and other_distinct == 0)):
                        self.skipped_enemy[f'cycle_dup:{card}:{unit}'] = self.skipped_enemy.get(f'cycle_dup:{card}:{unit}', 0) + 1
                        continue
            is_mirror_play = cid == MIRROR_ID or is_mirror_repeat
            cast_cid = cid
            if cid == MIRROR_ID:
                inferred_cid = self._card_of_primary_object(unit, obj_kind)
                if inferred_cid is not None:
                    cast_cid = inferred_cid
            (form, cast) = self._play_form(cast_cid, unit, raw_cid_hint)
            if is_mirror_play and form == 2:
                form = 0
                cast = self._card_name(cast_cid) or cast
            (x, y) = (x_cur, y_cur)
            if pk == PLAY_THROWN and unit in ('LogProjectile', 'BarbLogProjectile', 'BarbLogHeroProjectile'):
                if isinstance(ro, Mapping) and isinstance(ro.get('projectile'), Mapping) and (ro['projectile'].get('destinationX') is not None) and (ro['projectile'].get('destinationY') is not None):
                    (x, y) = self._frame(float(ro['projectile']['destinationX']), float(ro['projectile']['destinationY']))
                else:
                    _log_offs = (2640, 2280, 1920, 1560, 1200, 840, 480, 120)
                    best_off = min(_log_offs, key=lambda off: abs((y_cur - off) % 1000 - 500))
                    if abs((y_cur - best_off) % 1000 - 500) <= 60:
                        y = max(500, min(31500, int(round((y_cur - best_off - 500) / 1000.0)) * 1000 + 500))
            flags = PF_CARD
            point_tick: int | None = tick
            if pk == PLAY_LAUNCHED:
                x = y = -1
                point_tick = None
            elif pk == PLAY_TUNNEL:
                if not self._tunnel_emerged(e, ro, unit):
                    x = y = -1
                    point_tick = None
                else:
                    flags |= PF_POINT
            else:
                flags |= PF_POINT
            if not is_mirror_play:
                evo = self.enemy_evo.get(cid)
                public_diamond = bool(isinstance(ro, Mapping) and (ro.get('evolutionDiamond') or ro.get('evoDiamond') or ro.get('hasEvolutionDiamond')))
                if form == 1:
                    self.enemy_evo[cid] = {'progress': 0, 'need': T['evo_need'].get(cid, 1)}
                elif evo is not None:
                    evo['progress'] = min(evo['need'], evo['progress'] + 1)
                    flags |= PF_DIAMOND
                elif public_diamond and cid in T['evo_need']:
                    need = T['evo_need'][cid]
                    self.enemy_evo[cid] = {'progress': min(need, 1), 'need': need}
                    flags |= PF_DIAMOND
            if is_mirror_play:
                flags |= PF_MIRROR
                deck_cid = MIRROR_ID
                vid = self._vid('Mirror')
            else:
                deck_cid = deck_id
                vid = self._vid(self._card_name(deck_cid) or card)
            play_tick = tick
            if pk not in (PLAY_LAUNCHED, PLAY_TUNNEL) and int(cast_cid) not in HIDDEN_LANDTICK_CARDS and (not 28000000 <= int(cast_cid) < 29000000) and isinstance(ro, Mapping) and (ro.get('landTick') is not None):
                lt_i = int(ro['landTick'])
                if 0 < lt_i <= tick and tick - lt_i <= 40:
                    play_tick = lt_i
            if point_tick is not None:
                point_tick = play_tick
            pl_rec = {'card_id': deck_cid, 'cast_cid': cast_cid, 'vid': vid, 'cast': self._vid(cast), 'form': form, 'tick': play_tick, 'seen_tick': tick, 'x': x, 'y': y, 'kind': pk, 'flags': flags, 'point_tick': point_tick, 'oid': oid, 'level': ent_lvl}
            if pk == PLAY_TROOP and x >= 0:
                pl_rec['pts'] = [] if (unit or '').endswith('_Ranger') else [(x_cur, y_cur)]
            self.enemy_plays.append(pl_rec)
            self.play_by_oid[oid] = pl_rec
            if pk == PLAY_TUNNEL:
                self._enemy_tunnel_play[cast_cid] = pl_rec
            self.enemy_play_total += 1
            under = pk == PLAY_TUNNEL and point_tick is None
            if under:
                (pl_rec['hidden'], pl_rec['saved']) = ((vid, deck_cid), 0.0)
            elif vid >= 0 and deck_cid not in self.enemy_seen_card and (len(self.enemy_seen) < 8):
                self.enemy_seen.append(vid)
                self.enemy_seen_card.append(deck_cid)
            if is_mirror_play:
                if cast_cid != MIRROR_ID and cast_cid in self.card_costs:
                    eff_cost = min(10.0, float(self.card_costs[cast_cid]) + 1.0)
                else:
                    eff_cost = min(10.0, self._last_enemy_card_cost + 1.0 if self._last_enemy_card_cost is not None else 4.0)
            else:
                eff_cost = float(self.card_costs[cid])
                self._last_enemy_card_cost = eff_cost
            if under:
                pl_rec['owed'] = eff_cost
            else:
                self.enemy_elixir = max(0.0, self.enemy_elixir - eff_cost)
            self._enemy_play_events.append([tick, 'Mirror' if is_mirror_play else card, unit, obj_kind, round(self.enemy_elixir, 3)])
        for aoid in list(self._area_first_seen.keys()):
            if aoid not in alive:
                del self._area_first_seen[aoid]
        raw_objs = self._raw_objects()
        for pl in self.enemy_plays:
            if pl['kind'] != PLAY_LAUNCHED or pl['point_tick'] is not None:
                continue
            ro = raw_objs.get(pl['oid'])
            if isinstance(ro, Mapping):
                if isinstance(ro.get('projectile'), Mapping) and ro['projectile'].get('destinationX') is not None:
                    pl['dest'] = (ro['projectile'].get('destinationX'), ro['projectile'].get('destinationY'))
                elif ro.get('x') is not None and ro.get('y') is not None:
                    cid_l = pl.get('cast_cid')
                    same_wave = [(float(o['x']), float(o['y']), float(o.get('z') or 0.0)) for o in raw_objs.values() if isinstance(o, Mapping) and o.get('owner') != self.owner and (o.get('cardId') == cid_l) and (o.get('x') is not None) and (o.get('y') is not None)]
                    if same_wave:
                        min_z = min((w[2] for w in same_wave))
                        lead_w = [w for w in same_wave if w[2] <= min_z + 1200.0]
                        wx = sum((w[0] for w in lead_w)) / len(lead_w)
                        wy = sum((w[1] for w in lead_w)) / len(lead_w)
                        pl['last_xy'] = (wx, wy)
                    else:
                        pl['last_xy'] = (float(ro['x']), float(ro['y']))
            if pl['oid'] not in alive:
                dest = pl.get('dest')
                if dest and dest[0] is not None:
                    (pl['x'], pl['y']) = self._frame(float(dest[0]), float(dest[1]))
                    pl['flags'] |= PF_POINT
                elif pl.get('last_xy') is not None:
                    (lx, ly) = self._frame(float(pl['last_xy'][0]), float(pl['last_xy'][1]))
                    pl['x'] = max(500, min(17500, int(lx // 1000) * 1000 + 500))
                    pl['y'] = max(500, min(31500, int(ly // 1000) * 1000 + 500))
                    pl['flags'] |= PF_POINT
                pl['point_tick'] = tick
        if self.instant_spell_cmd_fallback:
            self._track_enemy_instant_spells_post_landing(tick)
        self._reveal_tunnels(alive, tick)
        self.enemy_plays = self.enemy_plays[-8:]
        self._track_enemy_abilities(alive, raw_now, tick)

    def _track_enemy_instant_spells_post_landing(self, tick: int) -> None:
        # The game stops listing a play when it lands, often between two decisions: remember it while it flies.
        for c in (self.raw or {}).get('commands') or ():
            if isinstance(c, Mapping) and c.get('kind') == 'play':
                self._cmds_in_flight[(c.get('owner'), int(c.get('playNumber') or 0), int(c.get('tapTick') or 0))] = c
        self._cmds_in_flight = {k: c for k, c in self._cmds_in_flight.items() if tick - k[2] <= PLAY_DELAY_TICKS + 40}
        T = self.T
        for c in self._cmds_in_flight.values():
            c_own = c.get('owner')
            if c_own is None or int(c_own) == self.owner:
                continue
            tap_tick = int(c.get('tapTick') or 0)
            seq = int(c.get('playNumber') or 0)
            if tap_tick <= 0:
                continue
            landing = tap_tick + PLAY_DELAY_TICKS
            if tick < landing or tick - landing > 40:
                continue
            cmd_key = (seq, tap_tick)
            if cmd_key in self._enemy_cmd_done:
                continue
            raw_cid = c.get('commandCardId')
            if raw_cid is None:
                raw_cid = c.get('cardId')
            raw_deck_cid = c.get('deckCardId')
            try:
                raw_cid_i = int(raw_cid) if raw_cid is not None else None
            except (TypeError, ValueError):
                raw_cid_i = None
            try:
                raw_deck_i = int(raw_deck_cid) if raw_deck_cid is not None else None
            except (TypeError, ValueError):
                raw_deck_i = None
            cast_cid = self._normalize_card_id(raw_cid_i)
            if cast_cid is None or cast_cid == MIRROR_ID or cast_cid not in self.card_costs:
                continue
            card = self._card_name(cast_cid)
            if card not in INSTANT_SPELL_FALLBACK_CARDS:
                continue
            self._enemy_cmd_done.add(cmd_key)
            is_mirror_play = raw_deck_i == MIRROR_ID or raw_cid_i == MIRROR_ID
            deck_cid = MIRROR_ID if is_mirror_play else cast_cid
            prev_same = next((p for p in reversed(self.enemy_plays) if p['card_id'] == deck_cid and p.get('cast_cid', p['card_id']) == cast_cid and (abs(landing - p['tick']) < 45)), None)
            if prev_same is not None:
                continue
            param = int(c.get('cardParameter') or 0)
            is_evo = not is_mirror_play and (bool(param & 1) or (raw_cid_i is not None and raw_cid_i // 1000000 == 13))
            form = 1 if is_evo else 0
            cast = T['evo_form'].get(cast_cid) or card if form == 1 else card
            (cx, cy) = (c.get('x'), c.get('y'))
            flags = PF_CARD
            if cx is not None and cy is not None:
                (x_f, y_f) = self._frame(float(cx), float(cy))
                flags |= PF_POINT
                point_tick: int | None = landing
            else:
                (x_f, y_f) = (-1, -1)
                point_tick = None
            if not is_mirror_play:
                evo = self.enemy_evo.get(cast_cid)
                if form == 1:
                    self.enemy_evo[cast_cid] = {'progress': 0, 'need': T['evo_need'].get(cast_cid, 1)}
                elif evo is not None:
                    evo['progress'] = min(evo['need'], evo['progress'] + 1)
                    flags |= PF_DIAMOND
            if is_mirror_play:
                flags |= PF_MIRROR
                vid = self._vid('Mirror')
                eff_cost = min(10.0, float(self.card_costs[cast_cid]) + 1.0)
            else:
                vid = self._vid(card)
                eff_cost = float(self.card_costs[cast_cid])
                self._last_enemy_card_cost = eff_cost
            pk = T['play_kind'].get(cast_cid, PLAY_AREA)
            pl_rec = {'card_id': deck_cid, 'cast_cid': cast_cid, 'vid': vid, 'cast': self._vid(cast), 'form': form, 'tick': landing, 'x': x_f, 'y': y_f, 'kind': pk, 'flags': flags, 'point_tick': point_tick, 'oid': -seq if seq > 0 else -(100000 + landing), 'level': 0}
            self.enemy_plays.append(pl_rec)
            self.enemy_play_total += 1
            if vid >= 0 and deck_cid not in self.enemy_seen_card and (len(self.enemy_seen) < 8):
                self.enemy_seen.append(vid)
                self.enemy_seen_card.append(deck_cid)
            self.enemy_elixir = max(0.0, self.enemy_elixir - eff_cost)
            self._enemy_play_events.append([tick, 'Mirror' if is_mirror_play else card, f'{cast}:cmd_post_land', KIND_AREA, round(self.enemy_elixir, 3)])

    def _buff_names_of(self, ent: Any) -> set[str]:
        T = self.T
        out: set[str] = set()
        for ef in getattr(ent, 'effect_states', ()) or ():
            eid = str(getattr(ef, 'effect_id', '') or '')
            info = None
            if eid.startswith('buff:'):
                try:
                    info = T['buff'].get(int(eid[5:]))
                except ValueError:
                    info = None
            if info is None:
                attrs = getattr(ef, 'attributes', None)
                aname = attrs.get('effect_name') if isinstance(attrs, Mapping) else None
                info = T['buff_by_name'].get(aname or eid)
            if info is not None:
                out.add(str(info['name']))
            elif eid and (not eid.startswith('buff:')):
                out.add(eid)
        return out

    def _enemy_ability_timers(self) -> dict[int, tuple[int, int]]:
        out: dict[int, tuple[int, int]] = {}
        raw_t = (self.raw or {}).get('abilityTimers') if isinstance(self.raw, Mapping) else None
        for entry in raw_t or ():
            if not isinstance(entry, Mapping) or entry.get('estimated'):      # Rootless adds guesses for the window: only the game's own timers count
                continue
            own = entry.get('owner')
            if own is None or int(own) == self.owner:
                continue
            rem_ch = entry.get('remainingCharges')
            rem_cd = entry.get('remainingCooldownMs')
            ch_i = int(rem_ch) if rem_ch is not None else -1
            cd_i = max(0, int(rem_cd)) if rem_cd is not None else 0
            for u in entry.get('objectIds') or ():
                try:
                    out[int(u)] = (ch_i, cd_i)
                except (TypeError, ValueError):
                    pass
        return out

    def _record_enemy_ability_cast(self, oid: int, unit_name: str, tick: int, trigger: str, *, force: bool=False) -> bool:
        meta = ENEMY_ABILITY_META.get(unit_name)
        if meta is None:
            return False
        (cost, max_ch) = meta
        uses = self._enemy_ab_uses.get(oid, 0)
        if uses >= max_ch:
            return False
        last_t = self._enemy_ab_last_tick.get(oid, -10000)
        if not force and max_ch > 1 and (tick - last_t < 60):
            return False
        self._enemy_ab_uses[oid] = uses + 1
        self._enemy_ab_last_tick[oid] = tick
        self._enemy_ab_family_last_tick[unit_name] = tick
        self._ability_ran_tick[oid] = tick
        self.enemy_elixir = max(0.0, self.enemy_elixir - cost)
        self._enemy_play_events.append([tick, f'ABILITY:{unit_name}', trigger, 9, round(self.enemy_elixir, 3)])
        return True

    def _track_enemy_abilities(self, alive: dict[int, Any], raw_now: dict[int, Any], tick: int) -> None:
        enemy_casters: list[tuple[int, str, int, int]] = []
        enemy_spawns: list[tuple[int, str, int, int]] = []
        own_victim_buffs: list[tuple[str, int, int]] = []
        enemy_timers = self._enemy_ability_timers()
        for (oid, e) in alive.items():
            own = getattr(e, 'owner', None)
            if own is None:
                continue
            ro = raw_now.get(oid) or {}
            unit = self._entity_name(e, ro, allow_card_fallback=True) or ''
            (x_cur, y_cur) = self._frame(*_xy(getattr(e, 'position', None)))
            if int(own) == self.owner:
                for bnm in self._buff_names_of(e):
                    if bnm in ENEMY_ABILITY_VICTIM_BUFF_TO_CASTERS:
                        own_victim_buffs.append((bnm, x_cur, y_cur))
                continue
            if unit in ENEMY_ABILITY_SPAWN_TO_CASTERS and oid not in self._seen_ab_trigger_oids:
                enemy_spawns.append((oid, unit, x_cur, y_cur))
            sraw = ro.get('stateRaw') if isinstance(ro, Mapping) else None
            tags_i = int(ro.get('tags') or 0) if isinstance(ro, Mapping) and ro.get('tags') is not None else 0
            is_caster_unit = unit in ENEMY_ABILITY_META
            raw_cast_now = sraw is not None and int(sraw) == ST_CASTING and (unit != 'ArcherQueen_EV1_Ranger') or (is_caster_unit and bool(tags_i & TAG_CASTING_ABILITY))
            tinfo = enemy_timers.get(oid)
            prev_timer_ch = self._enemy_ab_prev_charges.get(oid)
            if tinfo is not None and tinfo[0] >= 0:
                self._enemy_ab_prev_charges[oid] = tinfo[0]
            if unit not in ENEMY_ABILITY_META:
                if raw_cast_now or (tinfo is not None and prev_timer_ch is not None and (0 <= tinfo[0] < prev_timer_ch)):
                    self._ability_ran_tick[oid] = tick
                continue
            enemy_casters.append((oid, unit, x_cur, y_cur))
            (_, max_ch) = ENEMY_ABILITY_META[unit]
            if tinfo is not None and 0 <= tinfo[0] <= max_ch:
                (rem_ch, rem_cd_ms) = tinfo
                used_by_timer = max_ch - rem_ch
                already_uses = self._enemy_ab_uses.get(oid, 0)
                if used_by_timer > already_uses:
                    for step_u in range(already_uses, used_by_timer):
                        cast_t = tick
                        if unit == 'BossBandit' and step_u == 0 and (0 < rem_cd_ms <= 3000):
                            cast_t = max(0, tick - int(round((3000 - rem_cd_ms) / float(TICK_MS))))
                        self._record_enemy_ability_cast(oid, unit, cast_t, f'timer:ch={rem_ch},cd={rem_cd_ms}', force=True)
                elif unit == 'BossBandit' and already_uses == 1 and (0 < rem_cd_ms <= 3000):
                    self._ability_ran_tick[oid] = max(0, tick - int(round((3000 - rem_cd_ms) / float(TICK_MS))))
            signal_now = False
            trigger_tag = ''
            if raw_cast_now:
                signal_now = True
                trigger_tag = 'stateRaw:10'
            elif tags_i & TAG_ABILITY_CASTED and self._enemy_ab_uses.get(oid, 0) == 0:
                signal_now = True
                trigger_tag = 'tag:ABILITY_CASTED'
            if unit in ENEMY_ABILITY_FORM_CASTERS:
                signal_now = True
                trigger_tag = trigger_tag or f'form:{unit}'
            sbuffs = ENEMY_ABILITY_SELF_BUFFS.get(unit)
            if sbuffs:
                active_b = self._buff_names_of(e)
                hit_b = active_b & sbuffs
                if hit_b:
                    signal_now = True
                    trigger_tag = f'buff:{next(iter(hit_b))}'
            if unit in ENEMY_ABILITY_CLOAK_CASTERS:
                vis = _val(getattr(getattr(e, 'visibility_state', None), 'phase', ''))
                inv_c = int(ro.get('invisibleCount') or 0) if isinstance(ro, Mapping) else 0
                if vis in ('hidden', 'hiding', 'revealing') or inv_c > 0:
                    signal_now = True
                    trigger_tag = trigger_tag or 'cloak'
            prev_xy = self._enemy_prev_xy.get(oid)
            if prev_xy is not None and unit == 'MegaMinionHero':
                dx = abs(x_cur - prev_xy[0])
                dy = abs(y_cur - prev_xy[1])
                if dx * dx + dy * dy > 2500 * 2500:
                    signal_now = True
                    trigger_tag = trigger_tag or 'teleport'
            self._enemy_prev_xy[oid] = (x_cur, y_cur)
            prev_active = self._enemy_ab_signal_active.get(oid, False)
            self._enemy_ab_signal_active[oid] = signal_now
            if signal_now:
                if max_ch == 1 or not prev_active:
                    self._record_enemy_ability_cast(oid, unit, tick, trigger_tag)

        def _match_caster(cand_names: tuple[str, ...], sx: int, sy: int) -> tuple[int, str] | None:
            best: tuple[int, int, str] | None = None
            for (coid, cunit, cx, cy) in enemy_casters:
                if cunit not in cand_names:
                    continue
                (_, max_ch) = ENEMY_ABILITY_META[cunit]
                if self._enemy_ab_uses.get(coid, 0) >= max_ch:
                    continue
                d2 = (cx - sx) ** 2 + (cy - sy) ** 2
                if best is None or d2 < best[0]:
                    best = (d2, coid, cunit)
            return (best[1], best[2]) if best is not None else None
        for (sp_oid, sp_name, sx, sy) in enemy_spawns:
            self._seen_ab_trigger_oids.add(sp_oid)
            cands = ENEMY_ABILITY_SPAWN_TO_CASTERS[sp_name]
            fam = cands[0]
            matched = _match_caster(cands, sx, sy)
            if matched is not None:
                self._record_enemy_ability_cast(matched[0], matched[1], tick, f'spawn:{sp_name}')
            else:
                (cost, _) = ENEMY_ABILITY_META.get(fam, (0.0, 1))
                fam_recent = tick - self._enemy_ab_family_last_tick.get(fam, -999) <= 20
                caster_recent = any((cunit in cands and tick - self._enemy_ab_last_tick.get(coid, -999) <= 20 for (coid, cunit, _, _) in enemy_casters))
                if cost > 0.0 and (not fam_recent) and (not caster_recent):
                    self._enemy_ab_family_last_tick[fam] = tick
                    self.enemy_elixir = max(0.0, self.enemy_elixir - cost)
                    self._enemy_play_events.append([tick, f'ABILITY:{fam}', f'spawn_post:{sp_name}', 9, round(self.enemy_elixir, 3)])
        for (bnm, vx, vy) in own_victim_buffs:
            cands = ENEMY_ABILITY_VICTIM_BUFF_TO_CASTERS[bnm]
            matched = _match_caster(cands, vx, vy)
            if matched is not None:
                self._record_enemy_ability_cast(matched[0], matched[1], tick, f'victim_buff:{bnm}')

    def _reconcile_spend_guard(self, tick: int, now: float, hand_ids: list[int | None], elixir_raw: float | None, bridge_pend_slots: set[int] | None=None) -> None:
        self._guard_events = []
        if not self.spend_guard:
            self._guard_cards.clear()
            self._guard_abilities.clear()
            self._guard_last_bal = None
            self._guard_reserved = 0.0
            return
        amount = 0
        if elixir_raw is not None:
            bal = float(elixir_raw)
            if self._guard_last_bal is not None:
                (prev_tick, prev_bal) = self._guard_last_bal
                dt = tick - prev_tick
                if 0 < dt <= 10 and prev_bal - bal > 0.4:
                    bar = self._bar_ms(tick)
                    gain = min(max(0.0, 10.0 - prev_bal), dt * 500.0 / bar)
                    spend = prev_bal - bal + gain
                    if abs(spend - round(spend)) < 0.36:
                        amount = int(round(spend))
            self._guard_last_bal = (tick, bal)
        else:
            self._guard_last_bal = None
        acked: set[int] = set()
        for g in self._guard_cards:
            sl = int(g['slot'])
            cur_cid = hand_ids[sl] if 0 <= sl < 4 else None
            if cur_cid is not None and cur_cid > 0 and (cur_cid != g['cid']):
                acked.add(id(g))
                self._guard_events.append([sl, int(g['cid']), tick - int(g['tick']), 'replacement'])
                amount = max(0, amount - int(round(g['cost'])))
        if amount > 0:
            cands: list[tuple[int, int | None, int | None]] = []
            for g in self._guard_cards:
                if id(g) not in acked and 20 <= tick - g['tick'] <= 40 and (g['cost'] > 0):
                    cands.append((int(round(g['cost'])), id(g), None))
            for (src, a) in self._guard_abilities.items():
                if 20 <= tick - a['tick'] <= 32 and a['cost'] > 0:
                    cands.append((int(round(a['cost'])), None, src))
            matches = [c for c in cands if c[0] == amount]
            if len(matches) == 1:
                (_, gid, src) = matches[0]
                if gid is not None:
                    acked.add(gid)
                    g_hit = next((g for g in self._guard_cards if id(g) == gid), None)
                    if g_hit is not None:
                        self._guard_events.append([int(g_hit['slot']), int(g_hit['cid']), tick - int(g_hit['tick']), 'debit'])
                elif src is not None:
                    a_hit = self._guard_abilities.pop(src, None)
                    if a_hit is not None:
                        self._guard_events.append(['ab', int(src), tick - int(a_hit['tick']), 'debit'])
        obs_gap = self._frame_gap.get('ticks')
        clean_cadence = obs_gap is None or int(obs_gap) <= 8
        kept_cards: list[dict[str, Any]] = []
        for g in self._guard_cards:
            if id(g) in acked:
                continue
            age = tick - int(g['tick'])
            sl = int(g['slot'])
            hard_expired = g['tick'] > tick or age >= SPEND_GUARD_TIMEOUT_TICKS or now - g['now'] >= SPEND_GUARD_TIMEOUT_S
            orphan_expired = bridge_pend_slots is not None and sl not in bridge_pend_slots and clean_cadence and (amount == 0) and (age >= self._guard_orphan_ticks)
            if hard_expired or orphan_expired:
                reason = 'timeout' if hard_expired else 'orphan_timeout'
                self._guard_events.append([sl, int(g['cid']), age, reason])
                if g['tick'] <= tick:
                    self._guard_failed_taps += 1
                    self._guard_last_failed = {'slot': sl, 'cid': int(g['cid']), 'sent_tick': int(g['tick']), 'cleared_tick': tick, 'age': age, 'reason': reason}
                continue
            kept_cards.append(g)
        self._guard_cards = kept_cards
        self._guard_abilities = {src: a for (src, a) in self._guard_abilities.items() if a['tick'] <= tick and tick - a['tick'] < ABILITY_HOLD_TIMEOUT_TICKS and (now - a['now'] < ABILITY_HOLD_TIMEOUT_S)}

    def _encode(self, obs: Any) -> tuple[np.ndarray, np.ndarray, list[Any], list[float]]:
        o = np.zeros(SEAT_INTS, dtype=np.int32)
        p = self.owner
        tick = int(obs.tick)
        now = time.monotonic()
        elapsed = self._elapsed_ms(tick)
        me = next((pl for pl in obs.players if int(pl.owner) == p), None)
        foe = next((pl for pl in obs.players if int(pl.owner) != p), None)
        rp = self._raw_player()
        hand_raw = {int(h.get('handIndex', -1)): h for h in rp.get('hand') or ()}
        deck_raw = sorted(rp.get('deck') or (), key=lambda d: int(d.get('deckSlot', 0)))
        evo = self._own_evo_counts(hand_raw, deck_raw)
        self.evo_source = 'counted' if evo else 'none'
        for d in deck_raw:
            param = int(d.get('cardParameter') or 0)
            if param & 524288:
                evo[int(d.get('deckSlot', -1))] = {'progress': max(0, (param >> 7 & 7) - 1), 'ready': bool(param & 1)}
                self.evo_source = 'parameter'
        for st in getattr(me, 'evolution_runtime_states', ()) or ():
            (ds, prog) = (getattr(st, 'deck_slot', None), getattr(st, 'deployments_in_cycle', None))
            if ds is not None and prog is not None and (getattr(st, 'ready', None) is not None):
                evo[int(ds)] = {'progress': int(prog), 'ready': bool(st.ready)}
                self.evo_source = 'game'
        for (ds, st) in self.own_evo.items():
            if ds in evo:
                st['progress'] = st['need'] if evo[ds]['ready'] else min(st['need'] - 1, max(0, evo[ds]['progress']))
        elixir_raw = getattr(me, 'elixir_exact', None)
        elixir = float(elixir_raw or 0.0)
        o[H['tick']] = tick
        o[H['result']] = 0
        o[H['elixir']] = int(round(min(10.0, elixir) * ELIXIR_SCALE))
        o[H['crowns']] = int(getattr(me, 'crowns', 0) or 0)
        o[H['crowns_enemy']] = int(getattr(foe, 'crowns', 0) or 0)
        costs_meta = list((getattr(me, 'metadata', None) or {}).get('hand_costs') or ())
        sorted_hand_idxs = sorted((k for k in hand_raw if 0 <= k < 4))
        pos_by_slot = {sl: pos for (pos, sl) in enumerate(sorted_hand_idxs)}
        hand_ids: list[int | None] = [None] * 4
        hand_costs: list[float] = [0.0] * 4
        for k in range(4):
            h = hand_raw.get(k)
            cid = int(h['cardId']) if h and h.get('cardId') else None
            hand_ids[k] = cid
            cost = h.get('cost') if h else None
            by_screen_slot = 'hand_cards_by_slot' in (getattr(me, 'metadata', None) or {})
            meta_pos = k if by_screen_slot else pos_by_slot.get(k, k)
            if cid is not None and cost is None and (meta_pos < len(costs_meta)):
                cost = costs_meta[meta_pos]
            if (cost is None or float(cost) <= 0) and cid is not None:
                ncid = self._normalize_card_id(cid)
                cost = self.card_costs.get(ncid, 0) if ncid is not None else 0
            hand_costs[k] = float(cost) if cost is not None and float(cost) >= 0 else 0.0
        pend = [pa for pa in getattr(obs, 'pending_actions', ()) or () if getattr(getattr(pa, 'action', None), 'hand_slot', None) is not None]
        pend_cards = {int(pa.action.hand_slot): getattr(pa.action, 'card_id', None) for pa in pend}
        bridge_pend_slots = set(pend_cards)
        self._reconcile_spend_guard(tick, now, hand_ids, elixir_raw, bridge_pend_slots)
        guard_by_slot = {int(g['slot']): g for g in self._guard_cards} if self.spend_guard else {}
        guard_pend_slots = set(guard_by_slot.keys())
        pend_slots = bridge_pend_slots | guard_pend_slots
        reserved = 0.0
        for k in range(4):
            h = hand_raw.get(k)
            cid = hand_ids[k]
            o[H['hand_card'] + k] = self._card_vid(cid)
            o[H['hand_cost'] + k] = int(round(hand_costs[k]))
            o[H['hand_pending'] + k] = 1 if k in pend_slots else 0
            param = h.get('cardParameter') if h else None
            slot_type = _slot_flags(param)
            form = 0
            if slot_type & 2:
                form = 2
            elif slot_type & 1:
                ev = evo.get(int(h.get('deckSlot', -1))) if h else None
                form = 1 if ev is None or ev.get('ready') else 0
            o[H['hand_form'] + k] = form
            if k in pend_slots:
                g_hit = guard_by_slot.get(k)
                (p_cid, p_cost) = (self._normalize_card_id(pend_cards.get(k)), hand_costs[k])
                if p_cid and p_cid != self._normalize_card_id(cid):
                    p_cost = float(self.card_costs.get(p_cid, p_cost) or p_cost)
                reserved += float(g_hit['cost']) if g_hit is not None and g_hit['cost'] > 0 else p_cost
        if self.spend_guard and self.ability_hold:
            reserved += sum((float(a['cost']) for a in self._guard_abilities.values()))
        self._guard_reserved = reserved
        avail_elixir = max(0.0, elixir - reserved) if self.spend_guard else elixir
        self._guard_info = {'bridge_slots': sorted(bridge_pend_slots), 'extra_slots': sorted(pend_slots - bridge_pend_slots), 'held': [[int(g['slot']), int(g['cid']), int(round(g['cost'])), tick - int(g['tick'])] for g in self._guard_cards], 'released': list(self._guard_events), 'failed_taps': self._guard_failed_taps, 'last_failed': self._guard_last_failed, 'effective': round(avail_elixir, 4), 'bridge_effective': (getattr(obs.action_mask, 'reasons', None) or {}).get('effective_elixir')}
        changed_slots = [k for k in range(4) if hand_ids[k] is not None and hand_ids[k] != self.hand_prev[k]]
        if changed_slots and self.last_tick is not None:
            refill_t = tick
            matched_exec: list[int] = []
            for k in changed_slots:
                exec_t = self._last_pend_exec.get(k)
                if exec_t is not None and self.last_tick < exec_t <= tick:
                    matched_exec.append(exec_t)
            if matched_exec:
                refill_t = max(matched_exec)
            elif tick - self.last_tick > 1:
                refill_t = tick - min(2, (tick - self.last_tick) // 2)
            self.last_refill_tick = refill_t
        self.hand_prev = list(hand_ids)
        o[H['hand_refill_ms']] = max(0, self._refill_cooldown_ms(tick) - (tick - self.last_refill_tick) * TICK_MS)
        next_pend_exec: dict[int, int] = {}
        for pa in pend:
            sl_p = int(pa.action.hand_slot)
            ex_p = getattr(pa, 'expected_execution_tick', None)
            if ex_p is not None:
                next_pend_exec[sl_p] = int(ex_p) + 1
        if self.spend_guard:
            for g in self._guard_cards:
                next_pend_exec.setdefault(int(g['slot']), int(g['tick']) + PLAY_DELAY_TICKS + 1)
        self._last_pend_exec = next_pend_exec
        o[H['elixir_reserved']] = int(round(min(10.0, reserved) * ELIXIR_SCALE))
        nxt = getattr(me, 'next_card', None)
        o[H['next_card']] = self._card_vid(nxt)
        cycle = [int(c) for c in getattr(me, 'cycle', ()) or ()]
        for k in range(4):
            o[H['queue'] + k] = self._card_vid(cycle[k]) if k < len(cycle) else -1
        if not cycle and nxt is not None:
            o[H['queue']] = self._card_vid(nxt)
        for i in range(8):
            d = deck_raw[i] if i < len(deck_raw) else None
            cid = int(d['cardId']) if d and d.get('cardId') else None
            o[H['deck'] + i] = self._card_vid(cid)
            param = int(d.get('cardParameter') or 0) if d else 0
            flags = _slot_flags(param)
            o[H['deck_slot'] + i] = flags
            ev = evo.get(int(d.get('deckSlot', i))) if d else None
            o[H['deck_evolution'] + i] = int(ev.get('progress', 0) or 0) if ev and flags & 1 else 0
            o[H['deck_level'] + i] = self.L.level
        for i in range(8):
            o[H['enemy_seen'] + i] = self.enemy_seen[i] if i < len(self.enemy_seen) else -1
            ev = self.enemy_evo.get(self.enemy_seen_card[i]) if i < len(self.enemy_seen_card) else None
            o[H['enemy_seen_evolution'] + i] = ev['progress'] if ev else -1
            o[H['enemy_seen_evolution_need'] + i] = ev['need'] if ev else 0
        raw_objs = self._raw_objects()
        (eff_towers, promoted_tower_eids) = self._promote_s90_towers(obs, raw_objs)
        non_tower_entities = [e for e in getattr(obs, 'entities', ()) or () if int(getattr(e, 'entity_id', 0) or 0) not in promoted_tower_eids]
        tw: dict[tuple[int, int], Any] = {}
        for t in eff_towers:
            side = 0 if int(t.owner) == p else 1
            (x, _) = self._frame(*_xy(t.position))
            slot = 0 if t.tower_kind == 'king' else 1 if x < 9000 else 2
            tw[side, slot] = t
        hp_scale_king = 1.0
        hp_scale_princess = 1.0
        hp_scale_card = 1.0
        if self.auto_hp_scale:
            ref_king = tw.get((0, 0)) or tw.get((1, 0))
            live_king = int(getattr(ref_king, 'max_hitpoints', 0) or 0) if ref_king is not None else 0
            if live_king > 0 and abs(live_king - self._target_king_hp) > 20:
                live_lvl = _infer_king_level(live_king)
                if live_lvl is not None and live_lvl != self.L.level:
                    hp_scale_king = float(self._target_king_hp) / float(_king_max_hp(live_lvl))
                    hp_scale_princess = float(_tower_mult(self.L.level)) / float(_tower_mult(live_lvl))
                    hp_scale_card = float(_card_mult(self.L.level)) / float(_card_mult(live_lvl))
                else:
                    fallback = max(0.25, min(4.0, float(self._target_king_hp) / float(live_king)))
                    hp_scale_king = hp_scale_princess = hp_scale_card = fallback
        self._hp_scale = hp_scale_card
        self._hp_scale_king = hp_scale_king
        self._hp_scale_princess = hp_scale_princess
        bridge_total_crowns = int(getattr(me, 'crowns', 0) or 0) + int(getattr(foe, 'crowns', 0) or 0)
        for side in (0, 1):
            for slot in range(3):
                t = tw.get((side, slot))
                base = H['towers'] + side * 6 + slot * 2
                t_scale = hp_scale_king if slot == 0 else hp_scale_princess
                if t is not None:
                    mhp_raw = int(t.max_hitpoints)
                    if mhp_raw > 0:
                        self._tower_max_hp[side, slot] = mhp_raw
                        self._tower_ever_seen.add((side, slot))
                    o[base] = _scale_hp(max(0, int(t.hitpoints)), t_scale)
                    o[base + 1] = _scale_hp(mhp_raw, t_scale)
                elif (side, slot) in self._tower_max_hp:
                    o[base] = 0
                    o[base + 1] = _scale_hp(self._tower_max_hp[side, slot], t_scale)
        if tw:
            own_k_down = self._is_tower_down(tw, 0, 0, bridge_total_crowns)
            foe_k_down = self._is_tower_down(tw, 1, 0, bridge_total_crowns)
            own_p_down = sum((1 for sl in (1, 2) if self._is_tower_down(tw, 0, sl, bridge_total_crowns)))
            foe_p_down = sum((1 for sl in (1, 2) if self._is_tower_down(tw, 1, sl, bridge_total_crowns)))
            o[H['crowns']] = 3 if foe_k_down else foe_p_down
            o[H['crowns_enemy']] = 3 if own_k_down else own_p_down
        o[H['decision_ticks']] = DECISION_TICKS
        o[H['play_delay_ticks']] = PLAY_DELAY_TICKS
        o[H['seat']] = p
        o[H['episode_step']] = self.steps
        o[H['time_ms']] = elapsed
        overtime = elapsed >= REGULATION_MS
        o[H['section']] = 1 if overtime else 0
        o[H['section_type']] = 1 if overtime else 0
        rem = None if self.section_clock else getattr(getattr(obs, 'time', None), 'remaining_ms', None)
        o[H['section_left_ms']] = int(rem) if rem is not None else max(0, (OVERTIME_END_MS if overtime else REGULATION_MS) - elapsed)
        o[H['full_bar_ms']] = self._bar_ms(tick)
        o[H['overtime']] = 1 if overtime else 0
        playable_any = any(list(getattr(obs.action_mask, 'hand_slots', ()) or ()))
        o[H['play_open_in_ticks']] = 0 if playable_any or tick >= START_COOLDOWN_TICKS else max(0, START_COOLDOWN_TICKS - tick)
        o[H['last_refusal']] = o[H['last_run_refusal']] = o[H['illegal']] = o[H['last_ability_run_refusal']] = 0
        own_live_by_cid: dict[int, list[tuple[int, int]]] = {}
        for _oe in non_tower_entities:
            if int(getattr(_oe, 'owner', -1)) != self.owner:
                continue
            _oid_o = getattr(_oe, 'entity_id', None)
            _ro_o = raw_objs.get(_oid_o)
            _un_o = self._entity_name(_oe, _ro_o, allow_card_fallback=True)
            _cid_o = self._real_card_id(_oe, _ro_o, _un_o)
            if _cid_o is not None:
                (_ox, _oy) = self._frame(*_xy(getattr(_oe, 'position', None)))
                own_live_by_cid.setdefault(int(_cid_o), []).append((_ox, _oy))

        def _own_already_landed(cid_chk: int | None, px_c: int, py_c: int, rem_t_c: int) -> bool:
            if cid_chk is not None and rem_t_c <= 4:
                for (ox, oy) in own_live_by_cid.get(int(cid_chk), ()):
                    if (ox - px_c) ** 2 + (oy - py_c) ** 2 <= 2500 ** 2:
                        return True
            return False
        merged_pend: list[tuple[int, int, int, int]] = []
        seen_pend_slots: set[int] = set()
        for pa in pend:
            a = pa.action
            sl = int(a.hand_slot)
            seen_pend_slots.add(sl)
            exp_t = int(pa.expected_execution_tick)
            if tick - exp_t > self._guard_pending_max_ticks - PLAY_DELAY_TICKS:
                continue
            raw_rem = exp_t - tick
            g_hit = guard_by_slot.get(sl)
            cid_p = g_hit['cid'] if g_hit is not None else getattr(a, 'card_id', None) or (hand_ids[sl] if 0 <= sl < 4 else None)
            vid = self._card_vid(cid_p)
            tg = getattr(a, 'target_grid', None)
            (px, py) = self._frame((int(tg[0]) + 0.5) * 1000.0, (int(tg[1]) + 0.5) * 1000.0) if tg is not None else (0, 0)
            if _own_already_landed(cid_p, px, py, raw_rem):
                continue
            merged_pend.append((vid, px, py, max(1, raw_rem)))
        if self.spend_guard:
            for g in self._guard_cards:
                if g['slot'] in seen_pend_slots:
                    continue
                if tick - int(g['tick']) > self._guard_pending_max_ticks:
                    continue
                raw_rem = int(g['tick']) + PLAY_DELAY_TICKS - tick
                vid = self._card_vid(g['cid'])
                (px, py) = self._frame((int(g['col']) + 0.5) * 1000.0, (int(g['row']) + 0.5) * 1000.0)
                if _own_already_landed(g['cid'], px, py, raw_rem):
                    continue
                merged_pend.append((vid, px, py, max(1, raw_rem)))
        o[H['pending_count']] = min(4, len(merged_pend))
        for r in range(4):
            b = H['pending'] + r * 4
            if r < len(merged_pend):
                (o[b], o[b + 1], o[b + 2], o[b + 3]) = merged_pend[r]
            else:
                o[b] = -1
        ents = {getattr(e, 'entity_id', None): e for e in non_tower_entities}
        states = list(getattr(me, 'ability_runtime_states', ()) or ())
        equipped_slots: list[tuple[int, str]] = []
        for d in deck_raw:
            dcid = self._normalize_card_id(d.get('cardId'))
            if dcid is None:
                continue
            dflags = _slot_flags(int(d.get('cardParameter') or 0))
            if dflags & 2 and self.T['hero_carrier'].get(dcid):
                equipped_slots.append((dcid, str(self.T['hero_carrier'][dcid])))
            elif dcid in self.T['champ_unit']:
                equipped_slots.append((dcid, str(self.T['champ_unit'][dcid])))
            if len(equipped_slots) >= 2:
                break
        slot_rt: list[Any] = [None, None]
        used_st: set[int] = set()
        for (k, (eq_cid, _)) in enumerate(equipped_slots):
            for (idx_st, st) in enumerate(states):
                if idx_st in used_st:
                    continue
                attrs = getattr(st, 'attributes', None)
                scid = self._normalize_card_id(attrs.get('source_card_id')) if isinstance(attrs, Mapping) else None
                if scid == eq_cid:
                    slot_rt[k] = st
                    used_st.add(idx_st)
                    break
        for (idx_st, st) in enumerate(states):
            if idx_st in used_st:
                continue
            for k in range(2):
                if slot_rt[k] is None:
                    slot_rt[k] = st
                    used_st.add(idx_st)
                    break
        self._slot_ab_src = [None, None]
        for k in range(2):
            b = H['ability'] + k * 6
            o[b] = o[b + 1] = -1
            o[b + 4] = -1
            st = slot_rt[k]
            eq = equipped_slots[k] if k < len(equipped_slots) else None
            if st is None and eq is None:
                continue
            src = getattr(st, 'source_entity', None) if st is not None else None
            ent = ents.get(src) if src is not None else None
            src_oid = int(src or 0) if src is not None else 0
            if src_oid > 0:
                self._slot_ab_src[k] = src_oid
            champ_name: str | None = None
            if ent is not None:
                champ_name = self._entity_name(ent, raw_objs.get(src_oid), allow_card_fallback=True)
            if not champ_name and st is not None:
                attrs = getattr(st, 'attributes', None)
                if isinstance(attrs, Mapping):
                    scid = self._normalize_card_id(attrs.get('source_card_id'))
                    if scid is not None:
                        champ_name = self.T['hero_carrier'].get(scid) or self.T['champ_unit'].get(scid)
            if not champ_name and eq is not None:
                champ_name = eq[1]
            o[b] = self._vid(champ_name) if champ_name else -1
            o[b + 1] = self._sid(src) if ent is not None else -1
            ph = _val(getattr(st, 'phase', '')) if st is not None else ''
            cost = getattr(st, 'elixir_cost', None) if st is not None else None
            attrs = getattr(st, 'attributes', None) if st is not None else None
            native_btn = attrs.get('button_state') if isinstance(attrs, Mapping) else None
            if ent is None:
                o[b + 2] = AB_ABSENT
            elif isinstance(native_btn, int) and native_btn in VALID_AB_BUTTON_STATES:
                if native_btn == AB_READY and cost is not None and (avail_elixir < float(cost)):
                    o[b + 2] = AB_NO_ELIXIR
                else:
                    o[b + 2] = native_btn
            elif ph in ('casting', 'active'):
                o[b + 2] = AB_CASTING
            elif ph == 'cooldown':
                o[b + 2] = AB_COOLDOWN
            elif ph == 'exhausted':
                o[b + 2] = AB_NO_CHARGES
            elif cost is not None and avail_elixir < float(cost):
                o[b + 2] = AB_NO_ELIXIR
            elif st is not None and (getattr(st, 'available', False) or ph == 'ready'):
                o[b + 2] = AB_READY
            else:
                o[b + 2] = AB_DEPLOYING
            o[b + 3] = int(getattr(st, 'remaining_cooldown_ms', 0) or 0) if st is not None and ent is not None else 0
            pa_ab = self._pending_abilities.get(k)
            ab_exec_tick = int(pa_ab['run_tick']) if pa_ab is not None and pa_ab['src'] == src_oid and (int(pa_ab['run_tick']) <= tick) else tick
            ch = getattr(st, 'charges', None) if st is not None else None
            if ch is not None:
                ch_i = int(ch)
                o[b + 4] = ch_i
                self._last_ab_charges[k] = ch_i
                if ent is not None:
                    prev_ch = self._last_ab_src_charges.get(src_oid)
                    if prev_ch is not None and ch_i < prev_ch:
                        self._ability_ran_tick[src_oid] = ab_exec_tick
                    self._last_ab_src_charges[src_oid] = ch_i
            else:
                o[b + 4] = self._last_ab_charges.get(k, -1)
            if ent is not None and o[b + 2] in (AB_CASTING, AB_COOLDOWN, AB_NO_CHARGES) and (src_oid not in self._ability_ran_tick):
                if ph in ('casting', 'active', 'exhausted') or o[b + 3] > 0:
                    self._ability_ran_tick[src_oid] = ab_exec_tick
            rem_ab = 0
            if pa_ab is not None:
                executed = ent is None or pa_ab['src'] != src_oid or tick >= pa_ab['run_tick'] or (tick < pa_ab['sent_tick']) or (o[b + 2] in (AB_CASTING, AB_COOLDOWN, AB_NO_CHARGES)) or (ch is not None and pa_ab.get('charges_before') is not None and (int(ch) < int(pa_ab['charges_before'])))
                if executed:
                    if ent is not None and pa_ab['src'] == src_oid and (o[b + 2] in (AB_CASTING, AB_COOLDOWN, AB_NO_CHARGES)):
                        self._ability_ran_tick.setdefault(src_oid, ab_exec_tick)
                    del self._pending_abilities[k]
                else:
                    rem_ab = max(0, int(pa_ab['run_tick']) - tick)
            o[b + 5] = rem_ab
        o[H['enemy_play_count']] = self.enemy_play_total
        o[H['enemy_elixir']] = int(round(self.enemy_elixir * ELIXIR_SCALE))
        for r in range(8):
            b = H['enemy_play'] + r * 9
            if r < len(self.enemy_plays):
                pl = self.enemy_plays[-1 - r]
                hidden = bool(pl.get('hidden'))
                (o[b], o[b + 1], o[b + 2]) = (-1, -1, -1) if hidden else (pl['vid'], pl['cast'], pl['form'])
                o[b + 3] = max(1, tick - pl['tick'])
                (o[b + 4], o[b + 5]) = (pl['x'], pl['y'])
                o[b + 6] = pl['kind']
                o[b + 7] = 0 if hidden else pl['flags']
                o[b + 8] = tick - pl['point_tick'] if pl['point_tick'] is not None else -1
            else:
                o[b] = -1
                o[b + 1] = -1
        chars: list[Any] = []
        others: list[Any] = []
        self._not_yet_there: set[int] = set()
        for e in non_tower_entities:
            eoid = int(getattr(e, 'entity_id', 0) or 0)
            ero = raw_objs.get(eoid) or {}
            enm = self._entity_name(e, ero, allow_card_fallback=False)
            okind = self._resolve_obj_kind(e, ero, enm)
            if okind == KIND_CHAR:
                if ero.get('stateRaw') == ST_WAITING_TO_DEPLOY and getattr(e, 'owner', None) is not None and (int(e.owner) != self.owner):
                    self._not_yet_there.add(eoid)
                    continue
                chars.append(e)
            elif okind in (KIND_PROJ, KIND_AREA):
                others.append(e)
        chars.sort(key=lambda e: int(getattr(e, 'entity_id', 0) or 0))
        others.sort(key=lambda e: -int(getattr(e, 'entity_id', 0) or 0))
        rows = [(t, 'tower') for t in eff_towers] + [(e, 'char') for e in chars] + [(e, 'other') for e in others]
        n = 0
        new_pos: dict[Any, tuple[int, int, int]] = {}
        live_buildings: list[tuple[int, int, int]] = []
        for (ent, what) in rows:
            if n >= MAX_ENT:
                o[H['entity_overflow']] += 1
                continue
            r = self._entity_row(ent, what, obs, ents, eff_towers, tw, bridge_total_crowns, raw_objs, new_pos, tick)
            if r is None:
                continue
            o[HEADER + n * ENT:HEADER + (n + 1) * ENT] = r
            if what == 'char' and int(r[E['flags']]) & F_BUILDING:
                rid = int(r[E['row']])
                bnm = self.L.names[rid] if 0 <= rid < len(self.L.names) else ''
                live_buildings.append((int(r[E['x']]), int(r[E['y']]), _bld_footprint(bnm)))
            n += 1
        if n > 0 and self.lag_ticks > 0.0:
            pos_by_sid: dict[int, tuple[int, int]] = {}
            for i in range(n):
                eb = HEADER + i * ENT
                pos_by_sid[int(o[eb + E['id']])] = (int(o[eb + E['x']]), int(o[eb + E['y']]))
            for i in range(n):
                eb = HEADER + i * ENT
                tsid = int(o[eb + E['target']])
                if tsid >= 0 and tsid in pos_by_sid:
                    (o[eb + E['target_x']], o[eb + E['target_y']]) = pos_by_sid[tsid]
        o[H['entity_count']] = n
        self.prev_pos = new_pos
        next_hist: dict[Any, deque[tuple[int, int, int]]] = {}
        for (k, v) in new_pos.items():
            dq = self._pos_hist.get(k)
            if dq is None:
                dq = deque(maxlen=8)
            if not dq or dq[-1][2] != v[2]:
                dq.append(v)
            else:
                dq[-1] = v
            next_hist[k] = dq
        self._pos_hist = next_hist
        mask = self._mask(obs, me, hand_ids, hand_costs, pend_slots, avail_elixir, tw, tuple(live_buildings), hand_raw, bridge_total_crowns)
        return (o, mask, hand_ids, hand_costs)

    def _buffs(self, ent: Any) -> tuple[list[tuple[int, int, int]], int, int, int]:
        T = self.T
        (slots, flags) = ([], 0)
        (boost_sp, slow_sp) = (100, 0)
        (boost_hs, slow_hs) = (100, 0)
        no_move_any = False
        no_attack_any = False
        for ef in getattr(ent, 'effect_states', ()) or ():
            eid = str(getattr(ef, 'effect_id', '') or '')
            info = None
            if eid.startswith('buff:'):
                try:
                    info = T['buff'].get(int(eid[5:]))
                except ValueError:
                    info = None
            if info is None:
                attrs = getattr(ef, 'attributes', None)
                aname = attrs.get('effect_name') if isinstance(attrs, Mapping) else None
                info = T['buff_by_name'].get(aname or eid)
            name = info['name'] if info else eid
            bid = self.buff_vocab.get(name)
            rem = getattr(ef, 'remaining_ms', None)
            ms = int(rem) if rem is not None else -1
            if info:
                sv = int(info['speed'])
                hv = int(info['hit'])
                if sv >= 1:
                    boost_sp = max(boost_sp, sv)
                elif sv < 0:
                    slow_sp = max(slow_sp, -sv)
                if hv >= 1:
                    boost_hs = max(boost_hs, hv)
                elif hv < 0:
                    slow_hs = max(slow_hs, -hv)
                if info['no_move']:
                    no_move_any = True
                if info['no_attack']:
                    no_attack_any = True
                if info['clone']:
                    flags |= F_CLONE
                if info.get('invisible'):
                    flags |= F_INVISIBLE
                group = 0 if info['lock'] else 1 if info['slow'] else 2 if ms >= 0 else 3
            else:
                group = 2 if ms >= 0 else 3
            if bid is not None:
                slots.append((group, bid, ms))
        slots.sort(key=lambda s: s[0])
        keep_sp = max(min(100 - slow_sp, 100), 0)
        keep_hs = max(min(100 - slow_hs, 100), 0)
        sp = 0 if no_move_any else boost_sp * keep_sp // 100
        hs = 0 if no_attack_any else boost_hs * keep_hs // 100
        return (slots, sp, hs, flags)

    @staticmethod
    def _deploying_now(ent: Any, ro: Mapping[str, Any]) -> bool:
        runtime = getattr(ent, 'deployment_runtime', None)
        return bool(ro.get('deploying') or ro.get('stateRaw') == ST_DEPLOYING or (ro.get('deployRemainingMs') or 0) > 0 or (isinstance(runtime, Mapping) and (runtime.get('remaining_native_ms') or runtime.get('remaining_ms') or 0) > 0))

    def _tunnel_emerged(self, ent: Any, ro: Mapping[str, Any], unit: str | None) -> bool:
        vis = _val(getattr(getattr(ent, 'visibility_state', None), 'phase', ''))
        return unit in ('Miner', 'GoblinDrill', 'GoblinDrill_EV1') and vis != 'burrowed' and (ro.get('visibilityState') != 'burrowed') and (ro.get('stateRaw') != ST_SPAWN_PATHFIND) and (self._deploying_now(ent, ro) or ro.get('stateRaw') == ST_ATTACKING)

    def _is_tunneling_char(self, oid: int, name: str | None, side: int, x: int, y: int, dx: int, dy: int, dep_ms: int, sraw: Any, vis: str) -> bool:
        if vis == 'burrowed' or name in TUNNEL_TRAIL_UNITS:
            self._tunnel_active.add(oid)
            return True
        if name not in ('Miner', 'GoblinDrill', 'GoblinDrill_EV1') or oid in self._tunnel_surfaced:
            return False
        sraw_i = int(sraw) if sraw is not None else None
        if dep_ms > 0 or sraw_i in (ST_DEPLOYING, ST_ATTACKING):
            self._tunnel_surfaced.add(oid)
            self._tunnel_active.discard(oid)
            return False
        spd_5t = math.hypot(dx, dy)
        if sraw_i == ST_SPAWN_PATHFIND or spd_5t >= 1100.0:
            self._tunnel_active.add(oid)
            return True
        near_king = y >= 24500 if side == 1 else y <= 7500
        if near_king and sraw_i in (None, ST_STANDING, ST_MOVING):
            self._tunnel_active.add(oid)
            return True
        if oid in self._tunnel_active:
            if spd_5t >= 450.0 or (dx == 0 and dy == 0):
                return True
            self._tunnel_surfaced.add(oid)
            self._tunnel_active.discard(oid)
        return False

    def _entity_row(self, ent: Any, what: str, obs: Any, ents: dict, eff_towers: list[Any], tw: dict, total_crowns: int, raw_objs: dict, new_pos: dict, tick: int) -> np.ndarray | None:
        T = self.T
        r = np.zeros(ENT, dtype=np.int32)
        p = self.owner
        oid = int(getattr(ent, 'entity_id', 0) or 0)
        key = ('t', oid) if what == 'tower' else oid
        own = getattr(ent, 'owner', None)
        side = 2 if own is None else 0 if int(own) == p else 1
        (x, y) = self._frame(*_xy(getattr(ent, 'position', None)))
        ro = raw_objs.get(oid) or {}
        r[E['id']] = self._sid(key)
        r[E['side']] = side
        (r[E['x']], r[E['y']]) = (x, y)
        r[E['level']] = self.L.level
        r[E['ability_ticks']] = -1
        r[E['target']] = -1
        for k in ('buff_0', 'buff_1', 'buff_2'):
            r[E[k]] = -1
        hist = self._pos_hist.get(key)
        cands = list(hist) if hist else []
        prev_last = self.prev_pos.get(key)
        if prev_last is not None and (not cands or cands[-1] != prev_last):
            cands.append(prev_last)
        best_prev = None
        best_key = None
        for (px, py, pt) in cands:
            dt = tick - pt
            if 1 <= dt <= 15:
                sc = (abs(dt - DECISION_TICKS), dt)
                if best_key is None or sc < best_key:
                    best_key = sc
                    best_prev = (px, py, pt)
        prev = best_prev
        if prev is not None:
            dt = tick - prev[2]
            scale = float(DECISION_TICKS) / float(dt)
            r[E['dx']] = int(round((x - prev[0]) * scale))
            r[E['dy']] = int(round((y - prev[1]) * scale))
        new_pos[key] = (x, y, tick)
        card_id = self._real_card_id(ent, ro, ro.get('name') if isinstance(ro, dict) else None)
        if what in ('tower', 'char'):
            atk = getattr(ent, 'attack_state', None)
            phase = _val(getattr(atk, 'phase', '')) if atk is not None else ''
            hit_ms = T['hit_ms'].get(int(card_id)) if card_id else None
            if atk is not None:
                if phase in ('windup', 'charging', 'acquiring'):
                    r[E['load_ms']] = max(0, int(getattr(atk, 'phase_remaining_ms', 0) or 0))
                cd = getattr(atk, 'cooldown_remaining_ms', None)
                if hit_ms and cd is not None and (phase not in ('idle', 'unknown', '')):
                    r[E['attack_ms']] = max(0, hit_ms - int(cd)) % max(1, hit_ms)
                if getattr(atk, 'charge_stage', None):
                    r[E['flags']] |= F_CHARGED
            mv_rt = getattr(ent, 'movement_runtime', None)
            if isinstance(mv_rt, Mapping) and mv_rt.get('classic_charge_phase') == 'ready':
                r[E['flags']] |= F_CHARGED
            (slots, sp, hs, bflags) = self._buffs(ent)
            (r[E['speed_percent']], r[E['hit_speed_percent']]) = (sp, hs)
            r[E['flags']] |= bflags
            r[E['buff_count']] = len(slots)
            for (i, (_, bid, ms)) in enumerate(slots[:3]):
                r[E[f'buff_{i}']] = bid
                r[E[f'buff_ms_{i}']] = ms
            tgt = self._real_target(ent, ents, what)
            if tgt is not None:
                self._target(r, ent, ents, eff_towers, tgt)
            elif what == 'tower':
                vis_t = getattr(ent, 'visible_target', None)
                vis_ok = vis_t is not None and int(vis_t) != oid and any((getattr(t, 'entity_id', None) == vis_t and int(t.hitpoints) > 0 for t in eff_towers))
                if vis_ok:
                    self._target(r, ent, ents, eff_towers, vis_t)
                else:
                    idle_t = self._idle_tower_target(ent, eff_towers)
                    if idle_t is not None:
                        r[E['target']] = self._sid(('t', int(idle_t.entity_id)))
                        (r[E['target_x']], r[E['target_y']]) = self._frame(*_xy(getattr(idle_t, 'position', None)))
            attacking = phase in ('windup', 'release', 'backswing', 'channel', 'cooldown') if what == 'char' else tgt is not None
        else:
            phase = ''
            mv_rt = None
            tgt = None
            attacking = False
        if what == 'tower':
            r[E['kind']] = KIND_TOWER
            king = ent.tower_kind == 'king'
            r[E['row']] = self._vid(self._tower_row_name(ent, ro, eff_towers, raw_objs))
            (hp, mhp) = (int(max(0, ent.hitpoints)), int(ent.max_hitpoints))
            hs = self._hp_scale_king if king else self._hp_scale_princess
            (r[E['hp']], r[E['max_hp']]) = (_scale_hp(hp, hs), _scale_hp(mhp, hs))
            r[E['shield']] = _scale_hp(int(getattr(ent, 'shield', 0) or 0), hs)
            flags = F_BUILDING | (F_KING if king else 0)
            if hp > 0:
                flags |= F_ALIVE
                if not king:
                    flags |= F_AWAKE
                else:
                    t_tags = ro.get('tags') if isinstance(ro, Mapping) else None
                    tag_king_awake = tick > 0 and t_tags is not None and (int(t_tags) & TAG_INACTIVE == 0 or bool(int(t_tags) & TAG_ACTIVATING))
                    if tag_king_awake or hp < mhp or ent.owner in self.king_awake or (tgt is not None) or any((self._is_tower_down(tw, side, sl, total_crowns) for sl in (1, 2))):
                        self.king_awake.add(ent.owner)
                        flags |= F_AWAKE
            r[E['flags']] |= flags
            t_sraw = ro.get('stateRaw') if isinstance(ro, Mapping) else None
            if t_sraw is not None:
                r[E['state']] = max(0, min(10, int(t_sraw)))
            else:
                r[E['state']] = ST_ATTACKING if attacking else ST_STANDING
            return r
        kind = str(getattr(ent, 'entity_kind', ''))
        name = self._entity_name(ent, ro, allow_card_fallback=what == 'char')
        if what == 'char':
            hp = getattr(ent, 'hitpoints', None)
            mhp = getattr(ent, 'max_hitpoints', None)
            mhp_i = int(mhp) if mhp else int(hp) if hp else 0
            hp_i = int(hp) if hp is not None else mhp_i
            if hp is not None and hp_i <= 0:
                return None
            sh = getattr(ent, 'shield', None)
            sh_i = int(sh) if sh else 0
            vis = _val(getattr(getattr(ent, 'visibility_state', None), 'phase', ''))
            if ro.get('visibilityState') == 'burrowed':
                vis = 'burrowed'
            dep_chk = 0
            _dep_rt = getattr(ent, 'deployment_runtime', None) or {}
            if isinstance(_dep_rt, Mapping):
                dep_chk = int(_dep_rt.get('remaining_native_ms') or _dep_rt.get('remaining_ms') or 0)
            if not dep_chk and isinstance(ro, Mapping) and ro.get('deploying'):
                dep_chk = int(ro.get('deployRemainingMs') or 0)
            sraw_chk = ro.get('stateRaw') if isinstance(ro, Mapping) else None
            underground = self._is_tunneling_char(oid, name, side, x, y, int(r[E['dx']]), int(r[E['dy']]), dep_chk, sraw_chk, vis)
            if side == 1 and (name in TUNNEL_CARDS or name == 'GoblinDrill_EV1'):
                pl = self.play_by_oid.get(oid)
                if pl is not None and pl['kind'] == PLAY_TUNNEL:
                    underground = pl['point_tick'] is None or vis == 'burrowed' or sraw_chk == ST_SPAWN_PATHFIND
            if side == 1 and underground:
                r[E['kind']] = KIND_CHAR
                r[E['row']] = r[E['max_hp']] = r[E['level']] = -1
                r[E['hp']] = r[E['shield']] = -1
                r[E['state']] = ST_SPAWN_PATHFIND
                r[E['flags']] = F_ALIVE | F_HIDDEN | F_UNDERGROUND
                (r[E['target']], r[E['target_x']], r[E['target_y']]) = (-1, 0, 0)
                for k in ('attack_ms', 'load_ms', 'buff_count', 'speed_percent', 'hit_speed_percent'):
                    r[E[k]] = 0
                for k in ('buff_0', 'buff_1', 'buff_2'):
                    r[E[k]] = -1
                    r[E[k.replace('buff_', 'buff_ms_')]] = 0
                return r
            r[E['kind']] = KIND_CHAR
            r[E['row']] = self._vid(name)
            if oid > 0:
                raw_level = ro.get('levelRaw')
                prev_level = self._level_changes.get(oid)
                if prev_level and prev_level[:2] != (side, name):
                    self._level_changes.pop(oid)
                    prev_level = None
                if type(raw_level) is int and 1 <= raw_level <= 20:
                    ref = prev_level[2] if prev_level else raw_level
                    delta = raw_level - ref
                    if -5 <= delta <= 5:
                        prev_level = self._level_changes[oid] = (side, name, ref, delta)
                if prev_level:
                    r[E['level']] = max(1, self.L.level + prev_level[3])
            hs = self._hp_scale
            hp_s = _scale_hp(hp_i, hs)
            mhp_s = _scale_hp(mhp_i, hs)
            sh_s = _scale_hp(sh_i, hs)
            if side == 1:
                prev_sh = self.last_shield.get(oid)
                if hp_i < mhp_i or (prev_sh is not None and sh_i != prev_sh):
                    self.damaged.add(oid)
                self.last_shield[oid] = sh_i
                if name in T['no_bar']:
                    shown = False
                else:
                    shown = name not in T['hide_bar'] or oid in self.damaged
                r[E['hp']] = hp_s if shown else -1
                r[E['shield']] = sh_s if shown else -1
            else:
                (r[E['hp']], r[E['shield']]) = (hp_s, sh_s)
            r[E['max_hp']] = mhp_s
            flags = F_ALIVE
            is_bld_unit = not underground and (name in S90_BUILDING_UNITS if name else kind == 'building')
            if is_bld_unit:
                flags |= F_BUILDING
            if name == 'SkeletonKingSkeleton':
                flags |= F_CLONE
            try:
                if self.nm.is_airborne(name, getattr(ent, 'native_data_global_id', None)):
                    flags |= F_AIR
            except Exception:
                pass
            if vis in ('hidden', 'hiding', 'revealing') or int(ro.get('invisibleCount') or 0) > 0:
                flags |= F_INVISIBLE if not is_bld_unit else F_HIDDEN
            if underground:
                flags |= F_HIDDEN | F_UNDERGROUND
            sraw = ro.get('stateRaw') if isinstance(ro, Mapping) else None
            tags_raw = ro.get('tags') if isinstance(ro, Mapping) else None
            tags_i = int(tags_raw) if tags_raw is not None else 0
            if tags_raw is not None:
                if tags_i & TAG_CHARGING:
                    flags |= F_CHARGED
                if tags_i & TAG_NO_MOVE:
                    flags |= F_NO_MOVE
                if tags_i & TAG_NO_ATTACK:
                    flags |= F_NO_ATTACK
            r[E['flags']] |= flags
            dep = getattr(ent, 'deployment_runtime', None) or {}
            dep_ms = 0
            if isinstance(dep, Mapping):
                dep_ms = int(dep.get('remaining_native_ms') or dep.get('remaining_ms') or 0)
            if not dep_ms and ro.get('deploying'):
                dep_ms = int(ro.get('deployRemainingMs') or 0)
            r[E['deploy_ms']] = max(0, dep_ms)
            if name in ('Tesla', 'Tesla_EV1'):
                if sraw is not None and int(sraw) == ST_STANDING and (dep_ms == 0):
                    idle_since = self._tesla_idle_since.setdefault(oid, tick)
                    if tick - idle_since >= 10:
                        r[E['flags']] |= F_HIDDEN
                else:
                    self._tesla_idle_since.pop(oid, None)
            vel = getattr(ent, 'velocity', None)
            (vx, vy) = _xy(vel) if vel is not None else (0.0, 0.0)
            moving = vel is not None and abs(vx) + abs(vy) > 0.5 or abs(int(r[E['dx']])) + abs(int(r[E['dy']])) > 20
            ab_states = list(getattr(ent, 'ability_states', ()) or ())
            is_ability_caster = name in ENEMY_ABILITY_META or (card_id is not None and (int(card_id) in T['hero_form'] or int(card_id) in T['champ_unit']) and (name != 'ArcherQueen_EV1_Ranger')) or bool(ab_states)
            raw_casting = is_ability_caster and (sraw is not None and int(sraw) == ST_CASTING or bool(tags_i & TAG_CASTING_ABILITY))
            casting = any((_val(getattr(a, 'phase', '')) in ('casting', 'active') for a in ab_states)) or raw_casting
            prev_raw_cast = self._raw_casting_prev.get(oid, False)
            self._raw_casting_prev[oid] = raw_casting
            if raw_casting and (not prev_raw_cast or oid not in self._ability_ran_tick):
                self._ability_ran_tick[oid] = tick
            for a in ab_states:
                cst = getattr(a, 'cast_started_tick', None)
                if cst is not None:
                    r[E['ability_ticks']] = max(0, tick - int(cst))
            if r[E['ability_ticks']] < 0 and oid in self._ability_ran_tick:
                r[E['ability_ticks']] = max(0, tick - self._ability_ran_tick[oid])
            if r[E['flags']] & F_INVISIBLE and name in ('ArcherQueen_EV1', 'ArcherQueen', 'ArcherQueen_EV1_Ranger'):
                bname_aq = 'ArcherQueen_EV1_Rapid_Buff' if name == 'ArcherQueen_EV1' else 'ArcherQueen_EV1_Ranger_Rapid' if name == 'ArcherQueen_EV1_Ranger' else 'ArcherQueenRapid'
                bid_aq = self.buff_vocab.get(bname_aq)
                cur_bids = [int(r[E['buff_0']]), int(r[E['buff_1']]), int(r[E['buff_2']])]
                rapid_missing = bid_aq is None or int(bid_aq) not in cur_bids
                if rapid_missing:
                    if name != 'ArcherQueen_EV1_Ranger' and int(r[E['hit_speed_percent']]) < 280 and (not r[E['flags']] & F_NO_ATTACK):
                        cur_hs = max(0, int(r[E['hit_speed_percent']]))
                        r[E['hit_speed_percent']] = 280 * cur_hs // 100 if 0 < cur_hs < 100 else 280
                    if not r[E['flags']] & F_NO_MOVE:
                        cur_sp = max(0, int(r[E['speed_percent']]))
                        r[E['speed_percent']] = min(cur_sp, 75) if cur_sp <= 100 else cur_sp * 75 // 100
                    if bid_aq is not None:
                        bcnt = int(r[E['buff_count']])
                        if 0 <= bcnt < 3:
                            ab_t = int(r[E['ability_ticks']])
                            rem_ms = max(50, min(3500, 3750 - ab_t * 50)) if ab_t >= 0 else 3500
                            r[E[f'buff_{bcnt}']] = int(bid_aq)
                            r[E[f'buff_ms_{bcnt}']] = int(rem_ms)
                            r[E['buff_count']] = bcnt + 1
            if not attacking and phase in ('', 'unknown') and (tgt is not None) and (r[E['target']] >= 0) and (not moving) and (abs(int(r[E['dx']])) <= 20) and (abs(int(r[E['dy']])) <= 20) and (r[E['flags']] & F_NO_ATTACK == 0):
                ru = T['range_by_unit'].get(name) if name else None
                if ru is None and card_id is not None:
                    ru = T['range_u'].get(int(card_id))
                if ru is None:
                    attacking = True
                else:
                    tdist = math.hypot(int(r[E['target_x']]) - x, int(r[E['target_y']]) - y)
                    attacking = tdist <= ru + 2200.0
            mv_dash = isinstance(mv_rt, Mapping) and 'dash' in _val(mv_rt.get('phase'))
            spd_5t = math.hypot(int(r[E['dx']]), int(r[E['dy']])) if prev is not None else math.hypot(vx, vy) * float(DECISION_TICKS) if vel is not None else 0.0
            dy_5t = int(r[E['dy']]) if prev is not None else int(round(vy * float(DECISION_TICKS)))
            if underground:
                r[E['state']] = ST_SPAWN_PATHFIND
            elif sraw is not None:
                r[E['state']] = ST_CASTING if casting else max(0, min(16, int(sraw)))
            elif dep_ms > 0:
                r[E['state']] = ST_DEPLOYING
            elif casting:
                r[E['state']] = ST_CASTING
            elif attacking:
                r[E['state']] = ST_ATTACKING
            elif moving and name in DASH_UNITS and (mv_dash or spd_5t >= DASH_SPEED_5T.get(name, 900.0)):
                r[E['state']] = ST_DASHING
            elif moving and name in RIVER_JUMPER_UNITS and (14500 <= y <= 17500) and (x // 1000 not in (3, 14)) and (abs(dy_5t) >= 100):
                r[E['state']] = ST_JUMPING
            elif moving:
                r[E['state']] = ST_MOVING
            else:
                r[E['state']] = ST_STANDING
            if r[E['state']] == ST_STANDING and (not is_bld_unit) and (not underground) and (dep_ms == 0) and (r[E['flags']] & F_NO_MOVE == 0) and (name not in ('PhoenixEgg', 'SkeletonContainer', 'SkeletonContainerNew', 'TombstoneHero_Monster_Passive')):
                r[E['state']] = ST_ATTACKING if attacking else ST_MOVING
            if self.lag_ticks > 0.0 and r[E['flags']] & (F_BUILDING | F_NO_MOVE | F_UNDERGROUND) == 0 and (r[E['state']] in (ST_MOVING, ST_DASHING, ST_JUMPING)) and (r[E['dx']] != 0 or r[E['dy']] != 0) and (abs(int(r[E['dx']])) <= 1500) and (abs(int(r[E['dy']])) <= 1500):
                lead = self.lag_ticks / float(DECISION_TICKS)
                r[E['x']] = max(0, min(18000, int(r[E['x']]) + int(round(int(r[E['dx']]) * lead))))
                r[E['y']] = max(0, min(32000, int(r[E['y']]) + int(round(int(r[E['dy']]) * lead))))
            return r
        r[E['row']] = self._vid(name)
        r[E['state']] = -1
        r[E['flags']] = F_ALIVE
        obj_kind = self._resolve_obj_kind(ent, ro, name)
        if obj_kind == KIND_PROJ:
            r[E['kind']] = KIND_PROJ
            ps = getattr(ent, 'projectile_state', None)
            proj = ro.get('projectile') if isinstance(ro.get('projectile'), Mapping) else {}
            dest = None
            if proj.get('destinationX') is not None and proj.get('destinationY') is not None:
                dest = (float(proj['destinationX']), float(proj['destinationY']))
            elif ps is not None and getattr(ps, 'target_position', None) is not None:
                dest = _xy(ps.target_position)
            if 'launched_names' not in T:
                T['launched_names'] = {u for (c, prim) in T['primary'].items() if T['play_kind'].get(c) == PLAY_LAUNCHED for u in prim if u in T['proj_names']}
            launched_enemy = side == 1 and name in T['launched_names'] or (side == 1 and card_id is not None and (T['play_kind'].get(int(card_id)) == PLAY_LAUNCHED) and self._is_card_primary_object(int(card_id), name, KIND_PROJ))
            if launched_enemy or dest is None:
                r[E['aim_x']] = r[E['aim_y']] = -1
            else:
                (r[E['aim_x']], r[E['aim_y']]) = self._frame(*dest)
            tgt = getattr(ps, 'target_entity', None) if ps is not None else None
            if tgt is None:
                tgt = getattr(ent, 'visible_target', None)
            self._target(r, ent, ents, eff_towers, tgt)
        else:
            r[E['kind']] = KIND_AREA
            zone = ro.get('zone') if isinstance(ro.get('zone'), Mapping) else None
            if zone is None:
                internal = getattr(ent, 'internal', None) or {}
                zone = internal.get('zone') if isinstance(internal, Mapping) else None
            first_seen_t = self._area_first_seen.setdefault(oid, tick)
            table_dur = S90_AREA_DURATION_MS.get(name or '')
            raw_life = None
            if isinstance(zone, Mapping):
                life = zone.get('lifetimeMs')
                if life is not None:
                    raw_life = max(0, int(life))
                rad = zone.get('radius')
                r[E['radius']] = int(rad) if rad is not None else 0
            else:
                rad = self.nm.effect_radius(name, self._card_name(card_id), getattr(ent, 'native_data_global_id', None))
                r[E['radius']] = int(rad or 0)
            if name == 'DummyZap_EV1_Visual':
                r[E['radius']] = 0
            if table_dur is not None:
                if raw_life is None or raw_life == 0 or (raw_life == table_dur and tick > first_seen_t):
                    r[E['time_left_ms']] = max(0, table_dur - max(0, tick - first_seen_t) * TICK_MS)
                else:
                    r[E['time_left_ms']] = min(table_dur, raw_life)
            else:
                r[E['time_left_ms']] = raw_life if raw_life is not None else 0
            (slots, _, _, bflags) = self._buffs(ent)
            if bflags & F_CLONE:
                r[E['flags']] |= F_CLONE
        return r

    def _real_target(self, ent: Any, ents: dict, what: str) -> Any:
        tgt = getattr(ent, 'visible_target', None)
        if tgt is None:
            return None
        if what == 'tower' and tgt not in ents:
            return None
        return tgt

    def _target(self, r: np.ndarray, ent: Any, ents: dict, eff_towers: list[Any], tgt: Any=None) -> None:
        if tgt is None or tgt in self._not_yet_there:
            return
        te = ents.get(tgt)
        tkey: Any = tgt
        if te is None:
            te = next((t for t in eff_towers if getattr(t, 'entity_id', None) == tgt), None)
            tkey = ('t', int(tgt)) if te is not None else None
        if te is None:
            return
        r[E['target']] = self._sid(tkey)
        (r[E['target_x']], r[E['target_y']]) = self._frame(*_xy(getattr(te, 'position', None)))

    def _tower_state(self, tw: dict, total_crowns: int=0) -> int:
        return int(self._is_tower_down(tw, 1, 1, total_crowns)) + 2 * int(self._is_tower_down(tw, 1, 2, total_crowns)) + 4 * int(self._is_tower_down(tw, 0, 1, total_crowns)) + 8 * int(self._is_tower_down(tw, 0, 2, total_crowns))

    def _place_spec_for_card(self, cid: int, name: str | None) -> tuple[bool, bool, bool, bool, int, int, bool]:
        lookup_name = name
        if lookup_name == 'Mirror' and self._last_played_card_name:
            lookup_name = self._last_played_card_name
        spec = self.T['place_spec'].get(lookup_name) if lookup_name else None
        if spec is not None:
            return spec
        pk = self.T['play_kind'].get(int(cid), PLAY_TROOP)
        if pk == PLAY_THROWN:
            return (False, True, True, False, 0, 1, False)
        if pk in (PLAY_AREA, PLAY_LAUNCHED):
            return (True, True, True, False, 0, 1, False)
        if pk == PLAY_TUNNEL:
            return (True, False, False, False, 0, 1, False)
        return (False, False, False, False, 0, 1, False)

    def _mask(self, obs: Any, me: Any, hand_ids: list, hand_costs: list[float], pend_slots: set, elixir: float, tw: dict, live_buildings: tuple[tuple[int, int, int], ...]=(), hand_raw: Mapping[int, Any] | None=None, total_crowns: int=0) -> np.ndarray:
        m = np.zeros(N_ACTIONS, dtype=bool)
        m[0] = True
        raw_playable = list((obs.action_mask.hand_slots or (False,) * 4)[:4])
        while len(raw_playable) < 4:
            raw_playable.append(False)
        playable = list(raw_playable)
        valid_hand_idxs = sorted((k for k in hand_raw or {} if 0 <= k < 4))
        by_screen_slot = 'hand_cards_by_slot' in (getattr(me, 'metadata', None) or {})
        if not by_screen_slot and valid_hand_idxs and (valid_hand_idxs != list(range(len(valid_hand_idxs)))):
            playable = [False] * 4
            for (pos, sl) in enumerate(valid_hand_idxs):
                if pos < len(raw_playable):
                    playable[sl] = bool(raw_playable[pos])
        if int(obs.tick) < START_COOLDOWN_TICKS and (not any(playable)):
            return m
        state = self._tower_state(tw, total_crowns)
        for k in range(4):
            cid = hand_ids[k]
            if cid is None or not playable[k] or k in pend_slots:
                continue
            cost = hand_costs[k] if k < len(hand_costs) else 0.0
            if cost > 0.0 and cost > elixir + 1e-06:
                continue
            name = self._card_name(cid)
            spec = self._place_spec_for_card(int(cid), name)
            tiles = _crforge_place_mask(spec, state, self.owner, live_buildings)
            m[1 + k * TILES:1 + (k + 1) * TILES] = tiles
        for (col, row) in self.blocked_cells:
            if 0 <= col < COLS and 0 <= row < 32:
                (c, r) = (17 - col, row) if self.owner == 0 else (col, 31 - row)
                m[1 + r * COLS + c:FIRST_ABILITY:TILES] = False
        ab_costs_by_src = {int(getattr(st, 'source_entity', 0) or 0): float(getattr(st, 'elixir_cost', 0) or 0) for st in getattr(me, 'ability_runtime_states', ()) or () if getattr(st, 'source_entity', None) is not None}
        avail_ab_ordered = [int(s) for s in getattr(obs.action_mask, 'ability_sources', ()) or ()]
        avail_ab_set = set(avail_ab_ordered)
        slot_sources: list[int | None] = list(self._slot_ab_src)
        assigned = {s for s in slot_sources if s is not None}
        for src_id in avail_ab_ordered:
            if src_id not in assigned:
                for k in range(2):
                    if slot_sources[k] is None:
                        slot_sources[k] = src_id
                        self._slot_ab_src[k] = src_id
                        assigned.add(src_id)
                        break
        for k in range(2):
            src_id = slot_sources[k]
            if src_id is None or src_id not in avail_ab_set:
                continue
            if self.spend_guard:
                if self.ability_hold and src_id in self._guard_abilities:
                    continue
                acost = ab_costs_by_src.get(src_id, 0.0)
                if acost > 0.0 and acost > elixir + 1e-06:
                    continue
            m[FIRST_ABILITY + k] = True
        return m

    def _sample(self, flp: np.ndarray, tlp: np.ndarray, m: np.ndarray, hand_ids: list[Any] | None=None) -> int:
        inv_t = 1.0 / max(self.temperature, 1e-06)
        slot_open = [bool(m[1 + s * TILES:1 + (s + 1) * TILES].any()) for s in range(HAND)]
        ab_open = [bool(m[FIRST_ABILITY + a]) for a in range(2)]
        if not (any(slot_open) or any(ab_open)):
            return 0
        p_wait_raw = float(np.clip(np.exp(flp[0]), 0.0, 1.0))
        if self.sample:
            p_wait = p_wait_raw ** (float(self.decision_ticks) / float(DECISION_TICKS)) if self.decision_ticks != DECISION_TICKS else p_wait_raw
            if self.rng.random() < p_wait:
                return 0
        elif p_wait_raw >= 0.5:
            return 0
        act_open = np.array(slot_open + ab_open, dtype=bool)
        fin_open = act_open & np.isfinite(flp[1:])
        if not fin_open.any():
            return 0
        logits = np.where(fin_open, flp[1:] * inv_t, -1e+18)
        logits -= logits.max()
        probs = np.where(fin_open, np.exp(np.clip(logits, -700.0, 0.0)), 0.0)
        p_sum = float(probs.sum())
        if p_sum <= 0.0:
            return 0
        probs /= p_sum
        choice = 1 + (int(self.rng.choice(len(probs), p=probs)) if self.sample else int(np.argmax(probs)))
        if choice <= HAND:
            slot = choice - 1
            tmask = m[1 + slot * TILES:1 + (slot + 1) * TILES]
            tl = np.where(tmask, tlp[slot] * inv_t, -1e+18)
            tl -= tl.max()
            tp = np.where(tmask, np.exp(tl), 0.0)
            tp /= tp.sum()
            tile = int(self.rng.choice(TILES, p=tp)) if self.sample else int(np.argmax(tp))
            cid = hand_ids[slot] if hand_ids is not None and slot < len(hand_ids) else None
            if self.sample and self.spell_tile_mode != 'sample' and self._is_spell_card(cid):
                raw_tl = np.where(tmask, tlp[slot], -1e+18)
                if self.spell_tile_mode == 'argmax':
                    tile = int(np.argmax(raw_tl))
                elif self.spell_tile_mode == 'local_argmax':
                    (r0, c0) = divmod(tile, COLS)
                    (best_tile, best_val) = (tile, float(raw_tl[tile]))
                    for dr in (-1, 0, 1):
                        rr = r0 + dr
                        if not 0 <= rr < ROWS:
                            continue
                        for dc in (-1, 0, 1):
                            cc = c0 + dc
                            if not 0 <= cc < COLS:
                                continue
                            cand = rr * COLS + cc
                            if tmask[cand] and float(raw_tl[cand]) > best_val:
                                best_val = float(raw_tl[cand])
                                best_tile = cand
                    tile = best_tile
            return 1 + slot * TILES + tile
        return FIRST_ABILITY + (choice - 5)

    def _dump(self, o: np.ndarray, m: np.ndarray, act: int, p_wait: float) -> None:
        if self.dump_path is None:
            return
        try:
            names = self.L.names
            hdr = {}
            for (f, off) in H.items():
                width = {'hand_card': 4, 'hand_cost': 4, 'hand_pending': 4, 'deck': 8, 'enemy_seen': 8, 'towers': 12, 'pending': 16, 'deck_slot': 8, 'deck_evolution': 8, 'hand_form': 4, 'ability': 12, 'enemy_play': 72, 'queue': 4, 'deck_level': 8, 'enemy_seen_evolution': 8, 'enemy_seen_evolution_need': 8}.get(f, 1)
                v = o[off:off + width].tolist()
                hdr[f] = v[0] if width == 1 else v
            for f in ('hand_card', 'deck', 'enemy_seen', 'queue'):
                hdr[f + '_names'] = [names[v] if 0 <= v < len(names) else None for v in hdr[f]]
            rows = []
            for i in range(int(o[H['entity_count']])):
                rr = o[HEADER + i * ENT:HEADER + (i + 1) * ENT].tolist()
                d = {k: rr[j] for (k, j) in E.items()}
                d['row_name'] = names[d['row']] if 0 <= d['row'] < len(names) else None
                for b in (0, 1, 2):
                    bid = d[f'buff_{b}']
                    if 0 <= bid < len(self.L.buff_names):
                        d[f'buff_{b}_name'] = self.L.buff_names[bid]
                rows.append(d)
            rec = {'header': hdr, 'entities': rows, 'action': int(act), 'p_wait': round(p_wait, 4), 'wall_time': time.time(), 'first_obs_tick': self._first_obs_tick, 'gap': dict(self._frame_gap), 'timing_ms': dict(self._frame_timing), 'mask_little_b64': base64.b64encode(np.packbits(m, bitorder='little')).decode('ascii'), 'guard': self._guard_info, 'enemy_play_events': list(self._enemy_play_events), 'unknown_names': dict(self.unknown_names), 'skipped_enemy': dict(self.skipped_enemy), 'evo_source': self.evo_source, 'lag_ticks': self.lag_ticks, 'spell_tile_mode': self.spell_tile_mode, 'hp_scale': round(self._hp_scale, 4), 'section_clock': self.section_clock, 'spend_guard': self.spend_guard, 'ability_hold': self.ability_hold, 'guard_reserved': round(self._guard_reserved, 2), 'guard_slots': [int(g['slot']) for g in self._guard_cards], 'open_slots': [int(m[1 + k * TILES:1 + (k + 1) * TILES].sum()) for k in range(4)], 'open_abilities': [bool(m[FIRST_ABILITY]), bool(m[FIRST_ABILITY + 1])]}
            if getattr(self, '_last_df_fired', False) or getattr(self, '_last_micro_v2_changed', False):
                rec['override'] = {'neural_action': int(getattr(self, '_last_neural_act', act)), 'dont_freeze_fired': bool(getattr(self, '_last_df_fired', False)), 'micro_v2_changed': bool(getattr(self, '_last_micro_v2_changed', False))}
            line = json.dumps(rec, separators=(',', ':')) + '\n'
            self._obs_buf.append(line)
            if os.environ.get('LIGHT_GS_RAW_DUMP', '0').strip().lower() in ('1', 'true', 'yes', 'on'):
                pub_objs = []
                for obj in (self.raw or {}).get('objects') or ():
                    if not isinstance(obj, Mapping):
                        continue
                    is_enemy = obj.get('owner') is not None and int(obj.get('owner')) != self.owner
                    cid_raw = obj.get('cardId')
                    cid_i = int(cid_raw) if cid_raw is not None else -1
                    hide_lt = is_enemy and (cid_i in HIDDEN_LANDTICK_CARDS or 28000000 <= cid_i < 29000000 or str(obj.get('kind') or '') in ('projectile', 'spell'))
                    po: dict[str, Any] = {}
                    for k in RAW_DUMP_PUBLIC_KEYS:
                        v = obj.get(k)
                        if v is None:
                            continue
                        if k == 'tags' and is_enemy:
                            v = int(v) & ~TAG_ENEMY_PRIVATE_MASK
                        elif k == 'landTick' and hide_lt:
                            continue
                        po[k] = v
                    pub_objs.append(po)
                raw_rec: dict[str, Any] = {'tick': int(hdr.get('tick', 0)), 'owner': int(self.owner), 'full_bar_ms': int(hdr.get('full_bar_ms', 0)), 'objects': pub_objs}
                crowns_raw = (self.raw or {}).get('crownsRaw') if isinstance(self.raw, Mapping) else None
                if crowns_raw is not None:
                    raw_rec['crownsRaw'] = crowns_raw
                raw_timers = (self.raw or {}).get('abilityTimers') if isinstance(self.raw, Mapping) else None
                if raw_timers:
                    raw_rec['abilityTimers'] = [{'owner': t.get('owner'), 'objectIds': t.get('objectIds'), 'remainingCharges': t.get('remainingCharges'), 'remainingCooldownMs': t.get('remainingCooldownMs')} for t in raw_timers if isinstance(t, Mapping)]
                self._raw_buf.append(json.dumps(raw_rec, separators=(',', ':')) + '\n')
        except Exception as exc:
            if not self._dump_failed:
                self._dump_failed = True
                print(f'[GolemSmash] observation write failed: {exc}', flush=True)

    def _flush_dumps(self) -> None:
        obs_lines = getattr(self, '_obs_buf', None)
        raw_lines = getattr(self, '_raw_buf', None)
        if not obs_lines and (not raw_lines):
            return
        obs_out = list(obs_lines) if obs_lines else []
        raw_out = list(raw_lines) if raw_lines else []
        if obs_lines is not None:
            obs_lines.clear()
        if raw_lines is not None:
            raw_lines.clear()
        if self.dump_path is None:
            return
        try:
            if obs_out:
                payload = ''.join(obs_out)
                if str(self.dump_path).endswith('.gz'):
                    with gzip.open(self.dump_path, 'at', encoding='utf-8', compresslevel=1) as fh:
                        fh.write(payload)
                else:
                    with open(self.dump_path, 'a', encoding='utf-8') as fh:
                        fh.write(payload)
            if raw_out:
                raw_p = Path(self.dump_path).with_name('raw_public_objects.jsonl.gz')
                with gzip.open(raw_p, 'at', encoding='utf-8', compresslevel=1) as rfh:
                    rfh.write(''.join(raw_out))
        except Exception as exc:
            if not self._dump_failed:
                self._dump_failed = True
                print(f'[GolemSmash] observation flush failed: {exc}', flush=True)

    def _apply_dont_freeze(self, o: np.ndarray, m: np.ndarray, flp: np.ndarray, tlp: np.ndarray, act: int) -> int:
        cur_tw = int(o[H['towers'] + 0]) + int(o[H['towers'] + 2]) + int(o[H['towers'] + 4])
        hist = getattr(self, '_df_tw_hist', None)
        if hist is None:
            hist = deque(maxlen=5)
            self._df_tw_hist = hist
        taking_dmg = bool(len(hist) > 0 and cur_tw < max(hist))
        hist.append(cur_tw)

        def _reset_df() -> int:
            self._df_streak = 0
            self._df_last_cid = -1
            return act
        if act != 0 or int(o[H['pending_count']]) != 0 or (not taking_dmg):
            return _reset_df()
        free_elx = (int(o[H['elixir']]) - int(o[H['elixir_reserved']])) / float(ELIXIR_SCALE)
        if free_elx < float(getattr(self, 'dont_freeze_elixir', DEFAULT_DONT_FREEZE_ELIXIR)):
            return _reset_df()
        n_ent = min(int(o[H['entity_count']]), MAX_ENT)
        under_threat = False
        for i in range(n_ent):
            b = HEADER + i * ENT
            if int(o[b + E['side']]) == 1 and int(o[b + E['kind']]) == 1 and (int(o[b + E['y']]) < 16000):
                under_threat = True
                break
        if not under_threat:
            return _reset_df()
        slot_open = [bool(m[1 + k * TILES:1 + (k + 1) * TILES].any()) for k in range(HAND)]
        ab_open = [bool(m[FIRST_ABILITY + a]) for a in range(2)]
        act_open = np.array(slot_open + ab_open, dtype=bool)
        fin_open = act_open & np.isfinite(flp[1:])
        if not fin_open.any():
            return _reset_df()
        raw_l = np.where(fin_open, flp[1:], -1e+18)
        raw_l = raw_l - float(raw_l.max())
        cp0 = np.where(fin_open, np.exp(np.clip(raw_l, -60.0, 0.0)), 0.0)
        cp_sum = float(cp0.sum())
        if cp_sum <= 1e-12:
            return _reset_df()
        cp0 = cp0 / cp_sum
        golem_vid = int(getattr(self, '_golem_vid', -1))
        best_slot = -1
        best_prob = -1.0
        best_cid = -1
        for k in range(HAND):
            if not slot_open[k]:
                continue
            cid = int(o[H['hand_card'] + k])
            if cid < 0 or (golem_vid >= 0 and cid == golem_vid):
                continue
            pk = float(cp0[k])
            if pk > best_prob:
                best_prob = pk
                best_slot = k
                best_cid = cid
        if best_slot < 0 or best_prob < float(getattr(self, 'dont_freeze_prob', DEFAULT_DONT_FREEZE_PROB)):
            return _reset_df()
        if int(getattr(self, '_df_last_cid', -1)) == best_cid:
            self._df_streak = int(getattr(self, '_df_streak', 0)) + 1
        else:
            self._df_last_cid = best_cid
            self._df_streak = 1
        if self._df_streak >= int(self.dont_freeze_steps):
            tmask = m[1 + best_slot * TILES:1 + (best_slot + 1) * TILES].astype(bool)
            if tmask.any():
                tl = np.where(tmask, tlp[best_slot], -1e+18)
                best_tile = int(np.argmax(tl))
                cand_act = 1 + best_slot * TILES + best_tile
                if 1 <= cand_act < FIRST_ABILITY and bool(m[cand_act]):
                    self._df_triggers = int(getattr(self, '_df_triggers', 0)) + 1
                    self._df_streak = 0
                    self._df_last_cid = -1
                    return cand_act
        return act

    @staticmethod
    def _ability_rows(me: Any) -> list[int | None]:
        rows = [getattr(st, 'source_entity', None) for st in getattr(me, 'ability_runtime_states', ()) or ()]
        return [int(src) if src is not None else None for src in rows[:2]]

    def decide(self, obs: Any, force_act: bool=False) -> Any:
        if isinstance(self.raw, Mapping) and self.rich:
            self.raw = with_public_fields(self.raw, self.rich)
        from native_runner.contracts import ActionKind, ActionV1, TargetKind
        t0 = time.perf_counter()
        p = self.owner
        tick = int(obs.tick)
        if self._first_obs_tick is None:
            self._first_obs_tick = tick
        self._frame_gap = {'ticks': None if self.last_tick is None else tick - self.last_tick, 'ms': None if self._prev_start is None else round((t0 - self._prev_start) * 1000.0, 2)}
        self._prev_start = t0
        self._track_enemy(obs, tick)
        (o, m, hand_ids, hand_costs) = self._encode(obs)
        self.last_tick = tick
        self.steps += 1
        t_model = time.perf_counter()
        (flp, tlp) = self.L.sess.run(['first_logp', 'tile_logp'], {'observations': o[None, :], 'masks': m[None, :]})[:2]
        (flp, tlp) = (flp[0].astype(np.float64), tlp[0].astype(np.float64))
        self._frame_timing = {'encode': round((t_model - t0) * 1000.0, 2), 'onnx': round((time.perf_counter() - t_model) * 1000.0, 2)}
        act = self._sample(flp, tlp, m, hand_ids)
        self._last_neural_act = int(act)
        self._last_df_fired = False
        self._last_micro_v2_changed = False
        if getattr(self, 'dont_freeze_steps', 0) > 0:
            act_df = self._apply_dont_freeze(o, m, flp, tlp, act)
            if act_df != act:
                self._last_df_fired = True
                act = act_df
        if self._micro_v2 is not None and act < FIRST_ABILITY:
            try:
                act_m = int(self._micro_v2.refine_action(o, m, act, self._micro_v2_stats))
                if act_m != act:
                    self._last_micro_v2_changed = True
                    act = act_m
            except Exception as _exc:
                print(f'[GolemSmash] micro_v2 refine error (using neural act): {_exc}', flush=True)
        if not (0 <= act < len(m) and m[act]):
            act = 0
        actions = [ActionV1(owner=p, kind=ActionKind.WAIT)]
        chosen = None
        chosen_cell: tuple[int, int] | None = None
        chosen_ab_src: int | None = None
        if 1 <= act < FIRST_ABILITY:
            (slot, tile) = divmod(act - 1, TILES)
            (row_s, col_s) = divmod(tile, COLS)
            if p == 0:
                (col_w, row_w) = (17 - col_s, row_s)
            else:
                (col_w, row_w) = (col_s, 31 - row_s)
            actions = [ActionV1(owner=p, kind=ActionKind.PLAY_CARD, hand_slot=int(slot), target_kind=TargetKind.GRID, target_grid=(int(col_w), int(row_w)))]
            chosen = int(slot)
            chosen_cell = (int(col_w), int(row_w))
            self.last_play_tick = tick
            if 0 <= chosen < 4 and hand_ids[chosen] is not None:
                cnm_p = self._card_name(hand_ids[chosen])
                if cnm_p and cnm_p != 'Mirror':
                    self._last_played_card_name = cnm_p
        elif act >= FIRST_ABILITY:
            k = act - FIRST_ABILITY
            srcs = list(getattr(obs.action_mask, 'ability_sources', ()) or ())
            avail_ab = {int(s) for s in srcs}
            slot_src = self._slot_ab_src[k] if 0 <= k < 2 else None
            if slot_src is not None and slot_src in avail_ab:
                chosen_ab_src = int(slot_src)
            elif k < len(srcs):
                chosen_ab_src = int(srcs[k])
            if chosen_ab_src is not None:
                actions = [ActionV1(owner=p, kind=ActionKind.ACTIVATE_ABILITY, source_entity=chosen_ab_src, metadata={'ability_slot': k + 1})]
                ch_before = int(o[H['ability'] + k * 6 + 4]) if k < 2 else -1
                if self._track_actions and k < 2:
                    self._pending_abilities[k] = {'src': chosen_ab_src, 'sent_tick': tick, 'run_tick': tick + PLAY_DELAY_TICKS, 'charges_before': ch_before if ch_before >= 0 else None}
        p_wait = float(np.clip(np.exp(flp[0]), 0.0, 1.0))
        self._dump(o, m, act, p_wait)
        if self.spend_guard and self._track_actions:
            if chosen is not None and chosen_cell is not None and (0 <= chosen < 4) and (hand_ids[chosen] is not None):
                self._guard_cards = [g for g in self._guard_cards if g['slot'] != chosen]
                self._guard_cards.append({'slot': chosen, 'cid': int(hand_ids[chosen]), 'cost': float(hand_costs[chosen]), 'col': chosen_cell[0], 'row': chosen_cell[1], 'tick': tick, 'now': time.monotonic()})
            elif chosen_ab_src is not None and self.ability_hold:
                me_now = next((pl for pl in obs.players if int(pl.owner) == p), None)
                acost = 0.0
                for st in getattr(me_now, 'ability_runtime_states', ()) or ():
                    if getattr(st, 'source_entity', None) == chosen_ab_src:
                        acost = float(getattr(st, 'elixir_cost', 0) or 0)
                        break
                if acost > 0.0:
                    self._guard_abilities[chosen_ab_src] = {'tick': tick, 'cost': acost, 'now': time.monotonic()}
        inv_t_viz = 1.0 / max(self.temperature, 1e-06)
        open_s = np.array([bool(m[1 + k * TILES:1 + (k + 1) * TILES].any()) for k in range(4)], dtype=bool)
        fin_s = open_s & np.isfinite(flp[1:5])
        if fin_s.any():
            vl = np.where(fin_s, flp[1:5] * inv_t_viz, -1e+18)
            vl -= vl.max()
            slot_p = np.where(fin_s, np.exp(np.clip(vl, -700.0, 0.0)), 0.0)
            s_tot = float(slot_p.sum())
            slot_p = slot_p / s_tot if s_tot > 0.0 else np.zeros(4, dtype=np.float64)
        else:
            slot_p = np.zeros(4, dtype=np.float64)
        viz = {'act_prob': 1.0 - p_wait, 'chosen_slot': chosen, 'slots': [{'slot': k, 'card': self._card_name(hand_ids[k]) or f'Slot {k + 1}', 'prob': float(slot_p[k]) if open_s[k] else 0.0, 'playable': bool(open_s[k])} for k in range(4)]}
        ms = (time.perf_counter() - t0) * 1000.0
        return SimpleNamespace(inference_ms=ms, decoded=SimpleNamespace(actions=actions), viz=viz, encoded=o, mask=m)
