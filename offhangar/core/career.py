# -*- coding: utf-8 -*-
"""Career mode: the player starts with the tier 1 tanks and nothing researched.

Picked at login with the server entry CAREER_SERVER_NAME. A career has its own state
file next to the profile's normal one, so the 'everything unlocked' garage of the
default server is never touched. Credits, gold and free XP stay in the state file's
account_meta (state.py); this module adds what is owned, what is researched and the
XP earned per tank.

Everything outside this module asks is_active() first, so the default server behaves
exactly as before.
"""
import os

CAREER_SERVER_NAME = 'W.o.T OB2.0 Career'  # same scheme as 'W.o.T OB2.0 CBT'
SELL_PRICE_FACTOR = 0.5  # the shop's sellPriceModif
# What a new career starts with. Not the original's numbers: no source for the 2012
# account was found. 6000 credits is what an undated old guide gives for the tutorial
# reward, 500 gold what later versions hand a new player.
START_CREDITS = 6000
START_GOLD = 500
# The player's battle XP, credits, repair and ammunition costs are all multiplied by
# this in a career (offline_battle.py results). The mod's own formula paid a tier 1
# battle about 26,000 credits and 800 XP; the user chose "about a quarter".
ECONOMY_FACTOR = 0.25
# The user's rule: artillery in every third battle, then two on each side, and gold for
# each enemy one the player destroys.
SPG_BATTLE_CHANCE = 1.0 / 3
SPGS_PER_TEAM = 2
SPG_KILL_GOLD = 5
MAX_BATTLE_SECONDS = 900
LOCK_SECONDS = (60.0, 420.0)  # the user's range for a tank left behind in a battle

_active = [False]
_awarded_arena = [None]
_release_due_at = [0.0]  # unix time the pending 'tank is back' timer fires at
_deferred_show = {}  # vehCD -> show(costs): results window of a battle not over yet
_login_stats = [None]  # the default server's stats of the current login (hangar_value)


# --- pure rules (tests/test_career.py runs these under a stock Python) ---

def is_career_server(host):
	return 'career' in str(host or '').lower()


def state_path(profile_state_path):
	"""The career save: one per game folder, next to the profiles, whatever nickname is
	used - a new name must not lose the progress (the user's rule). The 'everything
	unlocked' garage of the default server stays per nickname."""
	return os.path.join(os.path.dirname(str(profile_state_path)), 'career_state.dat')


def newest_old_save(names_and_times):
	"""The first builds kept one career per nickname (<nick>_state_career.dat). Of
	those files - given as (name, modification time) - the one played last is taken
	over, whatever name is logged in now. None if there is none."""
	old = [(mtime, name) for name, mtime in names_and_times if name.endswith('_state_career.dat')]
	return max(old)[1] if old else None


def roll_spgs(roll):
	"""Artillery per team for a battle; roll = 0.0 .. 1.0."""
	return SPGS_PER_TEAM if roll < SPG_BATTLE_CHANCE else 0


def spg_gold(results, playerVehID, isSPG):
	"""Gold for the enemy artillery the player destroyed. results = the 'vehicles' of the
	battle results, isSPG(typeCompDescr) -> bool."""
	team = results[playerVehID]['team']
	return SPG_KILL_GOLD * len([v for v in results.values()
		if v.get('killerID') == playerVehID and v['team'] != team and isSPG(v['typeCompDescr'])])


def start_account_meta():
	# No premium account at the start; slots and berths are not a limit.
	return {'premiumExpiryTime': 0, 'gold': START_GOLD, 'credits': START_CREDITS, 'freeXP': 0, 'slots': 2000, 'berths': 40}


def is_starter(level, tags, name=''):
	"""Tier 1, bought for credits, and a real tank (the list also holds 'ussr:Observer')."""
	return int(level) == 1 and 'premium' not in tags and 'observer' not in tags and 'observer' not in name.lower()


def pay_xp(cost, veh_xp, free_xp):
	"""Research is paid from the tank's own XP first, free XP covers the rest.
	Returns (veh_xp, free_xp) after paying, or None when there is not enough."""
	cost, veh_xp, free_xp = int(cost), int(veh_xp), int(free_xp)
	if cost < 0 or cost > veh_xp + free_xp:
		return None
	from_veh = min(veh_xp, cost)
	return veh_xp - from_veh, free_xp - (cost - from_veh)


def project_winner(allied_hp, enemy_hp, roll):
	"""Does the player's team win the rest of a battle he walked out of?
	The chance is his side's share of the squared hit points left on the field (the
	stronger side's lead grows while the fight goes on); roll is a random 0..1.
	With nobody left on his side it is a loss."""
	allies, enemies = float(max(0, allied_hp)) ** 2, float(max(0, enemy_hp)) ** 2
	if allies <= 0:
		return False
	return roll < allies / (allies + enemies)


def walkout_lock_seconds(elapsed, roll):
	"""How long a tank stays 'in battle' after its player walked out (dead or alive):
	a random 1 to 7 minutes, but never past the battle's 15 minute clock.
	roll is a random 0..1."""
	longest = min(LOCK_SECONDS[1], max(LOCK_SECONDS[0], MAX_BATTLE_SECONDS - float(elapsed)))
	return LOCK_SECONDS[0] + float(roll) * (longest - LOCK_SECONDS[0])


def battle_income(credits, earned, repair, ammo):
	"""Credits after a battle: earnings minus repair and ammunition, never below zero."""
	return max(0, int(credits) + int(earned) - int(repair) - int(ammo))


# --- mode switch ---

def is_active():
	return _active[0]


def add_host(hosts):
	"""Second entry in the login screen's server list (hosts = g_preDefinedHosts)."""
	item = hosts._makeHostItem(CAREER_SERVER_NAME, CAREER_SERVER_NAME)
	if item not in hosts._hosts:
		hosts._hosts.append(item)
	idx = hosts._hosts.index(item)
	for mapName in ('_urlMap', '_nameMap'):
		table = getattr(hosts, mapName, None)
		if isinstance(table, dict):
			table[CAREER_SERVER_NAME] = idx


def select_at_login(host, profile_state_path):
	"""Right after a profile is authenticated: switch to its career save, or back."""
	from gui.mods.offhangar import state as _st
	_active[0] = bool(profile_state_path) and is_career_server(host)
	if not profile_state_path:
		return False
	path = state_path(profile_state_path) if _active[0] else str(profile_state_path)
	if _active[0] and not os.path.exists(path):
		# a career begun before the save became independent of the nickname
		folder = os.path.dirname(path)
		old = newest_old_save((name, os.path.getmtime(os.path.join(folder, name))) for name in os.listdir(folder))
		if old is not None:
			import shutil
			shutil.copy2(os.path.join(folder, old), path)
	if not _st.activate_profile_state_file(path):
		_active[0] = False
		raise IOError('career state path rejected: %r' % (path,))
	try:
		from gui.mods.offhangar import cbt_profiles_and_locale as _cbt
		_cbt._ACTIVE_PROFILE['state_file'] = path
	except Exception:
		pass
	_login_stats[0] = None
	_resync_account()
	if _active[0]:
		# tanks left behind in a battle before the game was closed, also those whose
		# battle has ended since: their earnings are still to be booked
		try:
			import time
			ends = _load()[1].get('locks', {}).values()
			if ends:
				_arm_release(min(ends) - time.time())
		except Exception:
			pass  # a missed timer must not stop the login; the next battle arms it again
	return _active[0]


def _resync_account():
	"""All logins of one game session share one store for inventory and stats, and the mod
	fills it only while it is empty; later data is merged in. Without this the garage of
	the previous login - other server, other nickname - stays on screen (seen: 253 tanks
	in the career). The store is the game's, not the account's: after a battle a login
	makes a new account object, so the account is no place to look for old data."""
	import Account
	store = Account.g_accountRepository
	if store is None:
		return  # first login of this game session
	from gui.mods.offhangar.data import getOfflineInventory, getOfflineStats
	from gui.mods.offhangar.session_guards import normalize_offline_stats
	store.inventory.synchronize(True, getOfflineInventory())
	fresh = getOfflineStats()
	normalize_offline_stats(fresh.get('stats', {}))
	store.stats.synchronize(True, fresh)
	# the selected tank is the previous garage's too: back to the one last used here
	# (a new account object looks it up by itself)
	import BigWorld
	from gui.mods.offhangar.state import load_selected_vehicle
	from CurrentVehicle import g_currentVehicle
	selected = load_selected_vehicle()
	if selected and BigWorld.player() is not None and g_currentVehicle.isPresent():
		g_currentVehicle.setVehicleById(selected)


# --- career save (inside the active state file) ---

def _starters():
	import nations
	from items import vehicles
	cds = []
	for nationID in nations.INDICES.values():
		for descr in vehicles.g_list.getList(nationID).itervalues():
			if is_starter(descr['level'], descr['tags'], descr['name']):
				cds.append(descr['compactDescr'])
	return cds


def _load():
	from gui.mods.offhangar import state as _st
	state = _st.load_state()
	career = state.get('career')
	starters = _starters()
	if not isinstance(career, dict):
		# a new save already has the start money (state._default_account_meta)
		career = state['career'] = {
			'starters': starters, 'owned': list(starters), 'unlocks': [], 'vehTypeXP': {},
			'start_money': True, 'manual_resupply': True}
		_st.save_state(state)
	elif career.get('starters') != starters or not career.get('start_money') or not career.get('manual_resupply'):
		# saves from before the observer was left out and before there was start money
		gone = set(career.get('starters', ())) - set(starters)
		career['owned'] = [cd for cd in career['owned'] if cd not in gone]
		career['starters'] = starters
		if not career.get('start_money'):
			meta = state['account_meta']
			meta['credits'] = int(meta.get('credits', 0) or 0) + START_CREDITS
			meta['gold'] = int(meta.get('gold', 0) or 0) + START_GOLD
			career['start_money'] = True
		if not career.get('manual_resupply'):
			# automatic resupply used to be on for every tank; now the player turns it
			# on himself (VEHICLE_SETTINGS_FLAG: AUTO_LOAD 4, AUTO_EQUIP 8)
			for saved in state.get('vehicles', {}).values():
				if isinstance(saved, dict) and isinstance(saved.get('settings'), int):
					saved['settings'] &= ~12
			career['manual_resupply'] = True
		_st.save_state(state)
	return state, career


def _save(state):
	from gui.mods.offhangar import state as _st
	return _st.save_state(state)


def owned():
	return set(_load()[1]['owned'])


def veh_xp():
	return dict(_load()[1]['vehTypeXP'])


def hangar_value(getter, fallback):
	"""Live answer for a hangar stats getter. The mod answers these three with what it
	read at the first login (offline_battle._offh_install_hangar_data_guards); in a
	career they change with every battle and every research."""
	if not is_active():
		# the default server's values never change, but 'first login' may have been a
		# career: take them from this login's own stats, read once
		key = {'getVehicleTypeExperiences': 'vehTypeXP', 'getEliteVehicles': 'eliteVehicles',
			'getMultipliedXPVehicles': 'multipliedXPVehs'}.get(getter)
		if key is None:
			return fallback
		if _login_stats[0] is None:
			from gui.mods.offhangar.data import getOfflineStats
			_login_stats[0] = getOfflineStats()['stats']
		return _login_stats[0].get(key, fallback)
	if getter == 'getVehicleTypeExperiences':
		xps = dict((cd, 0) for cd in owned())
		xps.update(veh_xp())
		return xps
	if getter == 'getEliteVehicles':
		return elite()
	if getter == 'getMultipliedXPVehicles':
		return set()
	return fallback


def _unlocks(career):
	from items import vehicles, getTypeOfCompactDescr, ITEM_TYPE_INDICES
	res = set(career['starters']) | set(career['unlocks'])
	for cd in tuple(res):
		if getTypeOfCompactDescr(cd) == ITEM_TYPE_INDICES['vehicle']:
			# the modules a tank comes with are researched together with the tank
			res.update(vehicles.getVehicleType(cd).autounlockedItems)
	return res


def unlocks():
	"""Everything researched: tanks and modules (not shells and consumables)."""
	return _unlocks(_load()[1])


def _is_elite(vehCD, unlocked):
	from items import vehicles
	return all(descr[1] in unlocked for descr in vehicles.getVehicleType(vehCD).unlocksDescrs)


def elite():
	career = _load()[1]
	unlocked = _unlocks(career)
	from items import getTypeOfCompactDescr, ITEM_TYPE_INDICES
	return set(cd for cd in unlocked
		if getTypeOfCompactDescr(cd) == ITEM_TYPE_INDICES['vehicle'] and _is_elite(cd, unlocked))


def unlock(vehCD, unlockIdx, free_xp):
	"""Research unlock number unlockIdx of tank vehCD.
	Returns (newly unlocked cds, tank XP left, free XP left, tank is now elite) or None."""
	from items import vehicles
	state, career = _load()
	unlocked = _unlocks(career)
	descrs = vehicles.getVehicleType(vehCD).unlocksDescrs
	if vehCD not in unlocked or not 0 <= int(unlockIdx) < len(descrs):
		return None
	descr = descrs[int(unlockIdx)]
	cost, itemCD, required = descr[0], descr[1], set(descr[2:])
	if itemCD in unlocked or not required.issubset(unlocked):
		return None
	paid = pay_xp(cost, career['vehTypeXP'].get(vehCD, 0), free_xp)
	if paid is None:
		return None
	career['vehTypeXP'][vehCD] = paid[0]
	career['unlocks'].append(itemCD)
	_save(state)
	now = _unlocks(career)
	return now - unlocked, paid[0], paid[1], _is_elite(vehCD, now)


def buy_vehicle(vehCD):
	state, career = _load()
	if vehCD in career['owned'] or vehCD not in _unlocks(career):
		return False
	career['owned'].append(vehCD)
	return _save(state)


def sell_vehicle(vehCD, vehInvID):
	state, career = _load()
	if vehCD not in career['owned']:
		return False
	career['owned'].remove(vehCD)
	# a tank bought again later starts stock, not with the fitting it was sold with
	state.get('vehicles', {}).pop(vehInvID, None)
	return _save(state)


def lock_vehicle(vehCD, seconds, pending=None, show=None):
	"""The tank stays 'in battle' until the battle its player walked out of is over.
	pending = what he earned and used (booked only then, kept in the save so closing
	the game loses nothing); show(costs) opens the results then (this session only)."""
	import time
	state, career = _load()
	career.setdefault('locks', {})[vehCD] = time.time() + float(seconds)
	if pending is not None:
		career.setdefault('pending', {})[vehCD] = pending
	_save(state)
	if show is not None:
		_deferred_show[vehCD] = show
	_arm_release(seconds)
	from gui.mods.offhangar import command_handlers
	command_handlers.career_lock(vehCD)


def locks():
	"""{vehCD: seconds left} for the tanks that are still in a projected battle."""
	import time
	now = time.time()
	return dict((cd, until - now) for cd, until in _load()[1].get('locks', {}).items() if until > now)


def _arm_release(seconds):
	import time
	import BigWorld
	now = time.time()
	due = now + max(0.5, float(seconds)) + 0.5
	if now < _release_due_at[0] <= due:
		return  # an earlier wake-up is pending; it arms the next one itself
	_release_due_at[0] = due
	BigWorld.callback(due - now, release_due)


def _in_lobby():
	"""The garage or a page next to it is on screen: no battle, queue, loading or login.
	(player.arena does not tell: the offline account answers it with a stub all the time.)"""
	from gui import WindowsManager
	wm = WindowsManager.g_windowsManager
	page = getattr(wm.window, 'currentInterface', None)
	return wm.battleWindow is None and page is not None \
		and page not in ('login', 'startgamevideo', 'prebattle', 'battleloading')


def release_due():
	"""Timer: hand back the tanks whose projected battle is over."""
	import time
	_release_due_at[0] = 0.0
	if not is_active():
		return
	if not _in_lobby():
		_arm_release(5.0)
		return
	state, career = _load()
	now = time.time()
	back = [cd for cd, until in career.get('locks', {}).items() if until <= now]
	if back:
		earned = {}
		for cd in back:
			del career['locks'][cd]
			earned[cd] = career.get('pending', {}).pop(cd, None)
		_save(state)
		from gui.mods.offhangar import command_handlers
		for cd in back:
			costs = command_handlers.career_finish_battle(cd, earned[cd])
			show = _deferred_show.pop(cd, None)
			if show is not None:
				show(costs)
			elif earned[cd]:
				_tell_result(earned[cd])  # the game was closed in between: no results window
	still = locks()
	if still:
		_arm_release(min(still.values()))


def _tell_result(earned):
	try:
		from gui import SystemMessages
		SystemMessages.pushMessage('Battle over: +%d credits, +%d XP' % (
			int(earned.get('credits', 0)) - int(earned.get('repair', 0)), int(earned.get('xp', 0))),
			SystemMessages.SM_TYPE.Information)
	except Exception:
		pass


def award_battle(arenaID, vehCD, xp, free_xp, credits, repair, ammo, gold=0):
	"""Book what the battle results screen shows. Once per battle."""
	if not is_active() or arenaID == _awarded_arena[0]:
		return None
	_awarded_arena[0] = arenaID
	return book_battle(vehCD, xp, free_xp, credits, repair, ammo, gold)


def book_battle(vehCD, xp, free_xp, credits, repair, ammo=0, gold=0):
	from gui.mods.offhangar import state as _st
	state, career = _load()
	career['vehTypeXP'][vehCD] = int(career['vehTypeXP'].get(vehCD, 0)) + int(xp)
	_save(state)
	money = _st.get_account_premium_state()
	return _st.update_account_premium_state(
		credits=battle_income(money['credits'], credits, repair, ammo),
		gold=money['gold'] + int(gold),
		free_xp=money['freeXP'] + int(free_xp))
