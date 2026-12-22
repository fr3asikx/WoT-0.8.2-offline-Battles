# -*- coding: utf-8 -*-
"""Match options requested in issue #3: per-side bot difficulty, unequal team
sizes, economy factors, bot clan tags, battle presets and the boss HP factor.

Pure logic with explicit arguments (the extraction rule from flags.py): no
BigWorld import and no globals(), so tests/test_match_options.py runs it under a
stock Python. Python 2.6 syntax only - that is what the 0.8.2 client embeds.

Every reader is fail-safe: a missing, mistyped or out-of-range value yields the
shipped behaviour (hard bots, symmetric teams, factor 1.0, no tags, no preset).
"""

import json
import os
import re

TIERS = ('easy', 'medium', 'hard')
GAMEPLAYS = ('ctf', 'domination', 'assault')
MAX_TEAM = 15  # the spawn formation and the team panels have 15 slots per side

# Share of each tier when a side is set to 'mixed'.
_MIXED = (('easy', 0.25), ('medium', 0.50), ('hard', 0.25))

# tier -> (aim base, jitter lo, jitter hi, reload base, jitter lo, jitter hi).
# aim_mult scales dispersion and reload_mult scales reload time, so > 1 is worse.
# 'hard' is exactly the roll the first-shot block in offline_battle.py shipped
# with; easy and medium are tuning values that were never played against.
_SKILL = {
	'hard': (0.82, 0.88, 0.98, 0.92, 0.92, 0.98),
	'medium': (1.00, 0.94, 1.10, 1.00, 0.97, 1.07),
	'easy': (1.30, 0.92, 1.22, 1.10, 0.97, 1.13),
}

# Virtual crew training per tier (1.0 = 100 %). 'hard' is the shipped range.
_CREW = {
	'hard': (1.15, 1.22),
	'medium': (0.80, 0.95),
	'easy': (0.55, 0.75),
}

# Invented tags in the 2012 style - deliberately not the names of real clans.
CLAN_TAGS = (
	'TANK', 'WOLF', 'RU777', 'KV2', 'NOOB', 'ACE', 'T34', 'STEEL', 'BEAR', 'URAL',
	'IRON', 'GUARD', 'RAM', 'FOX', '1941', 'PRO', 'ARMOR', 'HUNT', 'DON', 'VOLGA',
	'OMSK', 'RUSH', 'HEAVY', 'ARTA', 'KRAB', 'OLEN', 'BOSS', 'PANZR', 'TIGER', 'DED',
)
_CLAN_SHARE = 40  # percent of bots that carry a tag

_PRESET_ID = re.compile(r'^[a-z0-9][a-z0-9_\-]{0,47}$')
_VEHICLE_NAME = re.compile(r'^[a-z]{2,8}:[A-Za-z0-9_\-]{1,48}$')


def _num(value, default):
	try:
		number = float(value)
	except (TypeError, ValueError):
		return default
	if number != number or number in (float('inf'), float('-inf')):
		return default
	return number


def _text(value):
	"""ASCII str for a config value, '' when it is not plain text."""
	if value is None or isinstance(value, (bool, int, float, dict, list, tuple)):
		return ''
	try:
		return str(value).strip()
	except Exception:
		return ''


def side_of(team, player_team):
	try:
		return 'allies' if int(team) == int(player_team) else 'enemies'
	except (TypeError, ValueError):
		return 'enemies'


# ---- bot difficulty ---------------------------------------------------------

def difficulty_setting(cfg, side):
	"""bot_difficulty_<side>: easy / medium / hard / mixed. Anything else,
	including no key at all, is 'hard' - the shipped Hardmode."""
	value = _text((cfg or {}).get('bot_difficulty_' + str(side))).lower()
	if value in TIERS or value == 'mixed':
		return value
	return 'hard'


def roll_tier(setting, rnd):
	"""Concrete tier for one bot; rnd is a 0..1 float and only used by 'mixed'."""
	if setting in TIERS:
		return setting
	if setting == 'mixed':
		edge = 0.0
		for tier, share in _MIXED:
			edge += share
			if rnd < edge:
				return tier
	return 'hard'


def crew_level_range(tier):
	return _CREW.get(tier, _CREW['hard'])


def skill_roll(tier, rnd_aim, rnd_reload, crew_factor=1.0):
	"""Per-bot gunnery roll: {'tier', 'aim_mult', 'reload_mult'}.

	rnd_* are 0..1 floats; crew_factor is the crew time multiplier. The clamps
	are the ones the shipped first-shot block applied."""
	if tier not in _SKILL:
		tier = 'hard'
	aim_base, aim_lo, aim_hi, rel_base, rel_lo, rel_hi = _SKILL[tier]
	crew = _num(crew_factor, 1.0)
	aim = aim_base * (aim_lo + (aim_hi - aim_lo) * rnd_aim) * crew
	reload_time = rel_base * (rel_lo + (rel_hi - rel_lo) * rnd_reload) * crew
	return {
		'tier': tier,
		'aim_mult': max(0.5, min(2.5, aim)),
		'reload_mult': max(0.75, min(1.6, reload_time)),
	}


# ---- team sizes -------------------------------------------------------------

def team_sizes(cfg, default_size):
	"""(allies, enemies) vehicles per side; the player counts towards allies.

	team_size_allies / team_size_enemies of 1..15 override the symmetric
	bots_per_team for that side; 0, missing or junk keeps default_size."""
	def _one(key):
		value = int(_num((cfg or {}).get(key), 0))
		if value <= 0:
			return int(default_size)
		return min(MAX_TEAM, value)
	return _one('team_size_allies'), _one('team_size_enemies')


# ---- economy ----------------------------------------------------------------

def economy_factors(cfg, preset=None, player_won=False):
	"""(xp_factor, credits_factor), each kept inside 0.1..10.

	A preset's reward_factor is paid on top, but only for a win."""
	def _one(key):
		value = _num((cfg or {}).get(key), 1.0)
		return value if value > 0.0 else 1.0
	xp = _one('economy_xp_factor')
	credits = _one('economy_credits_factor')
	if preset and player_won:
		bonus = _num(preset.get('reward_factor'), 1.0)
		if bonus > 0.0:
			xp *= bonus
			credits *= bonus
	return max(0.1, min(10.0, xp)), max(0.1, min(10.0, credits))


# ---- clan tags --------------------------------------------------------------

def clan_tag(name, cfg):
	"""Clan tag of a bot nickname, '' for most bots and whenever the option is off.

	Derived from the name alone, so the battle and the results window agree
	without storing anything per bot."""
	if not (cfg or {}).get('bot_clan_tags') or not name:
		return ''
	seed = 0
	try:
		for char in name:
			seed = (seed * 31 + ord(char)) & 0x7fffffff
	except TypeError:
		return ''
	if seed % 100 >= _CLAN_SHARE:
		return ''
	return CLAN_TAGS[(seed // 100) % len(CLAN_TAGS)]


# ---- battle presets ---------------------------------------------------------

def preset_id(cfg):
	"""Validated battle_preset id or ''. The id becomes a file name, so it may
	only hold lower-case letters, digits, '_' and '-'."""
	value = _text((cfg or {}).get('battle_preset')).lower()
	return value if _PRESET_ID.match(value) else ''


def _vehicle_list(raw, limit):
	if not isinstance(raw, (list, tuple)):
		return None
	names = []
	for item in raw:
		name = _text(item)
		if _VEHICLE_NAME.match(name):
			names.append(name)
	return names[:limit]


def normalize_preset(raw, pid=''):
	"""Checked preset dict or None.

	'allies' / 'enemies' are vehicle name lists; a missing side keeps the normal
	matchmaker for that side, an empty allies list means the player fights
	alone. A preset without any usable enemy is rejected."""
	if not isinstance(raw, dict):
		return None
	allies = _vehicle_list(raw.get('allies'), MAX_TEAM - 1)
	enemies = _vehicle_list(raw.get('enemies'), MAX_TEAM)
	if 'enemies' in raw and not enemies:
		return None
	if allies is None and enemies is None:
		return None
	gameplay = _text(raw.get('gameplay')).lower()
	preset = {
		'id': str(pid),
		'map': _text(raw.get('map')).lower(),
		'gameplay': gameplay if gameplay in GAMEPLAYS else '',
		'allies': allies,
		'enemies': enemies,
		'reward_factor': max(1.0, min(5.0, _num(raw.get('reward_factor'), 1.0))),
		'boss_side': '',
		'boss_index': 0,
		'boss_hp_factor': 1.0,
	}
	boss = raw.get('boss')
	if isinstance(boss, dict):
		side = _text(boss.get('side')).lower() or 'enemies'
		index = int(_num(boss.get('index'), 0))
		lineup = preset.get(side) if side in ('allies', 'enemies') else None
		if lineup and 0 <= index < len(lineup):
			preset['boss_side'] = side
			preset['boss_index'] = index
			preset['boss_hp_factor'] = max(1.0, min(50.0, _num(boss.get('hp_factor'), 1.0)))
	return preset


def load_preset(cfg, presets_dir):
	"""Active preset or None; never raises."""
	pid = preset_id(cfg)
	if not pid:
		return None
	path = os.path.join(presets_dir, pid + '.json')
	try:
		handle = open(path, 'rb')
		try:
			raw = json.loads(handle.read().decode('utf-8'))
		finally:
			handle.close()
	except (IOError, OSError, ValueError):
		return None
	return normalize_preset(raw, pid)


def boss_hp_factor(preset, side, index):
	"""HP multiplier for the bot at `index` of a side's preset lineup (1.0 = none)."""
	if not preset or preset.get('boss_side') != side:
		return 1.0
	if int(preset.get('boss_index', -1)) != int(index):
		return 1.0
	return _num(preset.get('boss_hp_factor'), 1.0)


# ---- chat commands ----------------------------------------------------------

def parse_chat_command(text):
	"""('/name', [args]) for a typed chat line that starts with '/', else None."""
	try:
		line = text.strip()
	except AttributeError:
		return None
	if not line.startswith('/') or len(line) < 2:
		return None
	parts = line.split()
	return parts[0].lower(), parts[1:]
