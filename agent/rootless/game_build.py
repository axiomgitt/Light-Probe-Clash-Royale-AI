"""Game library identities and the measured layout for each client version."""

BUILDS = {
    # Retired pre-160635013 build kept for ADB SHA-256 verification and archived replay fixtures.
    # Intentionally omits host-RAM `vtable_entries` / `libg_size` anchors: loose pointer-in-range matching
    # at 160635010's offsets collides with real .data.rel.ro pointers inside 160635013.
    160635010: {
        "libg_sha256": "03669ed7d50c81627262ed846f3d45e85a5a02c480219979a64d48c7fb3a2a77",
        "targeting_vtable": "0x1b1c1b0",
        "champion_vtable": "0x1b18530",
        "deployment_vtable": "0x1af0048",
        "autoplay_validated": True,
        "abilities_validated": True,
        "validated_champions": (
            "goblinstein_doctor",
            "IceWizardHero",
        ),
    },
    160635013: {
        "libg_sha256": "1a664d54774b7c137a3ddd4c4e1ace4bc0213a254cfa85847f54d17201ac1f3a",
        "libg_size": 30183424,    # mapped size of libg.so; lets the base be found when its ELF header page is not resident
        "targeting_vtable": "0x1b1c2b0",
        "champion_vtable": "0x1b18630",
        "deployment_vtable": "0x1af0148",
        "projectile_vtable": "0x1b16d48",
        "area_effect_vtable": "0x1b163a0",
        "bomb_vtable": "0x1b165b8",
        # Exact relative offsets (ptr - libg_base) of the first 3 relocated entries in each anchor vtable.
        # Measured from official libg.so (160635013) R_X86_64_RELATIVE table and verified on live guest RAM.
        # Prevents false matches on adjacent .data.rel.ro vtables when searching without an ELF header.
        "vtable_entries": {
            "targeting_vtable": (0x110EA70, 0x110EB10, 0x1108300),
            "champion_vtable": (0x10F47F0, 0x10F4800, 0x10F35C0),
            "deployment_vtable": (0xEAB430, 0xEA6DD0, 0xEAB530),
        },
        "autoplay_validated": True,
        "abilities_validated": True,
        "arm64": {
            "libg_sha256": None,
            "targeting_vtable": None,
            "champion_vtable": None,
            "deployment_vtable": None,
            "projectile_vtable": None,
            "area_effect_vtable": None,
            "bomb_vtable": None,
            "vtable_entries": None,
            "autoplay_validated": False,
            "abilities_validated": False,
            # Behaviour-verified on arm64 recordings (live_client/arm64_calibration.py); empty = unknown.
            "combat_states_verified": False,
            "verified_flags": (),
        },
        "validated_champions": (
            "IceWizardHero",
            "ElectroWizardHero",
            "MiniPekkaHero",
            "KnightHero",
            "LittlePrince",
            "BerserkerHero",
            "MegaMinionHero",
            "ValkyrieHero",
            "BowlerHero",
            "MusketeerHero",
            "BalloonHero",
            "EliteArcherHero",
            "DarkPrinceHero",
            "IceGolemiteHero",
            "GiantHero",
            "WizardHero",
            "GoblinHero_Flag_Building",
            "goblinstein_doctor",
            "BossBandit",
            "ArcherQueen",
            "Monk",
            "GoldenKnight",
            "MightyMiner",
            "SkeletonKing",
            "BarbarianKing",
            "TombstoneHero_Monster_Passive",
        ),
    },
    172612006: {
        "libg_sha256": "c5f2c9a30af6bf9b023d9c3dff9fdbc344c6864f47e0a951b17b7a3f3caacd0e",
        "libg_size": 31870976,    # mapped size of libg.so (0x1e65000); lets the base be found when its ELF header page is not resident
        "targeting_vtable": "0x1cb3108",
        "champion_vtable": "0x1cae390",
        "deployment_vtable": "0x1c80b48",
        "projectile_vtable": "0x1cac908",
        "area_effect_vtable": "0x1cabf58",
        "bomb_vtable": "0x1cac170",
        # Exact relative offsets (ptr - libg_base) of the first 3 relocated entries in each anchor vtable.
        # Measured live from official x86_64 libg.so (17.456.261206 / 172612006) guest RAM.
        "vtable_entries": {
            "targeting_vtable": (0x136E580, 0x136E620, 0x13677F0),
            "champion_vtable": (0x13499A0, 0x13499B0, 0x1348400),
            "deployment_vtable": (0x10C10B0, 0x10BC7E0, 0x10C11D0),
        },
        "autoplay_validated": True,
        "abilities_validated": True,
        "adb_helper_supported": True,
        # Calibrated 2026-12-02 from two battles on a tester's Mac (MuMu Pro, Android 12, macOS 14.6.1;
        # runs/coord/macmem/snuzy-test4b/calibration-report-2battles.json): every struct field and these six
        # vtables verified. Autoplay validated 2026-12-04 by a supervised live play-test on a tester's Mac
        # (0.5.137-mactest.2, Root memory, 2 battles, played normally). Abilities on (owner, 2026-12-04; champion
        # controller layout and vtable verified in calibration, same decoder and live-validated champion list as x86_64);
        # combat states unverified.
        "arm64": {
            "libg_sha256": "ca7de24a4ccddd46565d6c6faa5e2273d4a133e083d96227e5266db9511db5c9",
            "targeting_vtable": "0x1be9c60",
            "champion_vtable": "0x1be4ee8",
            "deployment_vtable": "0x1bb76a0",
            "projectile_vtable": "0x1be3460",
            "area_effect_vtable": "0x1be2ab0",
            "bomb_vtable": "0x1be2cc8",
            "vtable_entries": None,
            "autoplay_validated": True,
            "abilities_validated": True,
            # Behaviour-verified on arm64 recordings (live_client/arm64_calibration.py) or live probe (G-847 Run 14: 40/40 starts, 0/660 baseline).
            "combat_states_verified": False,
            "verified_flags": ("area_effect_timers", "valk_whirlwind"),
        },
        "validated_champions": (
            "IceWizardHero",
            "ElectroWizardHero",
            "MiniPekkaHero",
            "KnightHero",
            "LittlePrince",
            "BerserkerHero",
            "MegaMinionHero",
            "ValkyrieHero",
            "BowlerHero",
            "MusketeerHero",
            "BalloonHero",
            "EliteArcherHero",
            "DarkPrinceHero",
            "IceGolemiteHero",
            "GiantHero",
            "WizardHero",
            "GoblinHero_Flag_Building",
            "goblinstein_doctor",
            "BossBandit",
            "ArcherQueen",
            "Monk",
            "GoldenKnight",
            "MightyMiner",
            "SkeletonKing",
            "BarbarianKing",
            "TombstoneHero_Monster_Passive",
        ),
    },
}

# 17.456.270102 (2026-12-29): same layout as 172612006, every table moved (order and sizes of the 10,000 tables of the
# library compared). No arm64 library of this version was seen, so arm64 stays unsupported.
BUILDS[172701002] = {
    **{k: v for k, v in BUILDS[172612006].items() if k != "arm64"},
    "libg_sha256": "fe63417bd0cca7adb5f7a36a6c188600ecccbd46ab372dda02711dd2e594892a",
    "libg_size": 31887360,    # 0x1e69000
    "targeting_vtable": "0x1cb6fe8",
    "champion_vtable": "0x1cb2270",
    "deployment_vtable": "0x1c849d8",
    "projectile_vtable": "0x1cb07e8",
    "area_effect_vtable": "0x1cafe38",
    "bomb_vtable": "0x1cb0050",
    "vtable_entries": {
        "targeting_vtable": (0x1372340, 0x13723E0, 0x136B5B0),
        "champion_vtable": (0x134D760, 0x134D770, 0x134C1C0),
        "deployment_vtable": (0x10C4900, 0x10C0030, 0x10C4A20),
    },
}

_OFFSETS_16 = {
    "entity_read_bytes": 384,
    "entity_head_bytes": 0x88,
    "entity_side_off": 0x78,
    "entity_x_off": 0x7C,
    "entity_y_off": 0x80,
    "entity_owner_word": 28,
    "entity_x_word": 29,
    "entity_y_word": 30,
    "entity_born_word": 40,
    "entity_card_word": 41,
    "entity_flags0_word": 42,
    "entity_flags1_word": 43,
    "entity_ae_level_word": 61,
    "entity_ae_time_word": 62,
    "entity_state_off": 0x11C,
    "entity_state_word": 69,
    "entity_level_word": 70,
    "entity_deploy_off": 0x15C,
    "hp_read_bytes": 0x38,
    "hp_shield_off": 0x2C,
    "hp_max_shield_off": 0x30,
    "player_read_bytes": 0x3B0,
    "player_hand_words_off": 0x208,
    "player_hand_ptr_off": 0x210,
    "player_queue_ptr_off": 0x220,
    "player_evo_ptr_off": 0x2E8,
    "player_energy_words_off": 0x2F0,
    "player_elixir_off": 0x2F8,
    "player_champion_off": 0x3A0,
    "card_id_off": 0x40,
    "char_ability_off": 0x710,
    "card_forms_off": 0x220,
    "form_read_bytes": 0x2B0,
    "form_cycles_off": 0x284,
    "form_meta_off": 0x2A8,
    "form_meta_type_off": 0x64,
    "cmd_x_off": 0x28,
    "cmd_y_off": 0x2C,
}

_OFFSETS_17 = {
    "entity_read_bytes": 424,
    "entity_head_bytes": 0xAC,
    "entity_side_off": 0x9C,
    "entity_x_off": 0xA0,
    "entity_y_off": 0xA4,
    "entity_owner_word": 37,
    "entity_x_word": 38,
    "entity_y_word": 39,
    "entity_born_word": 49,
    "entity_card_word": 50,
    "entity_flags0_word": 52,
    "entity_flags1_word": 53,
    "entity_ae_level_word": 71,
    "entity_ae_time_word": 72,
    "entity_state_off": 0x144,
    "entity_state_word": 79,
    "entity_level_word": 80,
    "entity_deploy_off": 0x184,
    "hp_read_bytes": 0x38,
    "hp_shield_off": 0x2C,
    "hp_max_shield_off": 0x30,
    "player_read_bytes": 0x420,
    "player_hand_words_off": 0x260,
    "player_hand_ptr_off": 0x268,
    "player_queue_ptr_off": 0x278,
    "player_evo_ptr_off": 0x340,
    "player_energy_words_off": 0x358,
    "player_elixir_off": 0x360,
    "player_champion_off": 0x410,
    "card_id_off": 0x44,
    "char_ability_off": 0x720,
    "card_forms_off": 0x2E0,
    "form_read_bytes": 0x370,
    "form_cycles_off": 0x344,
    "form_meta_off": 0x368,
    "form_meta_type_off": 0x6C,
    "cmd_x_off": 0x2C,
    "cmd_y_off": 0x30,
}

STRUCT_OFFSETS = {
    160635010: _OFFSETS_16,
    160635013: _OFFSETS_16,
    172612006: _OFFSETS_17,
    172701002: _OFFSETS_17,
}

# arm64-v8a (MuMu Player Pro on Apple-silicon Macs) layouts, keyed by game version, entered only after a recording
# from that exact build and ABI passes live_client/arm64_calibration.py (docs/MAC_MEMORY.md). The leading
# explanation is that the arm64 layout equals the x86_64 one (both LP64 Itanium C++ ABI), so the candidate for
# 172612006 is _OFFSETS_17; it is NOT used until verified. Until then every arm64 read fails closed.
ARM64_STRUCT_OFFSETS = {
    172612006: _OFFSETS_17,   # verified 2026-12-02 on two battles (see BUILDS[172612006]["arm64"])
}

# Android 11+ on arm64 tags heap pointers in the top byte (0xb4...). A pointer rebuilt from raw memory words must
# drop it before it is compared with an address the reader printed. x86_64 user addresses never use that byte.
POINTER_MASK = 0x00FFFFFFFFFFFFFF


def pointer_mask(abi) -> int:
    """The mask for a pointer read from memory: arm64 drops the heap tag byte; x86_64 keeps all 64 bits (unchanged)."""
    return POINTER_MASK if normalize_abi(abi) == 'arm64-v8a' else 0xFFFFFFFFFFFFFFFF
ARM64_CANDIDATE_OFFSETS = {
    172612006: _OFFSETS_17,
}


def build_offsets(version=160635013, abi="x86_64"):
    """Struct offsets for (game version, ABI). Unknown versions and unverified ABIs raise ValueError."""
    norm = normalize_abi(abi)
    table = STRUCT_OFFSETS if norm == "x86_64" else ARM64_STRUCT_OFFSETS
    try:
        return table[version]
    except KeyError:
        if norm != "x86_64":
            raise ValueError(f"ARM64 memory layout for Clash Royale {version} is not verified yet") from None
        raise ValueError("Unsupported official client version") from None


def field_verified(version, abi, flag):
    """x86_64 returns True unconditionally (do not rely on it alone to gate unverified x86_64 flags); arm64 needs the flag in its verified list."""
    if normalize_abi(abi) == "x86_64":
        return True
    try:
        return flag in (layout(version, abi=abi).get("verified_flags") or ())
    except ValueError:
        return False


def abi_calibrated(version, abi="x86_64"):
    """True only when (version, ABI) has verified struct offsets and a pinned libg digest."""
    try:
        build_offsets(version, abi)
        return bool(layout(version, abi=abi).get("libg_sha256"))
    except ValueError:
        return False


def normalize_abi(abi=None) -> str:
    if not abi:
        return "x86_64"
    text = str(abi).strip().lower()
    if "arm64" in text or "aarch64" in text:
        return "arm64-v8a"
    if text in ("x86_64", "amd64", "x64"):
        return "x86_64"
    raise ValueError(f"Unsupported official client ABI: {abi}")


def layout(version=160635010, abi="x86_64"):
    try:
        base = BUILDS[version]
    except KeyError:
        raise ValueError("Unsupported official client version") from None
    norm = normalize_abi(abi)
    if norm == "x86_64":
        return base
    arm = base.get("arm64")
    if not isinstance(arm, dict):
        return dict(
            base,
            libg_sha256=None,
            targeting_vtable=None,
            champion_vtable=None,
            deployment_vtable=None,
            projectile_vtable=None,
            area_effect_vtable=None,
            bomb_vtable=None,
            vtable_entries=None,
            autoplay_validated=False,
            abilities_validated=False,
            combat_states_verified=False,
            verified_flags=(),
        )
    merged = dict(base)
    merged.update(arm)
    return merged
